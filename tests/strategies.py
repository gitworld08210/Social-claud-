"""Shared Hypothesis strategies (generators) for the domain models.

These generators are reused across the property-based test suite. They are
"smart" generators: they constrain to the valid input space so that, for
example, generated ``Post`` instances always satisfy the post content rules
(text within the configured limit, and non-empty text OR at least one media).

Usage::

    from hypothesis import given
    from tests import strategies as ds

    @given(ds.posts())
    def test_something(post):
        ...
"""

from __future__ import annotations

from typing import Any

from hypothesis import strategies as st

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
from twitter_clone.config import DEFAULT_CONFIG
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

# --- Primitives ------------------------------------------------------------

_ID_ALPHABET = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"


def ids() -> st.SearchStrategy[str]:
    """Backend-style opaque identifiers (non-empty, URL-safe-ish)."""
    return st.text(alphabet=_ID_ALPHABET, min_size=1, max_size=24)


def timestamps() -> st.SearchStrategy[int]:
    """Milliseconds since the Unix epoch."""
    return st.integers(min_value=0, max_value=4_102_444_800_000)


def counts() -> st.SearchStrategy[int]:
    """Non-negative engagement counters."""
    return st.integers(min_value=0, max_value=1_000_000)


def cursors() -> st.SearchStrategy[Cursor]:
    """Opaque backend-defined pagination tokens."""
    return st.builds(Cursor, token=st.text(min_size=1, max_size=64))


def urls() -> st.SearchStrategy[str]:
    """CDN-style media URLs."""
    return st.builds(
        lambda host, path: f"https://cdn.example.com/{host}/{path}",
        host=st.text(alphabet=_ID_ALPHABET, min_size=1, max_size=12),
        path=st.text(alphabet=_ID_ALPHABET, min_size=1, max_size=24),
    )


# --- Enums -----------------------------------------------------------------


def message_statuses() -> st.SearchStrategy[MessageStatus]:
    return st.sampled_from(list(MessageStatus))


def call_states() -> st.SearchStrategy[CallState]:
    return st.sampled_from(list(CallState))


def call_kinds() -> st.SearchStrategy[CallKind]:
    return st.sampled_from(list(CallKind))


def live_stream_states() -> st.SearchStrategy[LiveStreamState]:
    return st.sampled_from(list(LiveStreamState))


# --- Models ----------------------------------------------------------------


def media_refs() -> st.SearchStrategy[MediaRef]:
    return st.builds(
        MediaRef,
        url=urls(),
        mime_type=st.sampled_from(["image/jpeg", "image/png", "video/mp4"]),
        width=st.none() | st.integers(min_value=1, max_value=8192),
        height=st.none() | st.integers(min_value=1, max_value=8192),
    )


def users() -> st.SearchStrategy[User]:
    return st.builds(
        User,
        id=ids(),
        handle=st.text(alphabet=_ID_ALPHABET, min_size=1, max_size=15).map(lambda h: f"@{h}"),
        display_name=st.text(min_size=1, max_size=50),
        avatar_ref=st.none() | media_refs(),
        bio=st.none() | st.text(max_size=160),
        verified=st.booleans(),
    )


def post_metrics() -> st.SearchStrategy[PostMetrics]:
    return st.builds(PostMetrics, replies=counts(), reposts=counts(), likes=counts())


def posts(text_limit: int = DEFAULT_CONFIG.post_text_limit) -> st.SearchStrategy[Post]:
    """Generate valid ``Post`` instances.

    Smart generator: every produced post satisfies the content rules -- text is
    within ``text_limit`` and the post has non-empty text OR at least one media.
    """
    bounded_text = st.text(max_size=text_limit)
    media_lists = st.lists(media_refs(), min_size=0, max_size=4)

    def _valid_text_media(
        text: str, media: list[MediaRef]
    ) -> tuple[str, list[MediaRef]]:
        # Ensure at least one of (non-empty text, >=1 media) holds.
        if text.strip() == "" and len(media) == 0:
            return ("hello", media)
        return (text, media)

    text_media = st.tuples(bounded_text, media_lists).map(
        lambda tm: _valid_text_media(tm[0], tm[1])
    )

    return st.builds(
        Post,
        id=ids(),
        author=users(),
        text=text_media.map(lambda tm: tm[0]),
        media=text_media.map(lambda tm: tm[1]),
        created_at=timestamps(),
        reply_to_id=st.none() | ids(),
        metrics=post_metrics(),
    )


