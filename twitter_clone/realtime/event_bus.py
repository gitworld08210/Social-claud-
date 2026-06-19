"""Realtime Event Bus -- inbound event dispatch.

This module implements the *dispatch* half of the Realtime Event Bus (the
``dispatchInbound`` algorithm from the design). Its single responsibility is to
take a server-pushed :class:`~twitter_clone.bil.types.InboundEvent` and route it
to **exactly one** registered domain handler, but only while the realtime
connection is ``OPEN`` (Requirement 10.1). An event of an unknown type is logged
as a warning and leaves all domain state untouched (Requirement 10.2).

Design boundaries (what this module deliberately does *not* do):

* It does **not** own reconnection / exponential backoff -- that is task 10.1
  (Requirement 12) and will live alongside this bus, driving the connection
  state this module merely reads.
* It does **not** implement the DM / Live / Call domain handlers themselves --
  those are separate feature controllers (DM realtime handlers are task 9.2).
  The bus only holds a *handler table* binding one handler per event type, which
  the composition root (task 16.1) populates by wiring each controller method to
  its event type.

Integration shape
------------------
:meth:`EventBus.dispatch_inbound` has the exact signature expected by
``RealtimeAdapter.on_event`` (``Callable[[InboundEvent], None]``), so the
composition root wires the bus to the transport with::

    bus = EventBus()
    bus.register(EventType.MESSAGE_NEW, dm_controller.receive)
    bus.register(EventType.MESSAGE_RECEIPT, dm_controller.update_status)
    # ... bind the remaining controllers ...
    realtime_adapter.on_event(bus.dispatch_inbound)

The reconnection machinery keeps the bus's view of the connection current via
:meth:`EventBus.set_connection_state`.

Pure standard library: ``logging``, ``typing``, plus the BIL contract types.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, Final

from twitter_clone.bil.types import ConnectionState, InboundEvent

__all__ = [
    "EventHandler",
    "EventType",
    "KNOWN_EVENT_TYPES",
    "EventBus",
]

logger: Final = logging.getLogger(__name__)

#: A domain handler bound to a single event type. It receives the *payload* of
#: the inbound event (mirroring the design, e.g. ``DM.receive(e.payload)``) and
#: applies it to domain state. Handlers return nothing.
EventHandler = Callable[[dict[str, Any]], None]


class EventType:
    """The closed set of realtime event-type discriminators the bus understands.

    These are the ``InboundEvent.type`` string values enumerated by the design's
    ``dispatchInbound`` match plus the live-stream viewer-count update modelled
    as its own known type (Requirement 8.4). They are plain ``str`` constants so
    they compare directly against ``InboundEvent.type`` and so the composition
    root can pass them to :meth:`EventBus.register` without conversion.
    """

    MESSAGE_NEW: Final = "message.new"
    MESSAGE_RECEIPT: Final = "message.receipt"
    PRESENCE: Final = "presence"
    TYPING: Final = "typing"
    STREAM_EVENT: Final = "stream.event"
    STREAM_VIEWER_COUNT: Final = "stream.viewer_count"
    CALL_SIGNAL: Final = "call.signal"


#: Every event type the bus will dispatch. An inbound event whose type is not in
#: this set is "unknown" and handled per Requirement 10.2 (warn, no state
#: change). Used to reject registration of handlers for unknown types so wiring
#: mistakes surface eagerly at composition time rather than silently at runtime.
KNOWN_EVENT_TYPES: Final[frozenset[str]] = frozenset(
    {
        EventType.MESSAGE_NEW,
        EventType.MESSAGE_RECEIPT,
        EventType.PRESENCE,
        EventType.TYPING,
        EventType.STREAM_EVENT,
        EventType.STREAM_VIEWER_COUNT,
        EventType.CALL_SIGNAL,
    }
)


class EventBus:
    """Routes inbound realtime events to exactly one registered domain handler.

    The bus keeps a *handler table* -- a mapping of event type to a single
    handler -- and the current realtime :class:`ConnectionState`. Dispatch only
    occurs while the connection is :attr:`ConnectionState.OPEN`; in any other
    state the bus is inert (no domain handler is invoked), which is what lets the
    reconnection logic (task 10.1) safely flip the connection closed without the
    bus leaking partially-applied events into domain state.
    """

    def __init__(
        self, *, initial_state: ConnectionState = ConnectionState.CONNECTING
    ) -> None:
        # Exactly-one-handler-per-type is structurally enforced by using a dict
        # keyed on event type: a type can map to at most one handler.
        self._handlers: dict[str, EventHandler] = {}
        self._state: ConnectionState = initial_state

    # -- connection state -------------------------------------------------

    @property
    def connection_state(self) -> ConnectionState:
        """The bus's current view of the realtime connection state."""
        return self._state

    def set_connection_state(self, state: ConnectionState) -> None:
        """Update the connection state the bus reads before dispatching.

        Called by the reconnection machinery (task 10.1) as the transport moves
        through ``CONNECTING`` -> ``OPEN`` -> ``CLOSED``. While the state is not
        ``OPEN``, :meth:`dispatch_inbound` routes nothing to domain handlers.
        """
        self._state = state

    @property
    def is_open(self) -> bool:
        """Whether the connection is ``OPEN`` (i.e. dispatch is active)."""
        return self._state is ConnectionState.OPEN

    # -- handler registration --------------------------------------------

    def register(self, event_type: str, handler: EventHandler) -> None:
        """Bind ``handler`` as the *sole* handler for ``event_type``.

        Enforces the exactly-one-handler invariant at wiring time:

        * The event type must be one of :data:`KNOWN_EVENT_TYPES`; binding a
          handler to an unknown type is a programming error and raises
          ``ValueError`` (unknown types are intentionally undispatchable --
          Requirement 10.2).
        * A type may be bound only once; attempting to register a second handler
          for the same type raises ``ValueError`` rather than silently
          shadowing the first, so two controllers can never both claim an event
          type (Requirement 10.1).
        """
        if event_type not in KNOWN_EVENT_TYPES:
            raise ValueError(
                f"cannot register handler for unknown event type {event_type!r}; "
                f"known types are {sorted(KNOWN_EVENT_TYPES)}"
            )
        if event_type in self._handlers:
            raise ValueError(
                f"a handler is already registered for event type {event_type!r}; "
                "exactly one handler is permitted per event type"
            )
        self._handlers[event_type] = handler

    def is_registered(self, event_type: str) -> bool:
        """Whether a handler is currently bound for ``event_type``."""
        return event_type in self._handlers

    # -- dispatch ---------------------------------------------------------

    def dispatch_inbound(self, event: InboundEvent) -> None:
        """Route a server-pushed event to its single registered handler.

        Behavior (the design's ``dispatchInbound``):

        * **Precondition -- connection open.** If the connection is not ``OPEN``,
          the bus does nothing: no domain handler runs and no state changes.
        * **Known type with a registered handler.** Exactly one handler -- the
          one bound to ``event.type`` -- is invoked with ``event.payload``
          (Requirement 10.1).
        * **Unknown type.** A warning is logged and domain state is left
          unchanged (Requirement 10.2).
        * **Known type, no handler bound.** Treated as a wiring gap: a warning
          is logged and no state changes. This should not happen once the
          composition root has wired every type, but the bus stays safe if it
          does.

        The payload is the only thing handed to the handler; the bus never
        inspects or mutates domain state itself, so "exactly one handler" is the
        only path by which an inbound event can affect the application.
        """
        if not self.is_open:
            # Not open: do not dispatch. The reconnection layer is responsible
            # for buffering/queueing; the bus simply stays inert.
            logger.debug(
                "ignoring inbound event %r while connection state is %s",
                event.type,
                self._state.value,
            )
            return

        handler = self._handlers.get(event.type)
        if handler is None:
            if event.type in KNOWN_EVENT_TYPES:
                # Known but unwired -- a composition-root gap, not an unknown
                # event. Stay safe: warn and change no state.
                logger.warning(
                    "no handler registered for known event type %r; "
                    "leaving domain state unchanged",
                    event.type,
                )
            else:
                # Requirement 10.2: unknown event type -> warn, no state change.
                logger.warning(
                    "received inbound event of unknown type %r; "
                    "leaving domain state unchanged",
                    event.type,
                )
            return

        # Requirement 10.1: invoke exactly one domain handler for this type.
        handler(event.payload)
