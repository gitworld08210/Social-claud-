"""Typed domain models as dataclasses.

These correspond directly to the structures in the design's *Data Models*
section. They are transport-agnostic: the Backend Integration Layer converts
wire payloads into these models and back, and controllers operate purely on
them.

Validation rules (encoded here and in :mod:`twitter_clone.domain.validation`):

* ``Post.text`` length is within a configured limit, AND a ``Post`` must have
  non-empty ``text`` OR at least one ``media`` item.
* ``Message.status`` advances only along ``PENDING -> SENT -> DELIVERED ->
  READ`` with ``FAILED`` reachable only from ``PENDING`` (enforced by
  :mod:`twitter_clone.domain.validation`).
* ``Cursor`` is opaque and backend-defined; the client never synthesizes one.
* Every renderable media handle is a ``MediaRef`` resolved from the
  backend/CDN -- never a client-fabricated local blob in the runtime path.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from twitter_clone.domain.enums import (
    CallKind,
    CallState,
    LiveStreamState,
    MessageStatus,
)

# Type aliases for clarity. Identifiers and timestamps are backend-defined.
Id = str
#: Milliseconds since the Unix epoch. Comparable, so it can be used for ordering.
Timestamp = int
Url = str


@dataclass(frozen=True)
class Cursor:
    """An opaque, backend-defined pagination token.

    The client treats the ``token`` as an opaque string and never inspects or
    synthesizes it. Only the Backend Integration Layer constructs a ``Cursor``
    from a backend payload (and a ``null`` next-cursor is represented as
    ``None`` rather than a ``Cursor`` instance).
    """

    token: str


@dataclass(frozen=True)
class MediaRef:
    """A backend- or CDN-resolved media handle.

    Never a client-fabricated local blob in the runtime path (Requirement 3.2).
    """

    url: Url
    mime_type: str
    width: int | None = None
    height: int | None = None


@dataclass(frozen=True)
class User:
    """A platform user / author."""

    id: Id
    handle: str  # "@name"
    display_name: str
    avatar_ref: MediaRef | None = None
    bio: str | None = None
    verified: bool = False


@dataclass(frozen=True)
class PostMetrics:
    """Engagement counters attached to a post."""

    replies: int = 0
    reposts: int = 0
    likes: int = 0


@dataclass
class Post:
    """A timeline item authored by a user.

    Validation (see :func:`twitter_clone.domain.validation.validate_post`) is
    enforced at construction against the default domain configuration:
    ``text`` must be within the configured limit, and the post must have
    non-empty ``text`` OR at least one ``media`` item.
    """

    id: Id
    author: User
    text: str = ""
    media: list[MediaRef] = field(default_factory=list)
    created_at: Timestamp = 0
    reply_to_id: Id | None = None
    metrics: PostMetrics = field(default_factory=PostMetrics)

    def __post_init__(self) -> None:
        # Imported lazily to avoid a circular import at module load time.
        from twitter_clone.domain.validation import validate_post

        validate_post(self)


@dataclass(frozen=True)
class FeedPage:
    """A page of feed items plus the next cursor (``None`` => end of feed)."""

    items: list[Post]
    next_cursor: Cursor | None = None


@dataclass(frozen=True)
class ReelMetrics:
    """Engagement counters attached to a reel."""

    views: int = 0
    likes: int = 0


@dataclass(frozen=True)
class Reel:
    """A short-form vertical video item."""

    id: Id
    author: User
    video_ref: MediaRef
    duration_ms: int
    caption: str | None = None
    metrics: ReelMetrics = field(default_factory=ReelMetrics)


@dataclass
class Message:
    """A direct-message item.

    ``local_id`` is the client-generated identifier used for optimistic send;
    ``id`` is the server identifier, populated once the backend acknowledges
    the message (``None`` until then).
    """

    local_id: Id
    conversation_id: Id
    sender_id: Id
    status: MessageStatus = MessageStatus.PENDING
    id: Id | None = None  # server id once acked
    text: str | None = None
    media: list[MediaRef] = field(default_factory=list)
    created_at: Timestamp = 0


@dataclass
class Conversation:
    """A direct-message thread between participants."""

    id: Id
    participants: list[User] = field(default_factory=list)
    last_message: Message | None = None
    unread_count: int = 0


@dataclass
class LiveStream:
    """A live broadcast with a host, title, lifecycle state, and viewer count."""

    id: Id
    host: User
    title: str
    state: LiveStreamState = LiveStreamState.SCHEDULED
    playback_ref: MediaRef | None = None
    viewer_count: int = 0


@dataclass
class Call:
    """A one-to-one voice or video session."""

    id: Id
    peer: User
    kind: CallKind
    state: CallState = CallState.IDLE
    muted: bool = False
    camera_on: bool = True
