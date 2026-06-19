"""Application composition root (task 16.1).

This module is the single place where the whole client is *wired together*: the
:class:`~twitter_clone.auth.TokenAuthManager`, the realtime
:class:`~twitter_clone.realtime.event_bus.EventBus` and
:class:`~twitter_clone.realtime.connection.RealtimeConnectionManager`, every
feature controller (feed, reels + playback, DM, live streaming, calls), the
:class:`~twitter_clone.media.upload.UploadCoordinator`, and the
:class:`~twitter_clone.ui.shell.UiShell`.

Two design requirements drive the shape of this module:

* **BIL-only injection (Requirement 2.2).** Every feature controller talks to
  the backend *only* through Backend Integration Layer *contracts*
  (:class:`~twitter_clone.bil.adapters.RestAdapter`,
  :class:`~twitter_clone.bil.adapters.RealtimeAdapter`,
  :class:`~twitter_clone.bil.adapters.SignalingAdapter`,
  :class:`~twitter_clone.bil.adapters.MediaUploadAdapter`) plus the injected
  media boundaries (:class:`~twitter_clone.media.engine.MediaEngine`,
  :class:`~twitter_clone.controllers.call_engine.CallMediaController`). Those
  abstractions are the **seam**: :func:`build_app` receives the *real* adapters
  by injection and constructs the graph around them. The production runtime
  passes the concrete, API-bound adapters here; tests pass the in-memory fakes
  from ``tests/fakes/``. This module imports **nothing** from ``tests`` -- no
  fake or fabricated data is reachable from the production runtime path
  (Requirement 3).

* **Exactly one realtime handler per event type (Requirement 10.1).** The
  composition root registers a single domain handler for each inbound realtime
  event type on the :class:`EventBus`, which itself enforces the
  one-handler-per-type invariant (a second ``register`` for the same type
  raises). The realtime transport is then connected to the bus via
  ``realtime_adapter.on_event(bus.dispatch_inbound)``, and the
  :class:`RealtimeConnectionManager` drives the bus's connection state
  (``state_sink = bus.set_connection_state``) using the auth token source
  (``token_source = auth.current_token``).

Event-type -> handler routing table wired here (Requirement 10.1):

==============================  =========================================
Realtime event type             Domain handler
==============================  =========================================
``message.new``                 ``DmController.receive``
``message.receipt``             ``DmController.update_status``
``presence``                    ``DmController.on_presence``
``typing``                      ``DmController.on_typing``
``stream.event``                ``LiveStreamingController.apply_stream_event``
``stream.viewer_count``         ``LiveStreamingController.update_viewer_count``
==============================  =========================================

**Call signaling (``call.signal``).** Call signaling does **not** flow over the
realtime event bus in this architecture: WebRTC negotiation has its own
dedicated transport, the :class:`~twitter_clone.bil.adapters.SignalingAdapter`.
The :class:`~twitter_clone.controllers.call_engine.CallEngine` registers its own
single inbound handler on that adapter (via ``SignalingAdapter.on_signal`` in
its constructor), so there is exactly one handler for inbound call signals and
it lives off the dedicated signaling transport. The bus therefore intentionally
leaves ``call.signal`` unbound; should a stray ``call.signal`` ever arrive over
the realtime transport, the bus logs a warning and leaves domain state unchanged
(Requirement 10.2). This keeps the two negotiation paths from double-handling a
single signal.

Everything here is pure standard library; no transport is bound in this module.
"""

from __future__ import annotations

from dataclasses import dataclass

from twitter_clone.auth import ReloginRouter, TokenAuthManager, TokenRefreshStrategy
from twitter_clone.bil.adapters import (
    MediaUploadAdapter,
    RealtimeAdapter,
    RestAdapter,
    SignalingAdapter,
)
from twitter_clone.bil.types import AuthToken, ChannelId, Subscription
from twitter_clone.controllers.call_engine import CallEngine, CallMediaController
from twitter_clone.controllers.dm_controller import DmController
from twitter_clone.controllers.feed_controller import DEFAULT_PAGE_SIZE, FeedController
from twitter_clone.controllers.live_controller import LiveStreamingController
from twitter_clone.controllers.reels_controller import (
    DEFAULT_REELS_PAGE_SIZE,
    ImpressionReporter,
    ReelPlayerFactory,
    ReelsController,
    ReelsPlaybackController,
)
from twitter_clone.domain.models import Id
from twitter_clone.media.engine import MediaEngine
from twitter_clone.media.upload import UploadCoordinator
from twitter_clone.realtime.connection import (
    Jitter,
    RealtimeConnectionManager,
    Sleeper,
)
from twitter_clone.realtime.event_bus import EventBus, EventType
from twitter_clone.ui.shell import DEFAULT_WIDE_BREAKPOINT, UiShell

