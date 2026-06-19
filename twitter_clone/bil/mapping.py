"""Wire <-> domain payload encode/decode for the Backend Integration Layer.

This module is the single place where *wire payloads* (untrusted, JSON-style
``dict[str, Any]`` bodies received from the backend) are converted into
validated **domain models**, and where domain models are converted back into
JSON-compatible wire dicts for outbound requests.

Design intent (Requirement 2.3):

* ``decode_*`` functions take an **untrusted** wire value (anything the backend
  might send) and return a validated domain model, raising a normalized
  :class:`MappingError` on any malformed input. Backend responses are treated
  as untrusted at the BIL boundary.
* ``encode_*`` functions take a domain model and produce a JSON-compatible wire
  dict (only ``str``/``int``/``float``/``bool``/``None``/``list``/``dict``
  values).
* For every valid domain model ``x`` of a wire-crossing type,
  ``decode_T(encode_T(x)) == x`` (round-trip equivalence). This is the property
  that the optional Property 13 / subtask 2.3 test will later assert.

The concrete backend API spec has **not** been provided yet, so the wire shapes
defined here are *placeholders*. They are intentionally a direct, field-named
projection of the domain models. When the real spec arrives, **only this
module** should need to change: every encoder/decoder is local to this file,
and controllers/state continue to operate purely on domain models.

Pure standard library only (``json``-compatible dicts; no third-party deps).
"""

from __future__ import annotations

from enum import Enum
from typing import Any, TypeVar

from twitter_clone.bil.types import (
    SDP,
    Ack,
    IceCandidate,
    InboundEvent,
    MessagePage,
    OutboundEvent,
    PostDraft,
    ReelPage,
    SdpKind,
    SignalEvent,
    SignalKind,
)
from twitter_clone.domain.enums import (
    CallKind,
    CallState,
    LiveStreamState,
    MessageStatus,
)
from twitter_clone.domain.models import (
    Call,
    Conversation,
    Cursor,
    FeedPage,
    LiveStream,
    MediaRef,
    Message,
    Post,
    PostMetrics,
    Reel,
    ReelMetrics,
    User,
)

#: A JSON-style wire payload: keys are strings, values are JSON-compatible.
WireDict = dict[str, Any]


class MappingError(ValueError):
    """Normalized error raised when a wire payload cannot be decoded.

    Every malformed-input failure in this module (missing key, wrong type,
    unknown enum value, malformed nested object) is surfaced as a
    ``MappingError`` so callers at the BIL boundary have a single, uniform
    failure type to normalize into an error result.
    """


# ---------------------------------------------------------------------------
# Low-level untrusted-input helpers
# ---------------------------------------------------------------------------

_EnumT = TypeVar("_EnumT", bound=Enum)


def _ensure_dict(value: Any, what: str) -> WireDict:
    """Return ``value`` as a wire dict or raise if it is not a JSON object."""
    if not isinstance(value, dict):
        raise MappingError(f"{what}: expected a JSON object, got {type(value).__name__}")
    # Keys arriving from JSON are always strings; guard defensively anyway.
    for key in value:
        if not isinstance(key, str):
            raise MappingError(f"{what}: non-string key {key!r}")
    return value


def _require(wire: WireDict, key: str, what: str) -> Any:
    """Return ``wire[key]`` or raise a ``MappingError`` if it is absent."""
    if key not in wire:
        raise MappingError(f"{what}: missing required field {key!r}")
    return wire[key]


def _get_str(wire: WireDict, key: str, what: str) -> str:
    value = _require(wire, key, what)
    if not isinstance(value, str):
        raise MappingError(f"{what}.{key}: expected string, got {type(value).__name__}")
    return value


def _get_opt_str(wire: WireDict, key: str, what: str) -> str | None:
    value = wire.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise MappingError(f"{what}.{key}: expected string or null, got {type(value).__name__}")
    return value


def _get_int(wire: WireDict, key: str, what: str) -> int:
    value = _require(wire, key, what)
    # ``bool`` is a subclass of ``int`` but is never a valid integer field here.
    if isinstance(value, bool) or not isinstance(value, int):
        raise MappingError(f"{what}.{key}: expected integer, got {type(value).__name__}")
    return value


