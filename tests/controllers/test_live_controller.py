"""Unit tests for :class:`LiveStreamingController` lifecycle and event handling.

These exercise the Live Streaming Controller (design Component 5) against test
doubles for its two injected boundaries: a fake Media Engine that records
``publish`` / ``play`` / ``release`` calls and hands back sentinel handles, and
the deterministic :class:`~tests.fakes.realtime.FakeRealtimeAdapter` for live
chat transmission.

Covered behaviour (Requirements 8.1-8.6):

* ``start_broadcast`` publishes host media and marks the stream ``LIVE`` (8.1).
* ``watch`` plays a ``LIVE`` stream with a playback ref, and refuses otherwise
  (8.2).
* ``apply_stream_event`` applies lifecycle transitions and ignores unknown
  streams / malformed states (8.3).
* ``update_viewer_count`` updates the count and rejects invalid values (8.4).
* ``send_chat`` emits an ``OutboundEvent`` through the realtime layer (8.5).
* ``end_broadcast`` marks the stream ``ENDED`` and releases the host handle
  (8.6).

The controller's registry helpers (``register`` / ``get`` / ``streams``) are
also exercised as part of these flows.

Pure standard library + project doubles; no network, no randomness. Domain
objects are constructed directly so the suite has no Hypothesis dependency.
"""

from __future__ import annotations

from dataclasses import dataclass

from tests.fakes.realtime import FakeRealtimeAdapter
from twitter_clone.bil.result import Ok
from twitter_clone.bil.types import Ack
from twitter_clone.controllers.live_controller import (
    LIVE_CHAT_EVENT,
    LiveStreamingController,
)
from twitter_clone.domain.enums import LiveStreamState
from twitter_clone.domain.models import LiveStream, MediaRef, User

# ---------------------------------------------------------------------------
# Test doubles / fixtures
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _SentinelHandle:
    """An opaque sentinel media handle the fake engine hands back.

    Satisfies the structureless :class:`MediaHandle` protocol; the controller
    only stores it and passes it back to ``release``.
    """

    name: str


class FakeMediaEngine:
    """Records ``publish`` / ``play`` / ``release`` calls; returns sentinels.

    Each ``publish`` / ``play`` returns a fresh :class:`_SentinelHandle` so a
    test can assert which exact handle is later released.
    """

    def __init__(self) -> None:
        self.published: list[LiveStream] = []
        self.played: list[MediaRef] = []
        self.released: list[_SentinelHandle] = []
        self._seq = 0

    def publish(self, stream: LiveStream) -> _SentinelHandle:
        self.published.append(stream)
        self._seq += 1
        return _SentinelHandle(name=f"publish-{self._seq}")

    def play(self, playback_ref: MediaRef) -> _SentinelHandle:
        self.played.append(playback_ref)
        self._seq += 1
        return _SentinelHandle(name=f"play-{self._seq}")

    def release(self, handle: _SentinelHandle) -> None:
        self.released.append(handle)


def _user(uid: str = "u1") -> User:
    return User(id=uid, handle="@host", display_name="Host")


def _media_ref() -> MediaRef:
    return MediaRef(url="https://cdn.example.com/a/b", mime_type="video/mp4")


def _controller() -> tuple[LiveStreamingController, FakeMediaEngine, FakeRealtimeAdapter]:
    engine = FakeMediaEngine()
    realtime = FakeRealtimeAdapter()
    counter = {"n": 0}

    def _ids() -> str:
        counter["n"] += 1
        return f"stream-{counter['n']}"

    controller = LiveStreamingController(engine, realtime, id_factory=_ids)
    return controller, engine, realtime


def _stream(
    *,
    state: LiveStreamState = LiveStreamState.LIVE,
    playback_ref: MediaRef | None = None,
    sid: str = "s-ext",
    viewer_count: int = 0,
) -> LiveStream:
    return LiveStream(
        id=sid,
        host=_user(),
        title="Title",
        state=state,
        playback_ref=playback_ref,
        viewer_count=viewer_count,
    )


# ---------------------------------------------------------------------------
# start_broadcast (Requirement 8.1)
# ---------------------------------------------------------------------------