__all__ = [
    "DEFAULT_BASE_DELAY",
    "DEFAULT_MAX_DELAY",
    "AppContainer",
    "build_app",
]

#: Default base backoff delay (seconds) for the realtime connection manager.
DEFAULT_BASE_DELAY: float = 1.0

#: Default ceiling on the realtime reconnect backoff delay (seconds).
DEFAULT_MAX_DELAY: float = 30.0


@dataclass(frozen=True)
class AppContainer:
    """The fully wired client object graph produced by :func:`build_app`.

    Holds every long-lived component constructed at composition time. The
    container is the application's root reference: holding it keeps the realtime
    ``on_event`` subscription (and thus the bus dispatch path) alive for the
    lifetime of the app.

    Attributes:
        auth: The token manager that supplies/refreshes the auth token for every
            adapter (Requirement 11).
        event_bus: The realtime event bus with exactly one handler per type.
        connection: The realtime (re)connection manager driving the bus's
            connection state.
        feed: The infinite-scroll feed controller.
        reels: The reels loading/pagination controller.
        reels_playback: The reels playback/focus/window controller (composes
            :attr:`reels`).
        dm: The direct-message controller (optimistic send + realtime receive).
        live: The live-streaming controller.
        call_engine: The 1:1 voice/video call engine (self-subscribed to the
            signaling adapter for inbound call signals).
        upload: The media upload coordinator (over the media-upload adapter).
        shell: The responsive UI shell controllers bind content into.
        realtime_subscription: The handle for the bus dispatch subscription on
            the realtime transport; retained so dispatch stays wired.
    """

    auth: TokenAuthManager
    event_bus: EventBus
    connection: RealtimeConnectionManager
    feed: FeedController
    reels: ReelsController
    reels_playback: ReelsPlaybackController
    dm: DmController
    live: LiveStreamingController
    call_engine: CallEngine
    upload: UploadCoordinator
    shell: UiShell
    realtime_subscription: Subscription