def _get_opt_int(wire: WireDict, key: str, what: str) -> int | None:
    value = wire.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise MappingError(
            f"{what}.{key}: expected integer or null, got {type(value).__name__}"
        )
    return value


def _get_bool(wire: WireDict, key: str, what: str) -> bool:
    value = _require(wire, key, what)
    if not isinstance(value, bool):
        raise MappingError(f"{what}.{key}: expected boolean, got {type(value).__name__}")
    return value


def _get_list(wire: WireDict, key: str, what: str) -> list[Any]:
    value = _require(wire, key, what)
    if not isinstance(value, list):
        raise MappingError(f"{what}.{key}: expected array, got {type(value).__name__}")
    return value


def _decode_enum(enum_cls: type[_EnumT], value: Any, what: str) -> _EnumT:
    """Decode a string wire value into a member of ``enum_cls`` by its value."""
    if not isinstance(value, str):
        raise MappingError(f"{what}: expected string enum value, got {type(value).__name__}")
    try:
        return enum_cls(value)
    except ValueError:
        raise MappingError(f"{what}: {value!r} is not a valid {enum_cls.__name__}") from None


# ---------------------------------------------------------------------------
# Cursor
# ---------------------------------------------------------------------------


def encode_cursor(cursor: Cursor) -> WireDict:
    """Encode an opaque pagination cursor."""
    return {"token": cursor.token}


def decode_cursor(wire: Any) -> Cursor:
    """Decode an opaque pagination cursor from a wire object."""
    obj = _ensure_dict(wire, "Cursor")
    return Cursor(token=_get_str(obj, "token", "Cursor"))


def _encode_opt_cursor(cursor: Cursor | None) -> WireDict | None:
    return None if cursor is None else encode_cursor(cursor)


def _decode_opt_cursor(value: Any, what: str) -> Cursor | None:
    if value is None:
        return None
    return decode_cursor(value)


# ---------------------------------------------------------------------------
# MediaRef
# ---------------------------------------------------------------------------


def encode_media_ref(media: MediaRef) -> WireDict:
    """Encode a backend/CDN-resolved media handle."""
    return {
        "url": media.url,
        "mime_type": media.mime_type,
        "width": media.width,
        "height": media.height,
    }


def decode_media_ref(wire: Any) -> MediaRef:
    """Decode a media handle from an (untrusted) wire object."""
    obj = _ensure_dict(wire, "MediaRef")
    return MediaRef(
        url=_get_str(obj, "url", "MediaRef"),
        mime_type=_get_str(obj, "mime_type", "MediaRef"),
        width=_get_opt_int(obj, "width", "MediaRef"),
        height=_get_opt_int(obj, "height", "MediaRef"),
    )


def _encode_opt_media_ref(media: MediaRef | None) -> WireDict | None:
    return None if media is None else encode_media_ref(media)


def _decode_opt_media_ref(value: Any, what: str) -> MediaRef | None:
    if value is None:
        return None
    return decode_media_ref(value)


def _encode_media_list(media: list[MediaRef]) -> list[WireDict]:
    return [encode_media_ref(m) for m in media]


def _decode_media_list(wire: WireDict, key: str, what: str) -> list[MediaRef]:
    return [decode_media_ref(item) for item in _get_list(wire, key, what)]


# ---------------------------------------------------------------------------
# User
# ---------------------------------------------------------------------------


def encode_user(user: User) -> WireDict:
    """Encode a platform user."""
    return {
        "id": user.id,
        "handle": user.handle,
        "display_name": user.display_name,
        "avatar_ref": _encode_opt_media_ref(user.avatar_ref),
        "bio": user.bio,
        "verified": user.verified,
    }


