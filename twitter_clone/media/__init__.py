"""Media Engine.

Manages WebRTC peer connections, live-stream playback, and Reels/video
playback (autoplay-on-focus, pause-off-focus, preload window management).

Also hosts the media upload coordinator and draft/attachment state
(:mod:`twitter_clone.media.upload`), which turns a local blob into a
backend/CDN-backed ``MediaRef`` through an injected uploader strategy
(Requirement 13).
"""

from __future__ import annotations

from twitter_clone.media.engine import MediaEngine, MediaHandle
from twitter_clone.media.upload import (
    DEFAULT_ALLOWED_KINDS,
    Attachment,
    AttachmentStatus,
    StrategyMediaUploadAdapter,
    UploadCoordinator,
    Uploader,
    UploadInterrupted,
)

__all__ = [
    "DEFAULT_ALLOWED_KINDS",
    "Attachment",
    "AttachmentStatus",
    "MediaEngine",
    "MediaHandle",
    "StrategyMediaUploadAdapter",
    "UploadCoordinator",
    "UploadInterrupted",
    "Uploader",
]
