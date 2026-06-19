"""Media Engine contract -- the injected boundary for host publish and playback.

The design's Media Engine (Component 5 dependency) manages WebRTC peer
connections and live-stream playback. Those capabilities are browser/native
client APIs that have **no server-side Python implementation**; in this codebase
the engine is therefore expressed purely as an *injected interface* -- a
:class:`typing.Protocol` -- that the real client binds later. Feature logic (the
Live Streaming Controller) depends only on this contract, never on a concrete
media stack, exactly as it depends only on the Backend Integration Layer
contracts and never on a concrete endpoint.

The contract is intentionally tiny and transport-agnostic:

* :meth:`MediaEngine.publish` -- a host publishes a live stream's media and
  receives an opaque :data:`MediaHandle` for the active publish session.
* :meth:`MediaEngine.play` -- a viewer plays a stream from its CDN/SFU-resolved
  :class:`~twitter_clone.domain.models.MediaRef` and receives a
  :data:`MediaHandle` for the active playback session.
* :meth:`MediaEngine.release` -- tears down the session a handle refers to
  (stop publishing, stop playback, free the decoder/peer connection).

A :data:`MediaHandle` is an **opaque token**. The controller only stores handles
and hands them back to :meth:`MediaEngine.release`; it never inspects their
internals, so the real engine is free to make a handle whatever it needs (a
peer-connection wrapper, a player object, a session id, ...).

Pure standard library (``typing`` only).
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from twitter_clone.domain.models import LiveStream, MediaRef

__all__ = ["MediaEngine", "MediaHandle"]


@runtime_checkable
class MediaHandle(Protocol):
    """An opaque handle to an active media session (a publish or a playback).

    Returned by :meth:`MediaEngine.publish` / :meth:`MediaEngine.play` and later
    passed back to :meth:`MediaEngine.release`. It is deliberately structureless:
    consumers treat it as an opaque token and never read its internals, which
    lets the concrete engine bind any representation it likes.
    """


@runtime_checkable
class MediaEngine(Protocol):
    """The injected media boundary used by the Live Streaming Controller.

    A :class:`typing.Protocol` so any object exposing these three methods
    satisfies the contract -- the real WebRTC/playback engine in the client, or
    a test double in tests. No concrete implementation lives here.
    """

    def publish(self, stream: LiveStream) -> MediaHandle:
        """Publish the host media for ``stream`` and return its session handle.

        Called when a host starts a broadcast (Requirement 8.1). The returned
        handle identifies the live publish session and is later released when
        the broadcast ends (Requirement 8.6).
        """
        ...

    def play(self, playback_ref: MediaRef) -> MediaHandle:
        """Play a stream from ``playback_ref`` and return its playback handle.

        Called when a viewer opens a live stream (Requirement 8.2). The
        ``playback_ref`` is a backend/CDN-resolved handle (an HLS/LL-HLS
        manifest or SFU room ref), never a client-fabricated blob.
        """
        ...

    def release(self, handle: MediaHandle) -> None:
        """Tear down the publish or playback session identified by ``handle``.

        Idempotency is the engine's responsibility; the controller releases a
        given handle at most once.
        """
        ...