def decode_user(wire: Any) -> User:
    """Decode a user from an (untrusted) wire object."""
    obj = _ensure_dict(wire, "User")
    return User(
        id=_get_str(obj, "id", "User"),
        handle=_get_str(obj, "handle", "User"),
        display_name=_get_str(obj, "display_name", "User"),
        avatar_ref=_decode_opt_media_ref(obj.get("avatar_ref"), "User.avatar_ref"),
        bio=_get_opt_str(obj, "bio", "User"),
        verified=_get_bool(obj, "verified", "User"),
    )


# ---------------------------------------------------------------------------
# Post (+ PostMetrics)
# ---------------------------------------------------------------------------


def encode_post_metrics(metrics: PostMetrics) -> WireDict:
    """Encode post engagement counters."""
    return {
        "replies": metrics.replies,
        "reposts": metrics.reposts,
        "likes": metrics.likes,
    }


def decode_post_metrics(wire: Any) -> PostMetrics:
    """Decode post engagement counters from a wire object."""
    obj = _ensure_dict(wire, "PostMetrics")
    return PostMetrics(
        replies=_get_int(obj, "replies", "PostMetrics"),
        reposts=_get_int(obj, "reposts", "PostMetrics"),
        likes=_get_int(obj, "likes", "PostMetrics"),
    )


def encode_post(post: Post) -> WireDict:
    """Encode a timeline post."""
    return {
        "id": post.id,
        "author": encode_user(post.author),
        "text": post.text,
        "media": _encode_media_list(post.media),
        "created_at": post.created_at,
        "reply_to_id": post.reply_to_id,
        "metrics": encode_post_metrics(post.metrics),
    }


def decode_post(wire: Any) -> Post:
    """Decode a post from an (untrusted) wire object.

    Domain validation (text limit, text-or-media rule) runs in ``Post``'s
    constructor and is re-raised here as a :class:`MappingError`.
    """
    obj = _ensure_dict(wire, "Post")
    try:
        return Post(
            id=_get_str(obj, "id", "Post"),
            author=decode_user(_require(obj, "author", "Post")),
            text=_get_str(obj, "text", "Post"),
            media=_decode_media_list(obj, "media", "Post"),
            created_at=_get_int(obj, "created_at", "Post"),
            reply_to_id=_get_opt_str(obj, "reply_to_id", "Post"),
            metrics=decode_post_metrics(_require(obj, "metrics", "Post")),
        )
    except ValueError as exc:
        # ``MappingError`` is itself a ``ValueError``; re-raise it unchanged so
        # field-level diagnostics are preserved.
        if isinstance(exc, MappingError):
            raise
        raise MappingError(f"Post: invalid content: {exc}") from exc


def _decode_post_list(value: Any, what: str) -> list[Post]:
    if not isinstance(value, list):
        raise MappingError(f"{what}: expected array, got {type(value).__name__}")
    return [decode_post(item) for item in value]


# ---------------------------------------------------------------------------
# FeedPage
# ---------------------------------------------------------------------------


def encode_feed_page(page: FeedPage) -> WireDict:
    """Encode a page of feed items plus the next cursor."""
    return {
        "items": [encode_post(p) for p in page.items],
        "next_cursor": _encode_opt_cursor(page.next_cursor),
    }


def decode_feed_page(wire: Any) -> FeedPage:
    """Decode a feed page from an (untrusted) wire object."""
    obj = _ensure_dict(wire, "FeedPage")
    return FeedPage(
        items=_decode_post_list(_require(obj, "items", "FeedPage"), "FeedPage.items"),
        next_cursor=_decode_opt_cursor(obj.get("next_cursor"), "FeedPage.next_cursor"),
    )


# ---------------------------------------------------------------------------
# Reel (+ ReelMetrics)
# ---------------------------------------------------------------------------


def encode_reel_metrics(metrics: ReelMetrics) -> WireDict:
    """Encode reel engagement counters."""
    return {"views": metrics.views, "likes": metrics.likes}


def decode_reel_metrics(wire: Any) -> ReelMetrics:
    """Decode reel engagement counters from a wire object."""
    obj = _ensure_dict(wire, "ReelMetrics")
    return ReelMetrics(
        views=_get_int(obj, "views", "ReelMetrics"),
        likes=_get_int(obj, "likes", "ReelMetrics"),
    )


