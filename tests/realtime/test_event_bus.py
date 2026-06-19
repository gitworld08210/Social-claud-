"""Property-based + unit tests for the Realtime Event Bus dispatch + mapping.

Feature: twitter-clone-social-platform

These tests exercise the realtime *dispatch* layer
(:class:`twitter_clone.realtime.event_bus.EventBus`) and its end-to-end wiring
to the real DM and Live Streaming controllers. They cover the optional property
tasks 9.3 and 9.4:

* **Property 10** -- Single realtime dispatch (task 9.3): each known inbound
  event received while the connection is open invokes exactly one registered
  domain handler -- the one bound to that event type -- once, with the event
  payload, and no other handler fires.
* **Property 9** -- Inbound event mapping (task 9.4): driving real controllers
  through :meth:`EventBus.dispatch_inbound` makes the referenced conversation /
  participant / live stream reflect *exactly* the applied event.

Each property test's docstring is tagged
``Feature: twitter-clone-social-platform, Property N: <text>`` together with the
requirement clauses it validates, for traceability back to the design's
correctness properties.
"""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests import strategies as ds
from tests.fakes.realtime import FakeRealtimeAdapter
from twitter_clone.bil.mapping import encode_message
from twitter_clone.bil.types import ConnectionState, InboundEvent
from twitter_clone.controllers.dm_controller import DmController
from twitter_clone.controllers.live_controller import LiveStreamingController
from twitter_clone.domain.enums import LiveStreamState
from twitter_clone.domain.models import LiveStream, MediaRef, User
from twitter_clone.realtime.event_bus import (
    KNOWN_EVENT_TYPES,
    EventBus,
    EventType,
)

# ---------------------------------------------------------------------------
# Helpers / test doubles
# ---------------------------------------------------------------------------

#: The known event types as a deterministic, ordered list for sampling.
_KNOWN_TYPES: list[str] = sorted(KNOWN_EVENT_TYPES)


class _Recorder:
    """Records, per event type, every payload its bound handler is invoked with.

    A separate recording handler is created for each known event type via
    :meth:`handler_for`; the bus binds each as the sole handler for its type, so
    after a dispatch the recorder shows exactly which handler(s) fired and with
    what payload -- the observable needed to assert "exactly one handler".
    """

    def __init__(self) -> None:
        self.calls: dict[str, list[dict[str, Any]]] = {t: [] for t in _KNOWN_TYPES}

    def handler_for(self, event_type: str):
        """Return a recording handler bound to ``event_type``."""

        def _handler(payload: dict[str, Any]) -> None:
            self.calls[event_type].append(payload)

        return _handler

    @property
    def total_calls(self) -> int:
        """Total number of handler invocations recorded across all types."""
        return sum(len(payloads) for payloads in self.calls.values())


def _bus_with_recorders(
    state: ConnectionState = ConnectionState.OPEN,
) -> tuple[EventBus, _Recorder]:
    """Build a bus with a recording handler registered for every known type.

    The bus's connection state is set to ``state`` (default ``OPEN``) so callers
    can exercise both the dispatching (open) and inert (not-open) behaviours.
    """
    bus = EventBus()
    recorder = _Recorder()
    for event_type in _KNOWN_TYPES:
        bus.register(event_type, recorder.handler_for(event_type))
    bus.set_connection_state(state)
    return bus, recorder


def _unknown_event_types() -> st.SearchStrategy[str]:
    """Generate event-type strings that are NOT in :data:`KNOWN_EVENT_TYPES`."""
    return st.text(max_size=24).filter(lambda t: t not in KNOWN_EVENT_TYPES)


class _FakeMediaEngine:
    """Records ``publish`` / ``play`` / ``release`` calls; returns sentinels.

    A minimal stand-in for the :class:`~twitter_clone.media.engine.MediaEngine`
    boundary so the Live Streaming Controller can be wired to the bus without a
    real WebRTC/playback stack. The mapping tests do not publish/play, but the
    recorder keeps the double observable should a handler ever touch media.
    """

    def __init__(self) -> None:
        self.published: list[LiveStream] = []
        self.played: list[MediaRef] = []
        self.released: list[object] = []

    def publish(self, stream: LiveStream) -> object:
        self.published.append(stream)
        return object()

    def play(self, playback_ref: MediaRef) -> object:
        self.played.append(playback_ref)
        return object()

    def release(self, handle: object) -> None:
        self.released.append(handle)