def feed_pages() -> st.SearchStrategy[FeedPage]:
    return st.builds(
        FeedPage,
        items=st.lists(posts(), min_size=0, max_size=10),
        next_cursor=st.none() | cursors(),
    )


def reel_metrics() -> st.SearchStrategy[ReelMetrics]:
    return st.builds(ReelMetrics, views=counts(), likes=counts())


def reels() -> st.SearchStrategy[Reel]:
    return st.builds(
        Reel,
        id=ids(),
        author=users(),
        video_ref=media_refs(),
        duration_ms=st.integers(min_value=1, max_value=120_000),
        caption=st.none() | st.text(max_size=200),
        metrics=reel_metrics(),
    )


def messages(status: MessageStatus | None = None) -> st.SearchStrategy[Message]:
    """Generate ``Message`` instances.

    A message always has a ``local_id``; ``id`` (the server id) is present only
    for statuses past ``PENDING``. Pass ``status`` to pin a specific status.
    """
    status_strategy = st.just(status) if status is not None else message_statuses()

    def _build(
        local_id: str,
        conversation_id: str,
        sender_id: str,
        msg_status: MessageStatus,
        server_id: str,
        text: str | None,
        media: list[MediaRef],
        created_at: int,
    ) -> Message:
        # An acknowledged message (anything past Pending, except Failed) carries
        # a server id; Pending/Failed optimistic messages may not.
        has_server_id = msg_status in (
            MessageStatus.SENT,
            MessageStatus.DELIVERED,
            MessageStatus.READ,
        )
        return Message(
            local_id=local_id,
            conversation_id=conversation_id,
            sender_id=sender_id,
            status=msg_status,
            id=server_id if has_server_id else None,
            text=text,
            media=media,
            created_at=created_at,
        )

    return st.builds(
        _build,
        local_id=ids(),
        conversation_id=ids(),
        sender_id=ids(),
        msg_status=status_strategy,
        server_id=ids(),
        text=st.none() | st.text(max_size=2000),
        media=st.lists(media_refs(), min_size=0, max_size=4),
        created_at=timestamps(),
    )


def conversations() -> st.SearchStrategy[Conversation]:
    return st.builds(
        Conversation,
        id=ids(),
        participants=st.lists(users(), min_size=1, max_size=4),
        last_message=st.none() | messages(),
        unread_count=counts(),
    )


def live_streams() -> st.SearchStrategy[LiveStream]:
    return st.builds(
        LiveStream,
        id=ids(),
        host=users(),
        title=st.text(min_size=1, max_size=100),
        state=live_stream_states(),
        playback_ref=st.none() | media_refs(),
        viewer_count=counts(),
    )


def calls() -> st.SearchStrategy[Call]:
    return st.builds(
        Call,
        id=ids(),
        peer=users(),
        kind=call_kinds(),
        state=call_states(),
        muted=st.booleans(),
        camera_on=st.booleans(),
    )



# --- BIL contract / transport types ---------------------------------------
#
# These generators cover the wire-crossing contract types defined in
# ``twitter_clone.bil.types`` that are not core domain models. They are kept
# minimal but "smart": every produced value lies within the valid input space
# so that ``decode_T(encode_T(x)) == x`` holds for the BIL payload mapping
# (design Property 13 / subtask 2.3).


def sdp_kinds() -> st.SearchStrategy[SdpKind]:
    return st.sampled_from(list(SdpKind))


def signal_kinds() -> st.SearchStrategy[SignalKind]:
    return st.sampled_from(list(SignalKind))