def encode_reel(reel: Reel) -> WireDict:
    """Encode a short-form vertical video item."""
    return {
        "id": reel.id,
        "author": encode_user(reel.author),
        "video_ref": encode_media_ref(reel.video_ref),
        "duration_ms": reel.duration_ms,
        "caption": reel.caption,
        "metrics": encode_reel_metrics(reel.metrics),
    }


def decode_reel(wire: Any) -> Reel:
    """Decode a reel from an (untrusted) wire object."""
    obj = _ensure_dict(wire, "Reel")
    return Reel(
        id=_get_str(obj, "id", "Reel"),
        author=decode_user(_require(obj, "author", "Reel")),
        video_ref=decode_media_ref(_require(obj, "video_ref", "Reel")),
        duration_ms=_get_int(obj, "duration_ms", "Reel"),
        caption=_get_opt_str(obj, "caption", "Reel"),
        metrics=decode_reel_metrics(_require(obj, "metrics", "Reel")),
    )


def encode_reel_page(page: ReelPage) -> WireDict:
    """Encode a page of reels plus the next cursor."""
    return {
        "items": [encode_reel(r) for r in page.items],
        "next_cursor": _encode_opt_cursor(page.next_cursor),
    }


def decode_reel_page(wire: Any) -> ReelPage:
    """Decode a reel page from an (untrusted) wire object."""
    obj = _ensure_dict(wire, "ReelPage")
    items = _require(obj, "items", "ReelPage")
    if not isinstance(items, list):
        raise MappingError(f"ReelPage.items: expected array, got {type(items).__name__}")
    return ReelPage(
        items=[decode_reel(item) for item in items],
        next_cursor=_decode_opt_cursor(obj.get("next_cursor"), "ReelPage.next_cursor"),
    )


# ---------------------------------------------------------------------------
# Message (+ MessagePage)
# ---------------------------------------------------------------------------


def encode_message(message: Message) -> WireDict:
    """Encode a direct-message item."""
    return {
        "local_id": message.local_id,
        "conversation_id": message.conversation_id,
        "sender_id": message.sender_id,
        "status": message.status.value,
        "id": message.id,
        "text": message.text,
        "media": _encode_media_list(message.media),
        "created_at": message.created_at,
    }


def decode_message(wire: Any) -> Message:
    """Decode a direct-message item from an (untrusted) wire object."""
    obj = _ensure_dict(wire, "Message")
    return Message(
        local_id=_get_str(obj, "local_id", "Message"),
        conversation_id=_get_str(obj, "conversation_id", "Message"),
        sender_id=_get_str(obj, "sender_id", "Message"),
        status=_decode_enum(MessageStatus, _require(obj, "status", "Message"), "Message.status"),
        id=_get_opt_str(obj, "id", "Message"),
        text=_get_opt_str(obj, "text", "Message"),
        media=_decode_media_list(obj, "media", "Message"),
        created_at=_get_int(obj, "created_at", "Message"),
    )


def encode_message_page(page: MessagePage) -> WireDict:
    """Encode a page of conversation messages plus the next cursor."""
    return {
        "items": [encode_message(m) for m in page.items],
        "next_cursor": _encode_opt_cursor(page.next_cursor),
    }


def decode_message_page(wire: Any) -> MessagePage:
    """Decode a message page from an (untrusted) wire object."""
    obj = _ensure_dict(wire, "MessagePage")
    items = _require(obj, "items", "MessagePage")
    if not isinstance(items, list):
        raise MappingError(f"MessagePage.items: expected array, got {type(items).__name__}")
    return MessagePage(
        items=[decode_message(item) for item in items],
        next_cursor=_decode_opt_cursor(obj.get("next_cursor"), "MessagePage.next_cursor"),
    )


# ---------------------------------------------------------------------------
# Conversation
# ---------------------------------------------------------------------------


def encode_conversation(conversation: Conversation) -> WireDict:
    """Encode a direct-message conversation."""
    last = conversation.last_message
    return {
        "id": conversation.id,
        "participants": [encode_user(u) for u in conversation.participants],
        "last_message": None if last is None else encode_message(last),
        "unread_count": conversation.unread_count,
    }