def _host() -> User:
    return User(id="host-1", handle="@host", display_name="Host")


# ===========================================================================
# Property 10 (task 9.3): Single realtime dispatch
# ===========================================================================


class TestSingleRealtimeDispatch:
    """Feature: twitter-clone-social-platform, Property 10.

    Validates: Requirements 10.1.
    """

    @given(event_type=st.sampled_from(_KNOWN_TYPES), payload=ds.event_payloads())
    def test_known_event_invokes_exactly_one_handler_while_open(
        self, event_type: str, payload: dict[str, Any]
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 10: Single realtime
        dispatch -- for any known inbound event received while the connection is
        open, exactly one handler (the one bound to that event type) is invoked,
        once, with the event payload, and no other handler fires.

        Validates: Requirements 10.1
        """
        bus, recorder = _bus_with_recorders(ConnectionState.OPEN)

        bus.dispatch_inbound(InboundEvent(type=event_type, payload=payload))

        # Exactly one invocation overall, and it is the matching handler.
        assert recorder.total_calls == 1
        assert recorder.calls[event_type] == [payload]
        # The handler received the event's payload object itself.
        assert recorder.calls[event_type][0] is payload
        # Every other known handler stayed silent.
        for other in _KNOWN_TYPES:
            if other != event_type:
                assert recorder.calls[other] == []

    @given(
        state=st.sampled_from([ConnectionState.CONNECTING, ConnectionState.CLOSED]),
        event_type=st.sampled_from(_KNOWN_TYPES),
        payload=ds.event_payloads(),
    )
    def test_no_handler_fires_while_not_open(
        self, state: ConnectionState, event_type: str, payload: dict[str, Any]
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 10: Single realtime
        dispatch -- while the connection is NOT open (connecting/closed), a known
        inbound event invokes no handler at all.

        Validates: Requirements 10.1
        """
        bus, recorder = _bus_with_recorders(state)

        bus.dispatch_inbound(InboundEvent(type=event_type, payload=payload))

        assert recorder.total_calls == 0

    @given(event_type=_unknown_event_types(), payload=ds.event_payloads())
    def test_unknown_event_invokes_no_handler_and_does_not_raise(
        self, event_type: str, payload: dict[str, Any]
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 10: Single realtime
        dispatch -- an unknown event type (while open) invokes no handler and does
        not raise, leaving all handlers silent.

        Validates: Requirements 10.1
        """
        bus, recorder = _bus_with_recorders(ConnectionState.OPEN)

        # Must not raise for an unrecognized event type.
        bus.dispatch_inbound(InboundEvent(type=event_type, payload=payload))

        assert recorder.total_calls == 0

    def test_registering_second_handler_for_bound_type_raises(self) -> None:
        """Registering a second handler for an already-bound type raises
        ValueError (exactly one handler per type).

        Validates: Requirements 10.1
        """
        bus = EventBus()
        bus.register(EventType.MESSAGE_NEW, lambda payload: None)
        with pytest.raises(ValueError):
            bus.register(EventType.MESSAGE_NEW, lambda payload: None)

    def test_registering_handler_for_unknown_type_raises(self) -> None:
        """Registering a handler for an unknown event type raises ValueError.

        Validates: Requirements 10.1
        """
        bus = EventBus()
        with pytest.raises(ValueError):
            bus.register("does.not.exist", lambda payload: None)


# ===========================================================================
# Property 9 (task 9.4): Inbound event mapping
# ===========================================================================


class TestInboundEventMapping:
    """Feature: twitter-clone-social-platform, Property 9.

    Validates: Requirements 7.1, 7.4, 8.3, 8.4.
    """

    @staticmethod
    def _wire_dm() -> tuple[EventBus, DmController]:
        """Wire a real DM controller to a bus for ``message.new`` / ``presence``."""
        dm = DmController(FakeRealtimeAdapter(), current_user_id="me")
        bus = EventBus()
        bus.register(EventType.MESSAGE_NEW, dm.receive)
        bus.register(EventType.PRESENCE, dm.on_presence)
        bus.set_connection_state(ConnectionState.OPEN)
        return bus, dm

    @staticmethod
    def _wire_live(stream: LiveStream) -> tuple[EventBus, LiveStreamingController]:
        """Wire a real Live controller (with a pre-registered stream) to a bus."""
        live = LiveStreamingController(_FakeMediaEngine(), FakeRealtimeAdapter())
        live.register(stream)
        bus = EventBus()
        bus.register(EventType.STREAM_EVENT, live.apply_stream_event)
        bus.register(EventType.STREAM_VIEWER_COUNT, live.update_viewer_count)
        bus.set_connection_state(ConnectionState.OPEN)
        return bus, live

    @given(message=ds.messages())
    def test_message_new_appends_message_to_conversation(self, message) -> None:
        """Feature: twitter-clone-social-platform, Property 9: Inbound event
        mapping -- a ``message.new`` event dispatched through the bus appends the
        decoded message to exactly its conversation, reflecting the applied event.

        Validates: Requirements 7.1
        """
        bus, dm = self._wire_dm()
        payload = encode_message(message)

        bus.dispatch_inbound(InboundEvent(type=EventType.MESSAGE_NEW, payload=payload))

        rendered = dm.messages(message.conversation_id)
        assert len(rendered) == 1
        # The conversation reflects exactly the applied event (round-trip equal).
        assert rendered[0] == message

    @given(user_id=ds.ids(), state=st.text(min_size=1, max_size=24))
    def test_presence_updates_referenced_participant(
        self, user_id: str, state: str
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 9: Inbound event
        mapping -- a ``presence`` event dispatched through the bus updates exactly
        the referenced participant's presence to the applied state.

        Validates: Requirements 7.4
        """
        bus, dm = self._wire_dm()

        bus.dispatch_inbound(
            InboundEvent(
                type=EventType.PRESENCE,
                payload={"user_id": user_id, "state": state},
            )
        )

        assert dm.presence_of(user_id) == state

    @given(stream=ds.live_streams(), new_state=st.sampled_from(list(LiveStreamState)))
    def test_stream_event_updates_stream_state(
        self, stream: LiveStream, new_state: LiveStreamState
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 9: Inbound event
        mapping -- a ``stream.event`` dispatched through the bus changes the
        referenced (registered) stream's state to exactly the applied state.

        Validates: Requirements 8.3
        """
        bus, _live = self._wire_live(stream)

        bus.dispatch_inbound(
            InboundEvent(
                type=EventType.STREAM_EVENT,
                payload={"stream_id": stream.id, "state": new_state.value},
            )
        )

        assert stream.state is new_state

    @given(stream=ds.live_streams(), viewer_count=ds.counts())
    def test_viewer_count_updates_stream_count(
        self, stream: LiveStream, viewer_count: int
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 9: Inbound event
        mapping -- a ``stream.viewer_count`` event dispatched through the bus sets
        the referenced (registered) stream's viewer count to exactly the applied
        value.

        Validates: Requirements 8.4
        """
        bus, _live = self._wire_live(stream)

        bus.dispatch_inbound(
            InboundEvent(
                type=EventType.STREAM_VIEWER_COUNT,
                payload={"stream_id": stream.id, "viewer_count": viewer_count},
            )
        )

        assert stream.viewer_count == viewer_count

    def test_unrelated_stream_is_untouched_by_targeted_event(self) -> None:
        """A stream event targeting one stream id leaves a different registered
        stream's state unchanged (the event maps to exactly its target).

        Validates: Requirements 8.3
        """
        target = LiveStream(id="s-target", host=_host(), title="A", state=LiveStreamState.SCHEDULED)
        other = LiveStream(id="s-other", host=_host(), title="B", state=LiveStreamState.SCHEDULED)
        bus, live = self._wire_live(target)
        live.register(other)

        bus.dispatch_inbound(
            InboundEvent(
                type=EventType.STREAM_EVENT,
                payload={"stream_id": "s-target", "state": "live"},
            )
        )

        assert target.state is LiveStreamState.LIVE
        assert other.state is LiveStreamState.SCHEDULED
