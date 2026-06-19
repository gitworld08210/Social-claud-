"""Abstract BIL adapter contracts.

These abstract base classes (``abc.ABC`` + ``@abstractmethod``) define the
single boundary between feature logic and the real backend. Controllers depend
*only* on these contracts; concrete adapters that talk to the user-provided API
are bound later (and test-only fakes live under ``tests/fakes/``). No concrete
implementation -- real or fake -- is defined here.

Each method returns a normalized :data:`~twitter_clone.bil.result.Result`,
giving controllers a uniform, typed success/failure branch (Requirement 2.5).

Method names use Python's ``snake_case`` convention; the mapping to the
design's interface names is one-to-one:

==========================  ====================================
Design (PascalCase)         This module (snake_case)
==========================  ====================================
``RestAdapter.getFeed``     ``RestAdapter.get_feed``
``RestAdapter.getThread``   ``RestAdapter.get_thread``
``RestAdapter.createPost``  ``RestAdapter.create_post``
``RealtimeAdapter.onEvent`` ``RealtimeAdapter.on_event``
``AuthManager.currentToken````AuthManager.current_token``
==========================  ====================================
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable

from twitter_clone.bil.result import Result
from twitter_clone.bil.types import (
    SDP,
    Ack,
    AuthToken,
    ChannelId,
    Connection,
    IceCandidate,
    InboundEvent,
    MediaBlob,
    MediaKind,
    MessagePage,
    OutboundEvent,
    PostDraft,
    ReelPage,
    SignalEvent,
    Subscription,
)
from twitter_clone.domain.models import (
    Conversation,
    Cursor,
    FeedPage,
    Id,
    LiveStream,
    MediaRef,
    Post,
)


class RestAdapter(ABC):
    """Request/response (HTTP) contracts for feed, threads, posts, DMs,
    reels, and live streams."""

    @abstractmethod
    def get_feed(self, cursor: Cursor | None, limit: int) -> Result[FeedPage]:
        """Fetch one page of the timeline.

        Precondition: ``limit > 0``. On success ``len(items) <= limit`` and a
        ``None`` next cursor signals the feed is exhausted.
        """
        ...

    @abstractmethod
    def get_thread(self, post_id: Id) -> Result[list[Post]]:
        """Fetch the reply thread rooted at ``post_id``."""
        ...

    @abstractmethod
    def create_post(self, draft: PostDraft) -> Result[Post]:
        """Create a post from a client-composed draft."""
        ...

    @abstractmethod
    def get_conversations(self) -> Result[list[Conversation]]:
        """Fetch the user's direct-message conversations."""
        ...

    @abstractmethod
    def get_messages(
        self, conversation_id: Id, cursor: Cursor | None
    ) -> Result[MessagePage]:
        """Fetch one page of message history for a conversation."""
        ...

    @abstractmethod
    def get_reels(self, cursor: Cursor | None, limit: int) -> Result[ReelPage]:
        """Fetch one page of reels.

        Precondition: ``limit > 0``. A ``None`` next cursor signals the reels
        list is exhausted.
        """
        ...

    @abstractmethod
    def get_live_streams(self) -> Result[list[LiveStream]]:
        """Fetch the currently relevant live streams."""
        ...


class RealtimeAdapter(ABC):
    """Persistent bidirectional (WebSocket) contract for realtime events."""

    @abstractmethod
    def connect(self, token: AuthToken) -> Result[Connection]:
        """Establish the realtime connection authenticated with ``token``."""
        ...

    @abstractmethod
    def subscribe(self, channel: ChannelId) -> Result[None]:
        """Subscribe to a realtime channel (returns ``Ok(None)`` on success)."""
        ...

    @abstractmethod
    def send(self, event: OutboundEvent) -> Result[Ack]:
        """Send an outbound event and return the server acknowledgement."""
        ...

    @abstractmethod
    def on_event(self, handler: Callable[[InboundEvent], None]) -> Subscription:
        """Register a handler for inbound events; returns an unsubscribe handle."""
        ...


class SignalingAdapter(ABC):
    """WebRTC negotiation transport for one-to-one calls."""

    @abstractmethod
    def send_offer(self, call_id: Id, sdp: SDP) -> Result[None]:
        """Send the SDP offer for ``call_id``."""
        ...

    @abstractmethod
    def send_answer(self, call_id: Id, sdp: SDP) -> Result[None]:
        """Send the SDP answer for ``call_id``."""
        ...

    @abstractmethod
    def send_ice_candidate(self, call_id: Id, candidate: IceCandidate) -> Result[None]:
        """Send a single ICE candidate for ``call_id``."""
        ...

    @abstractmethod
    def on_signal(self, handler: Callable[[SignalEvent], None]) -> Subscription:
        """Register a handler for inbound signaling events; returns a handle."""
        ...


class MediaUploadAdapter(ABC):
    """Contract for uploading media and resolving it to a CDN-backed ref."""

    @abstractmethod
    def upload(self, media: MediaBlob, kind: MediaKind) -> Result[MediaRef]:
        """Upload ``media`` and return a backend/CDN-resolved ``MediaRef``.

        Precondition: ``media.size > 0`` and ``kind`` is allowed.
        """
        ...


class AuthManager(ABC):
    """Provides, refreshes, and observes loss of the authentication token."""

    @abstractmethod
    def current_token(self) -> AuthToken | None:
        """Return the current token, or ``None`` if not authenticated."""
        ...

    @abstractmethod
    def refresh(self) -> Result[AuthToken]:
        """Obtain a refreshed token from the backend."""
        ...

    @abstractmethod
    def on_unauthorized(self, handler: Callable[[], None]) -> Subscription:
        """Register a handler invoked on an unauthorized response; returns a handle."""
        ...
