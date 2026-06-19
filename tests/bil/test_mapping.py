"""Property + unit tests for BIL wire <-> domain payload mapping.

Feature: twitter-clone-social-platform, Property 13: BIL payload round-trip

The central property exercised here is **round-trip equivalence**: for any
valid domain model ``x`` of a wire-crossing type, decoding the encoding of
``x`` reproduces an equivalent model::

    decode_T(encode_T(x)) == x

Every encoder/decoder pair in :mod:`twitter_clone.bil.mapping` is covered:
``User``, ``MediaRef``, ``Post`` (+ ``PostMetrics``), ``FeedPage``, ``Reel``
(+ ``ReelMetrics``), ``Conversation``, ``Message``, ``MessagePage``,
``LiveStream``, ``Call``, ``Cursor``, ``PostDraft``, ``ReelPage``,
``OutboundEvent``, ``InboundEvent``, ``Ack``, ``SDP``, ``IceCandidate``, and
``SignalEvent``.

A small set of negative unit tests additionally pins the BIL boundary contract
that malformed/untrusted wire input is rejected with a normalized
:class:`~twitter_clone.bil.mapping.MappingError` (missing key / wrong type).

Validates: Requirements 2.3
"""

from __future__ import annotations

import pytest
from hypothesis import given

from tests import strategies as ds
from twitter_clone.bil.mapping import (
    MappingError,
    decode_ack,
    decode_call,
    decode_conversation,
    decode_cursor,
    decode_feed_page,
    decode_ice_candidate,
    decode_inbound_event,
    decode_live_stream,
    decode_media_ref,
    decode_message,
    decode_message_page,
    decode_outbound_event,
    decode_post,
    decode_post_draft,
    decode_post_metrics,
    decode_reel,
    decode_reel_metrics,
    decode_reel_page,
    decode_sdp,
    decode_signal_event,
    decode_user,
    encode_ack,
    encode_call,
    encode_conversation,
    encode_cursor,
    encode_feed_page,
    encode_ice_candidate,
    encode_inbound_event,
    encode_live_stream,
    encode_media_ref,
    encode_message,
    encode_message_page,
    encode_outbound_event,
    encode_post,
    encode_post_draft,
    encode_post_metrics,
    encode_reel,
    encode_reel_metrics,
    encode_reel_page,
    encode_sdp,
    encode_signal_event,
    encode_user,
)

# ---------------------------------------------------------------------------
# Property 13: BIL payload round-trip
#
# Each test below asserts ``decode_T(encode_T(x)) == x`` over a smart generator
# for the corresponding wire-crossing type.
# ---------------------------------------------------------------------------


class TestPayloadRoundTrip:
    """Feature: twitter-clone-social-platform, Property 13: BIL payload round-trip.

    Validates: Requirements 2.3
    """

    @given(value=ds.cursors())
    def test_cursor_round_trip(self, value: object) -> None:
        assert decode_cursor(encode_cursor(value)) == value

    @given(value=ds.media_refs())
    def test_media_ref_round_trip(self, value: object) -> None:
        assert decode_media_ref(encode_media_ref(value)) == value

    @given(value=ds.users())
    def test_user_round_trip(self, value: object) -> None:
        assert decode_user(encode_user(value)) == value

    @given(value=ds.post_metrics())
    def test_post_metrics_round_trip(self, value: object) -> None:
        assert decode_post_metrics(encode_post_metrics(value)) == value

    @given(value=ds.posts())
    def test_post_round_trip(self, value: object) -> None:
        assert decode_post(encode_post(value)) == value

    @given(value=ds.feed_pages())
    def test_feed_page_round_trip(self, value: object) -> None:
        assert decode_feed_page(encode_feed_page(value)) == value

    @given(value=ds.reel_metrics())
    def test_reel_metrics_round_trip(self, value: object) -> None:
        assert decode_reel_metrics(encode_reel_metrics(value)) == value

    @given(value=ds.reels())
    def test_reel_round_trip(self, value: object) -> None:
        assert decode_reel(encode_reel(value)) == value

    @given(value=ds.reel_pages())
    def test_reel_page_round_trip(self, value: object) -> None:
        assert decode_reel_page(encode_reel_page(value)) == value

    @given(value=ds.messages())
    def test_message_round_trip(self, value: object) -> None:
        assert decode_message(encode_message(value)) == value

    @given(value=ds.message_pages())
    def test_message_page_round_trip(self, value: object) -> None:
        assert decode_message_page(encode_message_page(value)) == value

    @given(value=ds.conversations())
    def test_conversation_round_trip(self, value: object) -> None:
        assert decode_conversation(encode_conversation(value)) == value

    @given(value=ds.live_streams())
    def test_live_stream_round_trip(self, value: object) -> None:
        assert decode_live_stream(encode_live_stream(value)) == value

    @given(value=ds.calls())
    def test_call_round_trip(self, value: object) -> None:
        assert decode_call(encode_call(value)) == value

    @given(value=ds.post_drafts())
    def test_post_draft_round_trip(self, value: object) -> None:
        assert decode_post_draft(encode_post_draft(value)) == value

    @given(value=ds.outbound_events())
    def test_outbound_event_round_trip(self, value: object) -> None:
        assert decode_outbound_event(encode_outbound_event(value)) == value

    @given(value=ds.inbound_events())
    def test_inbound_event_round_trip(self, value: object) -> None:
        assert decode_inbound_event(encode_inbound_event(value)) == value

    @given(value=ds.acks())
    def test_ack_round_trip(self, value: object) -> None:
        assert decode_ack(encode_ack(value)) == value

    @given(value=ds.sdps())
    def test_sdp_round_trip(self, value: object) -> None:
        assert decode_sdp(encode_sdp(value)) == value

    @given(value=ds.ice_candidates())
    def test_ice_candidate_round_trip(self, value: object) -> None:
        assert decode_ice_candidate(encode_ice_candidate(value)) == value

    @given(value=ds.signal_events())
    def test_signal_event_round_trip(self, value: object) -> None:
        assert decode_signal_event(encode_signal_event(value)) == value


