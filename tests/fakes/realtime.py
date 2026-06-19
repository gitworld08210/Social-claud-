"""In-memory fake :class:`~twitter_clone.bil.adapters.RealtimeAdapter`.

A deterministic, test-only implementation of the persistent (WebSocket)
realtime contract. It tracks connection state, the channels subscribed to, and
every outbound event sent, and it lets tests drive registered ``on_event``
handlers by injecting inbound events. This is what controller tests use to
assert flush-on-reconnect, re-subscription, and inbound-event dispatch.

Controlling the fake from a test
--------------------------------
* **Connect / disconnect** -- ``connect`` returns a seeded result (default
  ``Ok`` an open :class:`Connection`) and records the token in
  ``connected_with``. Use :meth:`drop_connection` to simulate a transport drop
  (state -> ``CLOSED``) and ``fail_connect(...)`` to force a failed reconnect.
* **Subscriptions** -- every ``subscribe`` channel is appended to
  ``subscriptions`` (ordered, with duplicates) so a test can assert the exact
  set/order re-subscribed after a reconnect. Defaults to ``Ok(None)``.
* **Outbound events** -- every ``send`` event is appended to ``sent_events``;
  the returned :class:`Ack` is seeded or defaulted to a deterministic
  ``server_id``/``ts`` (monotonic counter). ``fail_send(...)`` forces an error.
* **Inbound events** -- :meth:`inject_event` drives every handler registered via
  ``on_event`` (the realtime "push"), letting tests simulate ``message.new``,
  ``presence``, receipts, etc. Injected events are also recorded in
  ``injected_events``.
* **Handlers** -- ``on_event`` returns an idempotent :class:`FakeSubscription`
  that detaches the handler.

Determinism: no randomness, no real I/O. Ack server ids are ``"ack-srv-{n}"``
and timestamps increase by one from a fixed base on each defaulted ack.

TEST-ONLY: never imported by production code (Requirement 3).
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable

from tests.fakes.subscription import FakeSubscription
from twitter_clone.bil.adapters import RealtimeAdapter
from twitter_clone.bil.result import ErrorKind, Ok, Result, err
from twitter_clone.bil.types import (
    Ack,
    AuthToken,
    ChannelId,
    Connection,
    ConnectionState,
    InboundEvent,
    OutboundEvent,
    Subscription,
)
from twitter_clone.domain.models import Timestamp

#: Fixed epoch base for deterministic defaulted acknowledgement timestamps.
_BASE_TS: Timestamp = 1_700_000_000_000


class FakeRealtimeAdapter(RealtimeAdapter):
    """Deterministic in-memory fake of :class:`RealtimeAdapter`."""

    def __init__(self) -> None:
        #: Current realtime connection state; starts closed until ``connect``.
        self.connection_state: ConnectionState = ConnectionState.CLOSED
        #: The token passed to the most recent successful ``connect`` call.
        self.connected_with: AuthToken | None = None

        #: Channels passed to ``subscribe`` in order (duplicates preserved).
        self.subscriptions: list[ChannelId] = []
        #: Every event passed to ``send`` in order.
        self.sent_events: list[OutboundEvent] = []
        #: Every inbound event delivered via :meth:`inject_event`.
        self.injected_events: list[InboundEvent] = []
        #: Number of ``connect`` calls (including failed ones).
        self.connect_calls: int = 0

        # Canned response queues.
        self._connect: deque[Result[Connection]] = deque()
        self._subscribe: deque[Result[None]] = deque()
        self._send: deque[Result[Ack]] = deque()

        # Registered inbound-event handlers.
        self._handlers: list[Callable[[InboundEvent], None]] = []

        # Deterministic id/timestamp counters.
        self._connection_seq = 0
        self._ack_seq = 0

    # -- seeding / scenario helpers --------------------------------------

    def queue_connect(self, *results: Result[Connection]) -> None:
        """Enqueue raw ``connect`` ``Result`` values, returned in order."""
        self._connect.extend(results)

    def fail_connect(self, kind: ErrorKind, message: str, *, retryable: bool = True) -> None:
        """Force the next ``connect`` to fail (default retryable, e.g. a timeout)."""
        self._connect.append(err(kind, message, retryable=retryable))

    def queue_subscribe(self, *results: Result[None]) -> None:
        """Enqueue raw ``subscribe`` ``Result`` values."""
        self._subscribe.extend(results)

    def fail_subscribe(self, kind: ErrorKind, message: str, *, retryable: bool = False) -> None:
        """Force the next ``subscribe`` to fail."""
        self._subscribe.append(err(kind, message, retryable=retryable))

    def queue_send(self, *results: Result[Ack]) -> None:
        """Enqueue raw ``send`` ``Result`` values (e.g. seeded acks)."""
        self._send.extend(results)

    def seed_ack(self, *acks: Ack) -> None:
        """Enqueue successful acknowledgements for upcoming ``send`` calls."""
        self._send.extend(Ok(ack) for ack in acks)

    def fail_send(self, kind: ErrorKind, message: str, *, retryable: bool = True) -> None:
        """Force the next ``send`` to fail (e.g. queued while disconnected)."""
        self._send.append(err(kind, message, retryable=retryable))

    def drop_connection(self) -> None:
        """Simulate a transport drop: mark the connection closed."""
        self.connection_state = ConnectionState.CLOSED

    def inject_event(self, event: InboundEvent) -> None:
        """Deliver an inbound event to every registered ``on_event`` handler.

        Models a server push. Handlers are invoked in registration order; a
        snapshot is taken so a handler may unsubscribe during dispatch.
        """
        self.injected_events.append(event)
        for handler in list(self._handlers):
            handler(event)

    @property
    def handler_count(self) -> int:
        """Number of currently attached inbound-event handlers."""
        return len(self._handlers)

    # -- RealtimeAdapter contract ----------------------------------------

    def connect(self, token: AuthToken) -> Result[Connection]:
        self.connect_calls += 1
        if self._connect:
            result = self._connect.popleft()
        else:
            self._connection_seq += 1
            result = Ok(
                Connection(
                    id=f"conn-{self._connection_seq}",
                    state=ConnectionState.OPEN,
                )
            )
        if isinstance(result, Ok):
            self.connection_state = result.value.state
            self.connected_with = token
        return result

    def subscribe(self, channel: ChannelId) -> Result[None]:
        self.subscriptions.append(channel)
        if self._subscribe:
            return self._subscribe.popleft()
        return Ok(None)

    def send(self, event: OutboundEvent) -> Result[Ack]:
        self.sent_events.append(event)
        if self._send:
            return self._send.popleft()
        self._ack_seq += 1
        return Ok(
            Ack(
                server_id=f"ack-srv-{self._ack_seq}",
                ts=_BASE_TS + self._ack_seq,
            )
        )

    def on_event(self, handler: Callable[[InboundEvent], None]) -> Subscription:
        self._handlers.append(handler)

        def _detach() -> None:
            if handler in self._handlers:
                self._handlers.remove(handler)

        return FakeSubscription(_detach)
