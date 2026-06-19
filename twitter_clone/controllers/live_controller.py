"""Live Streaming Controller -- broadcast, watch, lifecycle, viewer count, chat.

This module implements the Live Streaming Controller (design Component 5). It
coordinates two injected boundaries -- the :class:`~twitter_clone.media.engine.MediaEngine`
(host publish / viewer playback) and the realtime layer
(:class:`~twitter_clone.bil.adapters.RealtimeAdapter`, used to transmit live
chat as an :class:`~twitter_clone.bil.types.OutboundEvent`) -- and owns a
*registry of known live streams by id* so the realtime event handlers can find
the stream an inbound event targets.

Responsibilities (task 11.1):

* :meth:`LiveStreamingController.start_broadcast` -- a host starts a broadcast:
  publish the host media through the Media Engine and set the stream state to
  ``LIVE`` (Requirement 8.1).
* :meth:`LiveStreamingController.watch` -- a viewer opens a ``LIVE`` stream:
  play it through the Media Engine using its playback reference
  (Requirement 8.2).
* :meth:`LiveStreamingController.apply_stream_event` -- apply an inbound
  ``stream.event`` to the corresponding stream (lifecycle state changes); the
  handler the Realtime Event Bus routes ``STREAM_EVENT`` to (Requirement 8.3).
* :meth:`LiveStreamingController.update_viewer_count` -- apply an inbound
  ``stream.viewer_count`` update to the corresponding stream; the handler the
  bus routes ``STREAM_VIEWER_COUNT`` to (Requirement 8.4).
* :meth:`LiveStreamingController.send_chat` -- transmit a live chat message
  through the realtime layer as an ``OutboundEvent`` (Requirement 8.5).
* :meth:`LiveStreamingController.end_broadcast` -- a host ends a broadcast: set
  the stream state to ``ENDED`` and release the host media (Requirement 8.6).

Both collaborators are injected via the constructor so the production runtime
binds the real engine/adapter while tests bind doubles. Everything here is pure
standard library and depends only on contracts, never concrete transports.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, Final
from uuid import uuid4

from twitter_clone.bil.adapters import RealtimeAdapter
from twitter_clone.bil.result import Result
from twitter_clone.bil.types import Ack, OutboundEvent
from twitter_clone.domain.enums import LiveStreamState
from twitter_clone.domain.models import Id, LiveStream, User
from twitter_clone.media.engine import MediaEngine, MediaHandle

__all__ = ["LIVE_CHAT_EVENT", "LiveStreamingController"]

logger: Final = logging.getLogger(__name__)

#: Outbound realtime event type used to transmit a live chat message
#: (Requirement 8.5). The concrete payload shape is bound to the real API later.
LIVE_CHAT_EVENT: Final = "stream.chat"


def _default_id_factory() -> str:
    """Return a fresh client-generated stream identifier (uuid4 hex).

    Injectable via :class:`LiveStreamingController` so tests can supply
    deterministic ids.
    """
    return uuid4().hex


class LiveStreamingController:
    """Drives broadcasting, watching, lifecycle, viewer count, and live chat.

    The controller keeps a registry of the live streams it knows about (keyed by
    id) and, for streams it is hosting, the Media Engine handle of the active
    publish session so it can be released when the broadcast ends.

    Args:
        media_engine: The injected Media Engine boundary used to publish host
            media and play viewer streams.
        realtime_adapter: The Backend Integration Layer realtime contract used
            to transmit live chat as an :class:`OutboundEvent`.
        id_factory: Factory producing fresh stream ids for locally started
            broadcasts. Defaults to uuid4 hex; injectable for deterministic
            tests.
    """

    def __init__(
        self,
        media_engine: MediaEngine,
        realtime_adapter: RealtimeAdapter,
        *,
        id_factory: Callable[[], str] = _default_id_factory,
    ) -> None:
        self._media = media_engine
        self._realtime = realtime_adapter
        self._id_factory = id_factory

        # Registry of known streams by id (Requirement 8.3/8.4 lookup target).
        self._streams: dict[Id, LiveStream] = {}
        # Active host publish handles by stream id (released on end_broadcast).
        self._host_handles: dict[Id, MediaHandle] = {}

    # ------------------------------------------------------------------
    # Registry access
    # ------------------------------------------------------------------

    def register(self, stream: LiveStream) -> None:
        """Add (or refresh) a stream in the registry keyed by its id.

        Inbound stream events and viewer-count updates resolve their target
        through this registry, so any stream a viewer or host interacts with is
        registered here.
        """
        self._streams[stream.id] = stream

    def get(self, stream_id: Id) -> LiveStream | None:
        """Return the registered stream with ``stream_id``, or ``None``."""
        return self._streams.get(stream_id)

    @property
    def streams(self) -> dict[Id, LiveStream]:
        """A snapshot copy of the registry (id -> stream)."""
        return dict(self._streams)

    # ------------------------------------------------------------------
    # Broadcast (host side)
    # ------------------------------------------------------------------

    def start_broadcast(self, host: User, title: str) -> LiveStream:
        """Start a broadcast: publish host media and set the state to ``LIVE``.

        Implements Requirement 8.1. A new :class:`LiveStream` is created for the
        host, its media is published through the Media Engine, and only then is
        its state set to ``LIVE``. The publish handle is retained so the host
        media can be released when the broadcast ends (Requirement 8.6), and the
        stream is registered so inbound events can target it.

        Args:
            host: The user starting the broadcast.
            title: The broadcast title.

        Returns:
            The newly created, now-``LIVE`` :class:`LiveStream`.
        """
        stream = LiveStream(
            id=self._id_factory(),
            host=host,
            title=title,
            state=LiveStreamState.SCHEDULED,
        )

        # Req 8.1: publish the host media through the Media Engine, THEN mark
        # the stream Live.
        handle = self._media.publish(stream)
        stream.state = LiveStreamState.LIVE

        self._host_handles[stream.id] = handle
        self.register(stream)
        return stream

    def end_broadcast(self, stream: LiveStream) -> None:
        """End a broadcast: set the state to ``ENDED`` and release host media.

        Implements Requirement 8.6. The stream is marked ``ENDED`` and the
        retained host publish handle (if any) is released through the Media
        Engine. The stream remains in the registry in its ``ENDED`` state. Safe
        to call once per broadcast; a stream with no tracked handle is simply
        marked ended.
        """
        stream.state = LiveStreamState.ENDED
        self.register(stream)

        handle = self._host_handles.pop(stream.id, None)
        if handle is not None:
            self._media.release(handle)

    # ------------------------------------------------------------------
    # Watch (viewer side)
    # ------------------------------------------------------------------

    def watch(self, stream: LiveStream) -> MediaHandle | None:
        """Open a stream as a viewer; play it if it is ``LIVE``.

        Implements Requirement 8.2: when a viewer opens a live stream whose
        state is ``LIVE``, it is played through the Media Engine using its
        playback reference. The stream is registered regardless of state so that
        subsequent stream/viewer-count events can target it.

        Args:
            stream: The stream the viewer opened.

        Returns:
            The :data:`MediaHandle` for the active playback session, or ``None``
            if the stream is not ``LIVE`` or has no playback reference (nothing
            to play).
        """
        self.register(stream)

        if stream.state is not LiveStreamState.LIVE:
            return None
        if stream.playback_ref is None:
            # Live but no resolvable playback reference: nothing to play.
            logger.warning(
                "cannot watch live stream %r: no playback reference", stream.id
            )
            return None

        # Req 8.2: play via the stream's playback reference.
        return self._media.play(stream.playback_ref)

    # ------------------------------------------------------------------
    # Inbound realtime handlers (wired to the Realtime Event Bus)
    # ------------------------------------------------------------------

    def apply_stream_event(self, payload: dict[str, Any]) -> None:
        """Apply an inbound ``stream.event`` to the corresponding stream.

        Implements Requirement 8.3 and is the handler the Realtime Event Bus
        routes ``EventType.STREAM_EVENT`` to. The payload identifies a stream by
        ``stream_id`` and may carry a new lifecycle ``state``
        (``"scheduled"`` / ``"live"`` / ``"ended"``). If the target stream is
        unknown or the payload is malformed, domain state is left unchanged
        (mirroring the bus's safety guarantee for events it cannot apply).

        Args:
            payload: The inbound event payload. Recognized keys:
                ``stream_id`` (str) and optional ``state`` (str).
        """
        stream = self._resolve_stream(payload)
        if stream is None:
            return

        raw_state = payload.get("state")
        if raw_state is None:
            # A stream event with no recognized state change: nothing to apply.
            return
        if not isinstance(raw_state, str):
            logger.warning(
                "ignoring stream event for %r: non-string state %r",
                stream.id,
                raw_state,
            )
            return
        try:
            new_state = LiveStreamState(raw_state)
        except ValueError:
            logger.warning(
                "ignoring stream event for %r: unknown state %r",
                stream.id,
                raw_state,
            )
            return

        stream.state = new_state

    def update_viewer_count(self, payload: dict[str, Any]) -> None:
        """Apply an inbound viewer-count update to the corresponding stream.

        Implements Requirement 8.4 and is the handler the Realtime Event Bus
        routes ``EventType.STREAM_VIEWER_COUNT`` to. The payload identifies a
        stream by ``stream_id`` and carries the new ``viewer_count``. If the
        target stream is unknown or the payload is malformed (missing/negative/
        non-integer count), domain state is left unchanged.

        Args:
            payload: The inbound event payload. Recognized keys:
                ``stream_id`` (str) and ``viewer_count`` (non-negative int).
        """
        stream = self._resolve_stream(payload)
        if stream is None:
            return

        raw_count = payload.get("viewer_count")
        # Reject bools (a subclass of int) and any non-int / negative value.
        if isinstance(raw_count, bool) or not isinstance(raw_count, int):
            logger.warning(
                "ignoring viewer-count update for %r: invalid count %r",
                stream.id,
                raw_count,
            )
            return
        if raw_count < 0:
            logger.warning(
                "ignoring viewer-count update for %r: negative count %d",
                stream.id,
                raw_count,
            )
            return

        stream.viewer_count = raw_count

    # ------------------------------------------------------------------
    # Live chat (outbound)
    # ------------------------------------------------------------------

    def send_chat(self, stream_id: Id, text: str) -> Result[Ack]:
        """Transmit a live chat message through the realtime layer.

        Implements Requirement 8.5: a live chat message is transmitted through
        the realtime layer as an :class:`OutboundEvent` (the realtime adapter is
        the transport the Realtime Event Bus is built on). The normalized
        :data:`Result` of the send is returned so callers can surface a failure.

        Args:
            stream_id: Id of the live stream the chat belongs to.
            text: The chat message text.

        Returns:
            The :data:`Result` of the realtime send (``Ok(Ack)`` on success).
        """
        event = OutboundEvent(
            type=LIVE_CHAT_EVENT,
            payload={"stream_id": stream_id, "text": text},
        )
        return self._realtime.send(event)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _resolve_stream(self, payload: dict[str, Any]) -> LiveStream | None:
        """Resolve the target stream for an inbound event payload.

        Returns the registered stream identified by the payload's ``stream_id``,
        or ``None`` (logging a warning) if the id is missing, not a string, or
        not present in the registry -- in which case the caller leaves domain
        state unchanged.
        """
        raw_id = payload.get("stream_id")
        if not isinstance(raw_id, str):
            logger.warning(
                "ignoring stream event: missing or non-string stream_id %r",
                raw_id,
            )
            return None
        stream = self._streams.get(raw_id)
        if stream is None:
            logger.warning(
                "ignoring stream event: no registered stream with id %r", raw_id
            )
            return None
        return stream