def decode_conversation(wire: Any) -> Conversation:
    """Decode a conversation from an (untrusted) wire object."""
    obj = _ensure_dict(wire, "Conversation")
    participants = _require(obj, "participants", "Conversation")
    if not isinstance(participants, list):
        raise MappingError(
            f"Conversation.participants: expected array, got {type(participants).__name__}"
        )
    last = obj.get("last_message")
    return Conversation(
        id=_get_str(obj, "id", "Conversation"),
        participants=[decode_user(item) for item in participants],
        last_message=None if last is None else decode_message(last),
        unread_count=_get_int(obj, "unread_count", "Conversation"),
    )


# ---------------------------------------------------------------------------
# LiveStream
# ---------------------------------------------------------------------------


def encode_live_stream(stream: LiveStream) -> WireDict:
    """Encode a live broadcast."""
    return {
        "id": stream.id,
        "host": encode_user(stream.host),
        "title": stream.title,
        "state": stream.state.value,
        "playback_ref": _encode_opt_media_ref(stream.playback_ref),
        "viewer_count": stream.viewer_count,
    }


def decode_live_stream(wire: Any) -> LiveStream:
    """Decode a live broadcast from an (untrusted) wire object."""
    obj = _ensure_dict(wire, "LiveStream")
    return LiveStream(
        id=_get_str(obj, "id", "LiveStream"),
        host=decode_user(_require(obj, "host", "LiveStream")),
        title=_get_str(obj, "title", "LiveStream"),
        state=_decode_enum(
            LiveStreamState, _require(obj, "state", "LiveStream"), "LiveStream.state"
        ),
        playback_ref=_decode_opt_media_ref(obj.get("playback_ref"), "LiveStream.playback_ref"),
        viewer_count=_get_int(obj, "viewer_count", "LiveStream"),
    )


# ---------------------------------------------------------------------------
# Call
# ---------------------------------------------------------------------------


def encode_call(call: Call) -> WireDict:
    """Encode a one-to-one voice/video session."""
    return {
        "id": call.id,
        "peer": encode_user(call.peer),
        "kind": call.kind.value,
        "state": call.state.value,
        "muted": call.muted,
        "camera_on": call.camera_on,
    }


def decode_call(wire: Any) -> Call:
    """Decode a call from an (untrusted) wire object."""
    obj = _ensure_dict(wire, "Call")
    return Call(
        id=_get_str(obj, "id", "Call"),
        peer=decode_user(_require(obj, "peer", "Call")),
        kind=_decode_enum(CallKind, _require(obj, "kind", "Call"), "Call.kind"),
        state=_decode_enum(CallState, _require(obj, "state", "Call"), "Call.state"),
        muted=_get_bool(obj, "muted", "Call"),
        camera_on=_get_bool(obj, "camera_on", "Call"),
    )


# ---------------------------------------------------------------------------
# PostDraft (outbound request body)
# ---------------------------------------------------------------------------


def encode_post_draft(draft: PostDraft) -> WireDict:
    """Encode a client-composed post draft for an outbound create request."""
    return {
        "text": draft.text,
        "media": _encode_media_list(draft.media),
        "reply_to_id": draft.reply_to_id,
    }


def decode_post_draft(wire: Any) -> PostDraft:
    """Decode a post draft from a wire object (round-trip / echo support)."""
    obj = _ensure_dict(wire, "PostDraft")
    return PostDraft(
        text=_get_str(obj, "text", "PostDraft"),
        media=_decode_media_list(obj, "media", "PostDraft"),
        reply_to_id=_get_opt_str(obj, "reply_to_id", "PostDraft"),
    )


# ---------------------------------------------------------------------------
# Realtime events
# ---------------------------------------------------------------------------


def encode_outbound_event(event: OutboundEvent) -> WireDict:
    """Encode a client-originated realtime event.

    The ``payload`` is assumed already JSON-compatible; it is shallow-copied so
    the returned wire dict does not alias the event's payload.
    """
    return {"type": event.type, "payload": dict(event.payload)}


