"""Supporting contract types referenced by the BIL adapter signatures.

These are the request/response and transport-shape types that are *not*
already core domain models. Domain models (``Post``, ``FeedPage``, ``Reel``,
``Conversation``, ``Message``, ``LiveStream``, ``MediaRef``, ``Cursor``,
``Id``, ``Timestamp``) are reused directly from
:mod:`twitter_clone.domain`.

Everything here is a *contract placeholder*: the concrete wire shapes are bound
to the real, user-provided API spec later (task 2.2). The types are pure
standard library (``dataclasses``, ``enum``, ``typing``) and carry no transport
behavior.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, unique
from typing import Any, Protocol, runtime_checkable

from twitter_clone.domain.models import (
    Cursor,
    Id,
    MediaRef,
    Message,
    Reel,
    Timestamp,
)

# ---------------------------------------------------------------------------
# Subscription handle
# ---------------------------------------------------------------------------


@runtime_checkable
class Subscription(Protocol):
    """Handle returned by event-registration contracts (``on_event``,
    ``on_signal``, ``on_unauthorized``).

    Calling :meth:`unsubscribe` detaches the previously registered handler.
    Implementations must make ``unsubscribe`` idempotent.
    """

    def unsubscribe(self) -> None:
        """Detach the registered handler. Safe to call more than once."""
        ...


# ---------------------------------------------------------------------------
# REST contract types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PostDraft:
    """A client-composed draft passed to ``RestAdapter.create_post``.

    A valid draft has non-empty ``text`` OR at least one ``media`` reference
    (mirrors the ``Post`` content rule); enforcement lives in the controller /
    validation layer, not in this contract type.
    """

    text: str = ""
    media: list[MediaRef] = field(default_factory=list)
    reply_to_id: Id | None = None


@dataclass(frozen=True)
class MessagePage:
    """A page of conversation messages plus the next cursor.

    ``next_cursor`` is ``None`` when the start of history has been reached
    (older messages are paged backwards via an opaque backend cursor).
    """

    items: list[Message]
    next_cursor: Cursor | None = None


@dataclass(frozen=True)
class ReelPage:
    """A page of reels plus the next cursor (``None`` => end of reels)."""

    items: list[Reel]
    next_cursor: Cursor | None = None


# ---------------------------------------------------------------------------
# Realtime (WebSocket) contract types
# ---------------------------------------------------------------------------

#: An opaque realtime channel identifier (e.g. a conversation or stream topic).
ChannelId = str


@unique
class ConnectionState(Enum):
    """Lifecycle state of a realtime connection."""

    CONNECTING = "connecting"
    OPEN = "open"
    CLOSED = "closed"


@dataclass(frozen=True)
class Connection:
    """A handle to an established realtime connection."""

    id: Id
    state: ConnectionState


@dataclass(frozen=True)
class OutboundEvent:
    """A client-originated realtime event (e.g. ``message.send``, ``typing``).

    ``type`` is the event discriminator; ``payload`` is the opaque, to-be-bound
    body whose concrete shape arrives with the real API spec.
    """

    type: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class InboundEvent:
    """A server-pushed realtime event dispatched by the Realtime Event Bus.

    ``type`` selects the domain handler (``message.new``, ``message.receipt``,
    ``presence``, ``typing``, ``stream.event``, ``call.signal``, ...).
    """

    type: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class Ack:
    """Server acknowledgement for an outbound event.

    Used to reconcile an optimistic message: ``server_id`` becomes the
    message's server identifier and ``ts`` becomes its authoritative
    creation timestamp.
    """

    server_id: Id
    ts: Timestamp


# ---------------------------------------------------------------------------
# Signaling (WebRTC) contract types
# ---------------------------------------------------------------------------


@unique
class SdpKind(Enum):
    """The role of a session description."""

    OFFER = "offer"
    ANSWER = "answer"


@dataclass(frozen=True)
class SDP:
    """A WebRTC session description (offer or answer)."""

    kind: SdpKind
    sdp: str


@dataclass(frozen=True)
class IceCandidate:
    """A single ICE candidate exchanged during call negotiation."""

    candidate: str
    sdp_mid: str | None = None
    sdp_m_line_index: int | None = None


@unique
class SignalKind(Enum):
    """The kind of inbound signaling event."""

    OFFER = "offer"
    ANSWER = "answer"
    ICE_CANDIDATE = "ice_candidate"


@dataclass(frozen=True)
class SignalEvent:
    """An inbound signaling event delivered to ``SignalingAdapter.on_signal``.

    Exactly one of ``sdp`` / ``candidate`` is populated according to ``kind``:
    ``OFFER`` / ``ANSWER`` carry an :class:`SDP`; ``ICE_CANDIDATE`` carries an
    :class:`IceCandidate`.
    """

    call_id: Id
    kind: SignalKind
    sdp: SDP | None = None
    candidate: IceCandidate | None = None


# ---------------------------------------------------------------------------
# Media upload contract types
# ---------------------------------------------------------------------------


@unique
class MediaKind(Enum):
    """Allowed media categories for upload."""

    IMAGE = "image"
    VIDEO = "video"
    AUDIO = "audio"


@dataclass(frozen=True)
class MediaBlob:
    """A client-side media payload to be uploaded.

    This is the only place a raw local blob exists; once uploaded it is
    resolved to a backend/CDN-backed :class:`~twitter_clone.domain.models.MediaRef`
    (Requirement 3.2: rendered media is never a client-fabricated blob).
    """

    data: bytes
    mime_type: str
    size: int


# ---------------------------------------------------------------------------
# Auth contract types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AuthToken:
    """A backend-issued credential attached to every outbound request.

    The ``__repr__`` is redacted so the token value cannot leak into logs or
    tracebacks (supports Requirement 11.4: the token is excluded from all
    application logs, including debug level).
    """

    value: str
    expires_at: Timestamp | None = None

    def __repr__(self) -> str:
        return f"AuthToken(value='***', expires_at={self.expires_at!r})"