def build_app(
    *,
    rest_adapter: RestAdapter,
    realtime_adapter: RealtimeAdapter,
    signaling_adapter: SignalingAdapter,
    media_upload_adapter: MediaUploadAdapter,
    media_engine: MediaEngine,
    call_media_controller: CallMediaController,
    refresh_strategy: TokenRefreshStrategy,
    reel_player_factory: ReelPlayerFactory,
    impression_reporter: ImpressionReporter,
    sleeper: Sleeper,
    jitter: Jitter,
    viewport_width: int,
    initial_token: AuthToken | None = None,
    relogin_router: ReloginRouter | None = None,
    channels: list[ChannelId] | None = None,
    base_delay: float = DEFAULT_BASE_DELAY,
    max_delay: float = DEFAULT_MAX_DELAY,
    current_user_id: Id = "me",
    feed_page_size: int = DEFAULT_PAGE_SIZE,
    reels_page_size: int = DEFAULT_REELS_PAGE_SIZE,
    wide_breakpoint: int = DEFAULT_WIDE_BREAKPOINT,
) -> AppContainer:
    """Construct and wire the whole client from injected real adapters.

    This is the seam where the *real* Backend Integration Layer adapters and
    media boundaries are injected (Requirement 2.2): every feature controller is
    constructed with a BIL contract and therefore reaches the backend only
    through that contract -- never a concrete endpoint, and never test fakes
    (fakes are injected only by tests, which call this same factory with the
    in-memory doubles from ``tests/fakes/``).

    The factory also wires realtime dispatch so that each inbound event type maps
    to exactly one domain handler (Requirement 10.1); see the module docstring
    for the full routing table and the rationale for handling ``call.signal`` via
    the dedicated signaling adapter rather than the event bus.

    Args:
        rest_adapter: REST BIL contract (feed, threads, posts, DMs, reels,
            live streams).
        realtime_adapter: Realtime BIL contract (persistent event transport).
        signaling_adapter: WebRTC signaling BIL contract (call negotiation).
        media_upload_adapter: Media-upload BIL contract; its ``upload`` is used
            as the upload coordinator's backend strategy.
        media_engine: Injected media boundary for live publish/playback.
        call_media_controller: Injected local-media / peer-connection boundary
            for calls.
        refresh_strategy: Injected token-refresh strategy for the auth manager.
        reel_player_factory: Injected per-reel player factory for reels playback.
        impression_reporter: Injected BIL-bound seam for reporting reel view
            impressions.
        sleeper: Injected wait primitive for the reconnect loop.
        jitter: Injected jitter source added to each backoff delay.
        viewport_width: Initial viewport width for the UI shell.
        initial_token: The auth token obtained at login, if already available.
        relogin_router: Callback routing the user to re-login on refresh failure.
        channels: Initial realtime channels to (re-)subscribe to.
        base_delay: Base reconnect backoff delay (seconds).
        max_delay: Ceiling on the reconnect backoff delay (seconds).
        current_user_id: Identifier stamped as the sender of locally composed
            messages.
        feed_page_size: Page size for the feed controller.
        reels_page_size: Page size for the reels controller.
        wide_breakpoint: Wide-layout breakpoint for the UI shell.

    Returns:
        A fully wired :class:`AppContainer`.
    """
    # --- Authentication ---------------------------------------------------
    # The token manager is the single source of the auth token every adapter
    # attaches to its outbound requests (Requirement 11.1).
    auth = TokenAuthManager(
        refresh_strategy,
        initial_token=initial_token,
        relogin_router=relogin_router,
    )

    # --- Realtime event bus ----------------------------------------------
    # The bus enforces exactly one handler per event type (Requirement 10.1).
    event_bus = EventBus()

    # --- Feature controllers (each depends ONLY on BIL contracts) ---------
    feed = FeedController(rest_adapter, page_size=feed_page_size)

    reels = ReelsController(
        rest_adapter,
        impression_reporter,
        page_size=reels_page_size,
    )
    reels_playback = ReelsPlaybackController(reels, reel_player_factory)

    dm = DmController(realtime_adapter, current_user_id=current_user_id)

    live = LiveStreamingController(media_engine, realtime_adapter)

    # The call engine self-registers its single inbound-signal handler on the
    # signaling adapter (SignalingAdapter.on_signal) in its constructor, so call
    # signaling is handled off the dedicated signaling transport -- not the bus.
    call_engine = CallEngine(signaling_adapter, call_media_controller)

    # Media upload is coordinated through the media-upload BIL contract: the
    # adapter's ``upload`` is the injected backend strategy (nothing fabricated).
    upload = UploadCoordinator(media_upload_adapter.upload)

    # --- UI shell ---------------------------------------------------------
    shell = UiShell(viewport_width, wide_breakpoint)

    # --- Wire the realtime event bus (Requirement 10.1) -------------------
    # Exactly one handler per inbound event type. The bus raises if any type is
    # registered twice, so this table is the single authority for routing.
    event_bus.register(EventType.MESSAGE_NEW, dm.receive)
    event_bus.register(EventType.MESSAGE_RECEIPT, dm.update_status)
    event_bus.register(EventType.PRESENCE, dm.on_presence)
    event_bus.register(EventType.TYPING, dm.on_typing)
    event_bus.register(EventType.STREAM_EVENT, live.apply_stream_event)
    event_bus.register(EventType.STREAM_VIEWER_COUNT, live.update_viewer_count)
    # EventType.CALL_SIGNAL is intentionally left unbound here: inbound call
    # signals arrive over the dedicated SignalingAdapter (see module docstring),
    # where the CallEngine is the single handler.

    # --- Connect the realtime transport to the bus -----------------------
    # Inbound events flow transport -> bus.dispatch_inbound -> single handler.
    realtime_subscription = realtime_adapter.on_event(event_bus.dispatch_inbound)

    # The connection manager owns (re)connection and drives the bus's connection
    # state; it reads the current token from the auth manager for each attempt.
    connection = RealtimeConnectionManager(
        realtime_adapter,
        auth.current_token,
        event_bus,
        sleeper=sleeper,
        jitter=jitter,
        base_delay=base_delay,
        max_delay=max_delay,
        channels=channels,
    )

    return AppContainer(
        auth=auth,
        event_bus=event_bus,
        connection=connection,
        feed=feed,
        reels=reels,
        reels_playback=reels_playback,
        dm=dm,
        live=live,
        call_engine=call_engine,
        upload=upload,
        shell=shell,
        realtime_subscription=realtime_subscription,
    )