def decode_outbound_event(wire: Any) -> OutboundEvent:
    """Decode a client-originated realtime event from a wire object."""
    obj = _ensure_dict(wire, "OutboundEvent")
    payload = _ensure_dict(_require(obj, "payload", "OutboundEvent"), "OutboundEvent.payload")
    return OutboundEvent(type=_get_str(obj, "type", "OutboundEvent"), payload=dict(payload))


def encode_inbound_event(event: InboundEvent) -> WireDict:
    """Encode a server-pushed realtime event."""
    return {"type": event.type, "payload": dict(event.payload)}


def decode_inbound_event(wire: Any) -> InboundEvent:
    """Decode a server-pushed realtime event from an (untrusted) wire object."""
    obj = _ensure_dict(wire, "InboundEvent")
    payload = _ensure_dict(_require(obj, "payload", "InboundEvent"), "InboundEvent.payload")
    return InboundEvent(type=_get_str(obj, "type", "InboundEvent"), payload=dict(payload))


def encode_ack(ack: Ack) -> WireDict:
    """Encode a server acknowledgement for an outbound event."""
    return {"server_id": ack.server_id, "ts": ack.ts}


def decode_ack(wire: Any) -> Ack:
    """Decode a server acknowledgement from an (untrusted) wire object."""
    obj = _ensure_dict(wire, "Ack")
    return Ack(
        server_id=_get_str(obj, "server_id", "Ack"),
        ts=_get_int(obj, "ts", "Ack"),
    )


# ---------------------------------------------------------------------------
# Signaling (WebRTC) payloads
# ---------------------------------------------------------------------------


def encode_sdp(sdp: SDP) -> WireDict:
    """Encode a WebRTC session description."""
    return {"kind": sdp.kind.value, "sdp": sdp.sdp}


def decode_sdp(wire: Any) -> SDP:
    """Decode a WebRTC session description from an (untrusted) wire object."""
    obj = _ensure_dict(wire, "SDP")
    return SDP(
        kind=_decode_enum(SdpKind, _require(obj, "kind", "SDP"), "SDP.kind"),
        sdp=_get_str(obj, "sdp", "SDP"),
    )


def encode_ice_candidate(candidate: IceCandidate) -> WireDict:
    """Encode a single ICE candidate."""
    return {
        "candidate": candidate.candidate,
        "sdp_mid": candidate.sdp_mid,
        "sdp_m_line_index": candidate.sdp_m_line_index,
    }


def decode_ice_candidate(wire: Any) -> IceCandidate:
    """Decode a single ICE candidate from an (untrusted) wire object."""
    obj = _ensure_dict(wire, "IceCandidate")
    return IceCandidate(
        candidate=_get_str(obj, "candidate", "IceCandidate"),
        sdp_mid=_get_opt_str(obj, "sdp_mid", "IceCandidate"),
        sdp_m_line_index=_get_opt_int(obj, "sdp_m_line_index", "IceCandidate"),
    )


def encode_signal_event(event: SignalEvent) -> WireDict:
    """Encode an inbound signaling event."""
    return {
        "call_id": event.call_id,
        "kind": event.kind.value,
        "sdp": None if event.sdp is None else encode_sdp(event.sdp),
        "candidate": None if event.candidate is None else encode_ice_candidate(event.candidate),
    }


def decode_signal_event(wire: Any) -> SignalEvent:
    """Decode an inbound signaling event from an (untrusted) wire object."""
    obj = _ensure_dict(wire, "SignalEvent")
    sdp_value = obj.get("sdp")
    candidate_value = obj.get("candidate")
    return SignalEvent(
        call_id=_get_str(obj, "call_id", "SignalEvent"),
        kind=_decode_enum(SignalKind, _require(obj, "kind", "SignalEvent"), "SignalEvent.kind"),
        sdp=None if sdp_value is None else decode_sdp(sdp_value),
        candidate=None if candidate_value is None else decode_ice_candidate(candidate_value),
    )