# ---------------------------------------------------------------------------
# Negative path: malformed/untrusted wire input is rejected.
#
# These pin the BIL boundary contract that decoders normalize any malformed
# input (missing required key, wrong type, unknown enum value) into a single
# MappingError type. Validates: Requirements 2.3.
# ---------------------------------------------------------------------------


class TestDecodeRejectsMalformedInput:
    """Decoders reject untrusted/malformed wire payloads. Validates: Requirements 2.3."""

    def test_decode_non_object_is_rejected(self) -> None:
        # A top-level non-object (e.g. a bare list) is not a valid wire payload.
        with pytest.raises(MappingError):
            decode_user(["not", "an", "object"])

    def test_decode_user_missing_required_key_is_rejected(self) -> None:
        # ``handle`` is required; omitting it must raise.
        with pytest.raises(MappingError):
            decode_user(
                {
                    "id": "u1",
                    "display_name": "Alice",
                    "avatar_ref": None,
                    "bio": None,
                    "verified": False,
                }
            )

    def test_decode_user_wrong_type_is_rejected(self) -> None:
        # ``verified`` must be a boolean, not a string.
        with pytest.raises(MappingError):
            decode_user(
                {
                    "id": "u1",
                    "handle": "@alice",
                    "display_name": "Alice",
                    "avatar_ref": None,
                    "bio": None,
                    "verified": "yes",
                }
            )

    def test_decode_media_ref_wrong_type_for_int_field_is_rejected(self) -> None:
        # ``width`` must be an integer or null, not a string.
        with pytest.raises(MappingError):
            decode_media_ref(
                {
                    "url": "https://cdn.example.com/a/b",
                    "mime_type": "image/png",
                    "width": "wide",
                    "height": None,
                }
            )

    def test_decode_cursor_missing_token_is_rejected(self) -> None:
        with pytest.raises(MappingError):
            decode_cursor({})

    def test_decode_call_unknown_enum_value_is_rejected(self) -> None:
        # ``kind`` carries an unknown enum value -> MappingError.
        with pytest.raises(MappingError):
            decode_call(
                {
                    "id": "c1",
                    "peer": {
                        "id": "u1",
                        "handle": "@bob",
                        "display_name": "Bob",
                        "avatar_ref": None,
                        "bio": None,
                        "verified": False,
                    },
                    "kind": "telepathy",
                    "state": "idle",
                    "muted": False,
                    "camera_on": True,
                }
            )

    def test_decode_post_invalid_content_is_rejected(self) -> None:
        # Empty text AND no media violates the Post content rule; the decoder
        # surfaces the domain validation failure as a MappingError.
        author = {
            "id": "u1",
            "handle": "@alice",
            "display_name": "Alice",
            "avatar_ref": None,
            "bio": None,
            "verified": False,
        }
        with pytest.raises(MappingError):
            decode_post(
                {
                    "id": "p1",
                    "author": author,
                    "text": "",
                    "media": [],
                    "created_at": 0,
                    "reply_to_id": None,
                    "metrics": {"replies": 0, "reposts": 0, "likes": 0},
                }
            )

    def test_decode_feed_page_items_wrong_type_is_rejected(self) -> None:
        with pytest.raises(MappingError):
            decode_feed_page({"items": "not-a-list", "next_cursor": None})