def test_start_broadcast_publishes_host_media_and_sets_live() -> None:
    """Validates: Requirements 8.1"""
    controller, engine, _ = _controller()

    stream = controller.start_broadcast(_user(), "My Broadcast")

    # The exact stream object was published through the Media Engine.
    assert engine.published == [stream]
    # And only after publishing is it marked LIVE.
    assert stream.state is LiveStreamState.LIVE
    assert stream.title == "My Broadcast"


def test_start_broadcast_registers_the_stream() -> None:
    """Validates: Requirements 8.1"""
    controller, _, _ = _controller()

    stream = controller.start_broadcast(_user(), "Live now")

    assert controller.get(stream.id) is stream
    assert stream.id in controller.streams


def test_start_broadcast_retains_publish_handle_for_release() -> None:
    """Validates: Requirements 8.1, 8.6"""
    controller, engine, _ = _controller()

    stream = controller.start_broadcast(_user(), "Live now")
    # Retained handle is the one the engine returned from publish; proven by
    # ending the broadcast and observing exactly that handle released.
    controller.end_broadcast(stream)

    assert len(engine.released) == 1


# ---------------------------------------------------------------------------
# watch (Requirement 8.2)
# ---------------------------------------------------------------------------


def test_watch_live_stream_with_playback_ref_plays() -> None:
    """Validates: Requirements 8.2"""
    controller, engine, _ = _controller()
    ref = _media_ref()
    stream = _stream(state=LiveStreamState.LIVE, playback_ref=ref)

    handle = controller.watch(stream)

    assert handle is not None
    assert engine.played == [ref]
    # The watched stream is registered for subsequent inbound events.
    assert controller.get(stream.id) is stream


def test_watch_non_live_stream_returns_none_and_does_not_play() -> None:
    """Validates: Requirements 8.2"""
    controller, engine, _ = _controller()
    stream = _stream(state=LiveStreamState.SCHEDULED, playback_ref=_media_ref())

    handle = controller.watch(stream)

    assert handle is None
    assert engine.played == []


def test_watch_live_stream_without_playback_ref_returns_none() -> None:
    """Validates: Requirements 8.2"""
    controller, engine, _ = _controller()
    stream = _stream(state=LiveStreamState.LIVE, playback_ref=None)

    handle = controller.watch(stream)

    assert handle is None
    assert engine.played == []


def test_watch_ended_stream_returns_none() -> None:
    """Validates: Requirements 8.2"""
    controller, engine, _ = _controller()
    stream = _stream(state=LiveStreamState.ENDED, playback_ref=_media_ref())

    assert controller.watch(stream) is None
    assert engine.played == []


# ---------------------------------------------------------------------------
# apply_stream_event (Requirement 8.3)
# ---------------------------------------------------------------------------


def test_apply_stream_event_applies_scheduled_to_live_to_ended() -> None:
    """Validates: Requirements 8.3"""
    controller, _, _ = _controller()
    stream = _stream(state=LiveStreamState.SCHEDULED, sid="s1")
    controller.register(stream)

    controller.apply_stream_event({"stream_id": "s1", "state": "live"})
    assert stream.state is LiveStreamState.LIVE

    controller.apply_stream_event({"stream_id": "s1", "state": "ended"})
    assert stream.state is LiveStreamState.ENDED


def test_apply_stream_event_unknown_stream_id_leaves_state_unchanged() -> None:
    """Validates: Requirements 8.3"""
    controller, _, _ = _controller()
    stream = _stream(state=LiveStreamState.LIVE, sid="known")
    controller.register(stream)

    controller.apply_stream_event({"stream_id": "missing", "state": "ended"})

    assert stream.state is LiveStreamState.LIVE


def test_apply_stream_event_unknown_state_leaves_state_unchanged() -> None:
    """Validates: Requirements 8.3"""
    controller, _, _ = _controller()
    stream = _stream(state=LiveStreamState.LIVE, sid="s1")
    controller.register(stream)

    controller.apply_stream_event({"stream_id": "s1", "state": "paused"})

    assert stream.state is LiveStreamState.LIVE


