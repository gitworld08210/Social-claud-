"""End-to-end integration tests wiring the whole client via ``build_app``.

Feature: twitter-clone-social-platform (task 16.2).

These tests exercise the fully composed :class:`twitter_clone.app.AppContainer`
produced by :func:`twitter_clone.app.build_app`, injecting the in-memory
test-only fake Backend Integration Layer adapters (``tests/fakes/``) plus minimal
in-test media/player doubles. They cover the cross-component flows the design
calls out for integration coverage: realtime handler wiring, feed pagination
deduplication, DM optimistic send + realtime receive, reels focus/playback,
reconnect re-subscribe/flush, live-stream events, and 1:1 call negotiation.

Unlike the per-controller suites, nothing here pokes a controller directly with a
hand-built collaborator: every component is reached through the wired container,
so the tests validate that the composition root (task 16.1) connected the parts
correctly -- in particular that the realtime event bus routes each inbound event
type to exactly one domain handler, and that dispatch only runs while the
connection is OPEN.

These are plain ``pytest`` tests (no Hypothesis): each flow is a single
deterministic scenario asserted against the fakes' recorded state.

TEST-ONLY: never imported by production code (Requirement 3).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from tests.fakes.realtime import FakeRealtimeAdapter
from tests.fakes.rest import FakeRestAdapter
from tests.fakes.signaling import FakeSignalingAdapter
from tests.fakes.upload import FakeMediaUploadAdapter
from twitter_clone.app import AppContainer, build_app
from twitter_clone.bil.mapping import encode_message
from twitter_clone.bil.result import Result, ok
from twitter_clone.bil.types import (
    SDP,
    Ack,
    AuthToken,
    IceCandidate,
    InboundEvent,
    OutboundEvent,
    ReelPage,
    SdpKind,
)
from twitter_clone.controllers.call_engine import CallMediaHandle
from twitter_clone.controllers.dm_controller import MessageDraft
from twitter_clone.domain.enums import CallKind, CallState, LiveStreamState, MessageStatus
from twitter_clone.domain.models import (
    Cursor,
    FeedPage,
    Id,
    LiveStream,
    MediaRef,
    Message,
    Post,
    Reel,
    User,
)
from twitter_clone.media.engine import MediaHandle
from twitter_clone.realtime.event_bus import EventType

# ---------------------------------------------------------------------------
# Minimal in-test media / player doubles
#
# The Media Engine, Call media controller, and Reel player are injected
# Protocols with no server-side Python implementation, so the wired container
# needs concrete doubles. These record just enough to assert the integration
# flows; they are intentionally tiny.
# ---------------------------------------------------------------------------


class _Handle:
    """A trivial opaque media/session handle (a ``MediaHandle`` / ``CallMediaHandle``)."""


class _FakeMediaEngine:
    """Records ``publish`` / ``play`` / ``release`` and hands back sentinels."""

    def __init__(self) -> None:
        self.published: list[LiveStream] = []
        self.played: list[MediaRef] = []
        self.released: list[MediaHandle] = []

    def publish(self, stream: LiveStream) -> MediaHandle:
        self.published.append(stream)
        return _Handle()

    def play(self, playback_ref: MediaRef) -> MediaHandle:
        self.played.append(playback_ref)
        return _Handle()

    def release(self, handle: MediaHandle) -> None:
        self.released.append(handle)


class _FakeCallMediaController:
    """Recording call media controller whose acquisition succeeds by default."""

    def __init__(self) -> None:
        self.acquired_kinds: list[CallKind] = []
        self.set_remote_calls: list[SDP] = []
        self.add_ice_calls: list[IceCandidate] = []
        self.toggle_mic_calls: list[bool] = []
        self.toggle_camera_calls: list[bool] = []
        self.release_calls = 0

    def acquire_local_media(self, kind: CallKind) -> CallMediaHandle | None:
        self.acquired_kinds.append(kind)
        return _Handle()

    def create_offer(self) -> SDP:
        return SDP(kind=SdpKind.OFFER, sdp="v=0 offer")

    def create_answer(self) -> SDP:
        return SDP(kind=SdpKind.ANSWER, sdp="v=0 answer")

    def set_remote(self, sdp: SDP) -> None:
        self.set_remote_calls.append(sdp)

    def add_ice(self, candidate: IceCandidate) -> None:
        self.add_ice_calls.append(candidate)

    def toggle_mic(self, on: bool) -> None:
        self.toggle_mic_calls.append(on)

    def toggle_camera(self, on: bool) -> None:
        self.toggle_camera_calls.append(on)

    def release(self) -> None:
        self.release_calls += 1


class _RecordingReelPlayer:
    """A recording :class:`ReelPlayer` double counting playback operations."""

    def __init__(self, reel: Reel) -> None:
        self.reel = reel
        self.play_count = 0
        self.pause_count = 0
        self.seek_count = 0
        self.release_count = 0

    def play(self) -> None:
        self.play_count += 1

    def pause(self) -> None:
        self.pause_count += 1

    def seek_to_start(self) -> None:
        self.seek_count += 1

    def release(self) -> None:
        self.release_count += 1


class _RecordingPlayerFactory:
    """A ``ReelPlayerFactory`` producing :class:`_RecordingReelPlayer` doubles."""

    def __init__(self) -> None:
        self.players: dict[Id, _RecordingReelPlayer] = {}

    def __call__(self, reel: Reel) -> _RecordingReelPlayer:
        player = _RecordingReelPlayer(reel)
        self.players[reel.id] = player
        return player


# ---------------------------------------------------------------------------
# Wiring bundle + builder
# ---------------------------------------------------------------------------


@dataclass
class _Wired:
    """A freshly wired container plus handles to its injected fakes/doubles."""

    container: AppContainer
    rest: FakeRestAdapter
    realtime: FakeRealtimeAdapter
    signaling: FakeSignalingAdapter
    upload: FakeMediaUploadAdapter
    media_engine: _FakeMediaEngine
    call_media: _FakeCallMediaController
    player_factory: _RecordingPlayerFactory
    sleeps: list[float] = field(default_factory=list)


def _wire() -> _Wired:
    """Compose the whole client through ``build_app`` with fakes + doubles."""
    rest = FakeRestAdapter()
    realtime = FakeRealtimeAdapter()
    signaling = FakeSignalingAdapter()
    upload = FakeMediaUploadAdapter()
    media_engine = _FakeMediaEngine()
    call_media = _FakeCallMediaController()
    player_factory = _RecordingPlayerFactory()
    sleeps: list[float] = []

    def _refresh() -> Result[AuthToken]:
        return ok(AuthToken(value="t"))

    container = build_app(
        rest_adapter=rest,
        realtime_adapter=realtime,
        signaling_adapter=signaling,
        media_upload_adapter=upload,
        media_engine=media_engine,
        call_media_controller=call_media,
        refresh_strategy=_refresh,
        reel_player_factory=player_factory,
        impression_reporter=lambda _reel_id: ok(None),
        sleeper=sleeps.append,
        jitter=lambda: 0.0,
        viewport_width=1440,
        initial_token=AuthToken(value="t"),
    )
    return _Wired(
        container=container,
        rest=rest,
        realtime=realtime,
        signaling=signaling,
        upload=upload,
        media_engine=media_engine,
        call_media=call_media,
        player_factory=player_factory,
        sleeps=sleeps,
    )


def _user(uid: str = "u1", handle: str = "@u", name: str = "User") -> User:
    return User(id=uid, handle=handle, display_name=name)


# ===========================================================================
# 1. Realtime handler wiring
# ===========================================================================


def test_event_bus_wires_exactly_one_handler_per_inbound_type() -> None:
    """The composition root registers exactly one handler for each realtime
    event type that flows over the event bus, and intentionally leaves
    ``call.signal`` unbound (call signaling uses the dedicated signaling adapter).

    Validates: Requirements 2.2, 10.1
    """
    wired = _wire()
    bus = wired.container.event_bus

    for event_type in (
        EventType.MESSAGE_NEW,
        EventType.MESSAGE_RECEIPT,
        EventType.PRESENCE,
        EventType.TYPING,
        EventType.STREAM_EVENT,
        EventType.STREAM_VIEWER_COUNT,
    ):
        assert bus.is_registered(event_type)

    # call.signal is deliberately NOT on the bus -- it is handled off the
    # dedicated signaling transport by the CallEngine.
    assert not bus.is_registered(EventType.CALL_SIGNAL)
    # The CallEngine did self-register its single handler on the signaling adapter.
    assert wired.signaling.handler_count == 1


# ===========================================================================
# 2. Feed pagination + deduplication
# ===========================================================================


def test_feed_pagination_dedupes_overlapping_pages() -> None:
    """Loading two overlapping feed pages through the wired Feed Controller
    yields a timeline with no duplicate post ids.

    Validates: Requirements 4.1
    """
    wired = _wire()
    author = _user("a1", "@author", "Author")

    def _post(pid: str) -> Post:
        return Post(id=pid, author=author, text="hello")

    # Page 2 re-includes p2 (overlap) and the wired controller must dedupe it.
    page1 = FeedPage(items=[_post("p1"), _post("p2")], next_cursor=Cursor(token="c1"))
    page2 = FeedPage(items=[_post("p2"), _post("p3")], next_cursor=None)
    wired.rest.seed_feed(page1, page2)

    assert wired.container.feed.load_next_page() is True
    assert wired.container.feed.load_next_page() is True

    ids = [post.id for post in wired.container.feed.items]
    assert ids == ["p1", "p2", "p3"]
    assert len(ids) == len(set(ids))
    assert wired.container.feed.at_end is True


# ===========================================================================
# 3. DM optimistic send + realtime receive
# ===========================================================================


def test_dm_send_then_realtime_receive_through_bus() -> None:
    """A DM optimistically sent through the wired controller reconciles to SENT
    on the seeded ack, and a ``message.new`` event injected on the realtime
    transport is routed through the bus to the DM controller and appended.

    Validates: Requirements 6.1, 7.1
    """
    wired = _wire()
    conversation = "conv-1"

    # Bring the connection OPEN so the bus dispatches inbound events.
    assert wired.container.connection.connect_once() is True

    # Optimistic send: seed exactly one ack so it reconciles to SENT.
    wired.realtime.seed_ack(Ack(server_id="srv-1", ts=100))
    sent = wired.container.dm.send_message(conversation, MessageDraft(text="hi there"))
    assert sent is not None
    assert sent.status is MessageStatus.SENT
    assert sent.id == "srv-1"

    # Inbound message.new pushed over the realtime transport -> dispatched by
    # the bus to DmController.receive, which appends it to the conversation.
    incoming = Message(
        local_id="peer-local-1",
        conversation_id=conversation,
        sender_id="peer",
        status=MessageStatus.SENT,
        id="srv-peer",
        text="hi back",
        created_at=200,
    )
    wired.realtime.inject_event(
        InboundEvent(type=EventType.MESSAGE_NEW, payload=encode_message(incoming))
    )

    rendered = wired.container.dm.messages(conversation)
    assert len(rendered) == 2
    assert any(m.id == "srv-1" for m in rendered)  # the optimistic send, acked
    assert any(m.local_id == "peer-local-1" for m in rendered)  # the received one


# ===========================================================================
# 4. Reels focus / playback
# ===========================================================================


def test_reels_open_then_focus_plays_focused_player() -> None:
    """Opening reels through the wired controller and focusing the first reel
    creates a player for it via the injected factory and autoplays it.

    Validates: Requirements 5.1, 5.2
    """
    wired = _wire()
    author = _user("a1", "@author", "Author")
    reel = Reel(
        id="r1",
        author=author,
        video_ref=MediaRef(url="https://cdn.example.com/x/y", mime_type="video/mp4"),
        duration_ms=1000,
    )
    # Single exhausted page so focusing does not trigger further loads.
    wired.rest.seed_reels(ReelPage(items=[reel], next_cursor=None))

    wired.container.reels.open()
    assert [r.id for r in wired.container.reels.items] == ["r1"]

    wired.container.reels_playback.set_focus(0)

    focused = wired.player_factory.players["r1"]
    assert focused.play_count >= 1
    assert wired.container.reels_playback.playing_reel_id == "r1"


# ===========================================================================
# 5. Reconnect re-subscribe + flush
# ===========================================================================


def test_reconnect_resubscribes_channels_and_flushes_queued_events() -> None:
    """Subscriptions and sends issued while the connection is closed are
    deferred/queued, then on the next successful connect the wired connection
    manager re-subscribes to exactly the prior channels and flushes the queue.

    Validates: Requirements 12.2
    """
    wired = _wire()
    connection = wired.container.connection

    # The manager starts CLOSED (build_app has not connected yet).
    assert connection.is_open is False

    connection.subscribe("chan-1")
    queued = connection.send(OutboundEvent(type="custom.event", payload={"k": "v"}))
    # While closed, the send is queued (not yet transmitted) and nothing has
    # actually been subscribed/sent on the transport.
    assert queued is None
    assert [e.type for e in connection.queued_events] == ["custom.event"]
    assert wired.realtime.subscriptions == []
    assert wired.realtime.sent_events == []

    assert connection.connect_once() is True

    # On re-establish: re-subscribe to exactly the prior channels and flush.
    assert "chan-1" in wired.realtime.subscriptions
    assert any(e.type == "custom.event" for e in wired.realtime.sent_events)
    assert connection.queued_events == []


# ===========================================================================
# 6. Live-stream events
# ===========================================================================


def test_live_stream_events_routed_through_bus_update_stream() -> None:
    """Inbound ``stream.event`` and ``stream.viewer_count`` pushed over the
    realtime transport are routed through the bus to the Live Streaming
    Controller, updating the registered stream's state and viewer count.

    Validates: Requirements 8.3, 8.4, 10.1
    """
    wired = _wire()
    stream = LiveStream(
        id="s1",
        host=_user("h1", "@host", "Host"),
        title="My Stream",
        state=LiveStreamState.SCHEDULED,
    )
    wired.container.live.register(stream)

    assert wired.container.connection.connect_once() is True

    wired.realtime.inject_event(
        InboundEvent(type=EventType.STREAM_EVENT, payload={"stream_id": "s1", "state": "live"})
    )
    assert stream.state is LiveStreamState.LIVE

    wired.realtime.inject_event(
        InboundEvent(
            type=EventType.STREAM_VIEWER_COUNT,
            payload={"stream_id": "s1", "viewer_count": 4242},
        )
    )
    assert stream.viewer_count == 4242


# ===========================================================================
# 7. Call negotiation
# ===========================================================================


def test_call_start_sends_offer_then_ice_connected_goes_active() -> None:
    """Starting a video call through the wired Call Engine acquires media and
    relays an SDP offer over the signaling adapter (CONNECTING); marking ICE
    connected drives the call to ACTIVE.

    Validates: Requirements 9.1
    """
    wired = _wire()
    peer = _user("peer-1", "@peer", "Peer")

    call = wired.container.call_engine.start_call(peer, CallKind.VIDEO)

    assert call.state is CallState.CONNECTING
    assert len(wired.signaling.sent_offers) >= 1
    assert wired.signaling.sent_offers[0][0] == call.id
    assert wired.call_media.acquired_kinds == [CallKind.VIDEO]

    wired.container.call_engine.mark_ice_connected(call)
    assert call.state is CallState.ACTIVE