def post_drafts() -> st.SearchStrategy[PostDraft]:
    """Client-composed post drafts (outbound create-post request body).

    A ``PostDraft`` carries no construction-time validation, so any ``text`` /
    ``media`` / ``reply_to_id`` combination is a valid value for round-trip.
    """
    return st.builds(
        PostDraft,
        text=st.text(max_size=280),
        media=st.lists(media_refs(), min_size=0, max_size=4),
        reply_to_id=st.none() | ids(),
    )


def message_pages() -> st.SearchStrategy[MessagePage]:
    return st.builds(
        MessagePage,
        items=st.lists(messages(), min_size=0, max_size=10),
        next_cursor=st.none() | cursors(),
    )


def reel_pages() -> st.SearchStrategy[ReelPage]:
    return st.builds(
        ReelPage,
        items=st.lists(reels(), min_size=0, max_size=10),
        next_cursor=st.none() | cursors(),
    )


def acks() -> st.SearchStrategy[Ack]:
    """Server acknowledgements for an outbound event."""
    return st.builds(Ack, server_id=ids(), ts=timestamps())


def _json_scalars() -> st.SearchStrategy[Any]:
    """JSON-compatible scalar values usable inside a realtime event payload."""
    return (
        st.none()
        | st.booleans()
        | st.integers(min_value=-1_000_000, max_value=1_000_000)
        | st.text(max_size=32)
    )


def event_payloads() -> st.SearchStrategy[dict[str, Any]]:
    """Opaque, JSON-compatible realtime event payloads (string-keyed objects)."""
    return st.dictionaries(
        keys=st.text(alphabet=_ID_ALPHABET, min_size=1, max_size=12),
        values=_json_scalars() | st.lists(_json_scalars(), max_size=4),
        max_size=5,
    )


def outbound_events() -> st.SearchStrategy[OutboundEvent]:
    return st.builds(
        OutboundEvent,
        type=st.text(alphabet=_ID_ALPHABET + ".", min_size=1, max_size=24),
        payload=event_payloads(),
    )


def inbound_events() -> st.SearchStrategy[InboundEvent]:
    return st.builds(
        InboundEvent,
        type=st.text(alphabet=_ID_ALPHABET + ".", min_size=1, max_size=24),
        payload=event_payloads(),
    )


def sdps() -> st.SearchStrategy[SDP]:
    return st.builds(SDP, kind=sdp_kinds(), sdp=st.text(min_size=1, max_size=256))


def ice_candidates() -> st.SearchStrategy[IceCandidate]:
    return st.builds(
        IceCandidate,
        candidate=st.text(min_size=1, max_size=256),
        sdp_mid=st.none() | st.text(alphabet=_ID_ALPHABET, min_size=1, max_size=16),
        sdp_m_line_index=st.none() | st.integers(min_value=0, max_value=64),
    )


def signal_events() -> st.SearchStrategy[SignalEvent]:
    """Inbound signaling events.

    Smart generator honoring the documented invariant: ``OFFER`` / ``ANSWER``
    carry an :class:`SDP` (and no candidate); ``ICE_CANDIDATE`` carries an
    :class:`IceCandidate` (and no SDP).
    """

    def _offer_answer(call_id: str, kind: SignalKind, sdp: SDP) -> SignalEvent:
        return SignalEvent(call_id=call_id, kind=kind, sdp=sdp, candidate=None)

    def _ice(call_id: str, candidate: IceCandidate) -> SignalEvent:
        return SignalEvent(
            call_id=call_id,
            kind=SignalKind.ICE_CANDIDATE,
            sdp=None,
            candidate=candidate,
        )

    offer_answer = st.builds(
        _offer_answer,
        call_id=ids(),
        kind=st.sampled_from([SignalKind.OFFER, SignalKind.ANSWER]),
        sdp=sdps(),
    )
    ice = st.builds(_ice, call_id=ids(), candidate=ice_candidates())
    return offer_answer | ice