def test_apply_stream_event_malformed_payload_leaves_state_unchanged() -> None:
    """Validates: Requirements 8.3"""
    controller, _, _ = _controller()
    stream = _stream(state=LiveStreamState.LIVE, sid="s1")
    controller.register(stream)

    # Non-string state, missing state, and non-string id are all ignored.
    controller.apply_stream_event({"stream_id": "s1", "state": 42})
    controller.apply_stream_event({"stream_id": "s1"})
    controller.apply_stream_event({"stream_id": 99, "state": "ended"})

    assert stream.state is LiveStreamState.LIVE


# ---------------------------------------------------------------------------
# update_viewer_count (Requirement 8.4)
# ---------------------------------------------------------------------------


def test_update_viewer_count_updates_target_stream() -> None:
    """Validates: Requirements 8.4"""
    controller, _, _ = _controller()
    stream = _stream(sid="s1", viewer_count=0)
    controller.register(stream)

    controller.update_viewer_count({"stream_id": "s1", "viewer_count": 1234})

    assert stream.viewer_count == 1234


def test_update_viewer_count_rejects_negative_and_unknown() -> None:
    """Validates: Requirements 8.4"""
    controller, _, _ = _controller()
    stream = _stream(sid="s1", viewer_count=5)
    controller.register(stream)

    controller.update_viewer_count({"stream_id": "s1", "viewer_count": -1})
    assert stream.viewer_count == 5

    controller.update_viewer_count({"stream_id": "missing", "viewer_count": 9})
    assert stream.viewer_count == 5


def test_update_viewer_count_rejects_non_int_and_bool() -> None:
    """Validates: Requirements 8.4"""
    controller, _, _ = _controller()
    stream = _stream(sid="s1", viewer_count=7)
    controller.register(stream)

    controller.update_viewer_count({"stream_id": "s1", "viewer_count": "10"})
    assert stream.viewer_count == 7

    # bool is a subclass of int but must be rejected.
    controller.update_viewer_count({"stream_id": "s1", "viewer_count": True})
    assert stream.viewer_count == 7

    controller.update_viewer_count({"stream_id": "s1"})
    assert stream.viewer_count == 7


# ---------------------------------------------------------------------------
# send_chat (Requirement 8.5)
# ---------------------------------------------------------------------------


def test_send_chat_emits_outbound_event_and_returns_result() -> None:
    """Validates: Requirements 8.5"""
    controller, _, realtime = _controller()

    result = controller.send_chat("s1", "hello world")

    assert len(realtime.sent_events) == 1
    event = realtime.sent_events[0]
    assert event.type == LIVE_CHAT_EVENT
    assert event.payload == {"stream_id": "s1", "text": "hello world"}
    assert isinstance(result, Ok)
    assert isinstance(result.value, Ack)


def test_send_chat_surfaces_adapter_result() -> None:
    """Validates: Requirements 8.5"""
    controller, _, realtime = _controller()
    seeded = Ack(server_id="ack-1", ts=1)
    realtime.seed_ack(seeded)

    result = controller.send_chat("s1", "hi")

    assert isinstance(result, Ok)
    assert result.value is seeded


# ---------------------------------------------------------------------------
# end_broadcast (Requirement 8.6)
# ---------------------------------------------------------------------------


def test_end_broadcast_sets_ended_and_releases_host_handle_once() -> None:
    """Validates: Requirements 8.6"""
    controller, engine, _ = _controller()
    stream = controller.start_broadcast(_user(), "Live now")
    assert engine.published == [stream]  # publish did occur

    controller.end_broadcast(stream)

    assert stream.state is LiveStreamState.ENDED
    # Exactly one release, of the handle returned by the earlier publish.
    assert len(engine.released) == 1
    assert engine.released[0].name == "publish-1"


def test_end_broadcast_without_tracked_handle_just_marks_ended() -> None:
    """Validates: Requirements 8.6"""
    controller, engine, _ = _controller()
    # A stream the controller never published (e.g. an externally watched one).
    stream = _stream(state=LiveStreamState.LIVE, sid="ext")
    controller.register(stream)

    controller.end_broadcast(stream)

    assert stream.state is LiveStreamState.ENDED
    assert engine.released == []
