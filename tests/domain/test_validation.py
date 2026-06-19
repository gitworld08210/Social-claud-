"""Unit + property tests for domain model validation rules.

Covers two design *Validation Rules*:

* **Post content rule** -- ``text`` within the configured limit AND
  (non-empty ``text`` OR >= 1 ``media``).
* **Message status-advancement guard** -- advance only along
  ``PENDING -> SENT -> DELIVERED -> READ`` (never regressing), with
  ``FAILED`` reachable only from ``PENDING``.

Validates: Requirements 6.6
"""

from __future__ import annotations

import pytest
from hypothesis import given

from tests import strategies as ds
from twitter_clone.config import DEFAULT_CONFIG, DomainConfig
from twitter_clone.domain.enums import MessageStatus
from twitter_clone.domain.models import MediaRef, Post, User
from twitter_clone.domain.validation import (
    MessageStatusTransitionError,
    PostValidationError,
    can_advance_status,
    next_message_status,
    validate_message_transition,
    validate_post,
)

# --- Test fixtures / helpers ----------------------------------------------

_AUTHOR = User(id="u1", handle="@alice", display_name="Alice")
_MEDIA = MediaRef(url="https://cdn.example.com/a/b", mime_type="image/png")

_LIMIT = DEFAULT_CONFIG.post_text_limit  # 280 by default


def _make_post(text: str = "", media: list[MediaRef] | None = None) -> Post:
    """Construct a ``Post`` (runs ``__post_init__`` validation, default config)."""
    return Post(id="p1", author=_AUTHOR, text=text, media=list(media or []))



# --- Post content rule -----------------------------------------------------


class TestPostContentRule:
    """Validates: Requirements 6.6 (Post text-limit + text-or-media rule)."""

    def test_text_only_post_is_valid(self) -> None:
        post = _make_post(text="hello world")
        validate_post(post)  # must not raise

    def test_media_only_post_with_empty_text_is_valid(self) -> None:
        post = _make_post(text="", media=[_MEDIA])
        validate_post(post)  # must not raise

    def test_media_only_post_with_whitespace_text_is_valid(self) -> None:
        post = _make_post(text="   \t\n ", media=[_MEDIA])
        validate_post(post)  # must not raise

    def test_empty_text_and_no_media_is_rejected(self) -> None:
        with pytest.raises(PostValidationError):
            _make_post(text="", media=[])

    def test_whitespace_text_and_no_media_is_rejected(self) -> None:
        with pytest.raises(PostValidationError):
            _make_post(text="   \t  ", media=[])

    def test_text_exceeding_limit_is_rejected(self) -> None:
        with pytest.raises(PostValidationError):
            _make_post(text="x" * (_LIMIT + 1))

    def test_text_at_exact_limit_is_valid(self) -> None:
        post = _make_post(text="x" * _LIMIT)
        validate_post(post)  # must not raise

    def test_text_exceeding_limit_rejected_even_with_media(self) -> None:
        # The length rule applies regardless of media presence.
        with pytest.raises(PostValidationError):
            _make_post(text="x" * (_LIMIT + 1), media=[_MEDIA])



class TestPostLimitConfigurability:
    """The text limit is configurable via DomainConfig. Validates: Requirements 6.6."""

    def test_custom_smaller_limit_at_boundary_is_valid(self) -> None:
        cfg = DomainConfig(post_text_limit=10)
        # Build a post that is valid under the default limit, then validate
        # it against the smaller custom limit.
        post = _make_post(text="x" * 10)
        validate_post(post, cfg)  # must not raise

    def test_custom_smaller_limit_exceeded_is_rejected(self) -> None:
        cfg = DomainConfig(post_text_limit=10)
        post = _make_post(text="x" * 11)
        with pytest.raises(PostValidationError):
            validate_post(post, cfg)

    @given(post=ds.posts())
    def test_generated_posts_always_satisfy_content_rule(self, post: Post) -> None:
        # The shared strategy is a "smart" generator: every produced post must
        # pass validation under the default config.
        validate_post(post)  # must not raise



# --- Message status-advancement guard --------------------------------------

_S = MessageStatus

# Canonical legal advances: the linear progression plus the Pending->Failed branch.
_LEGAL_ADVANCES = [
    (_S.PENDING, _S.SENT),
    (_S.SENT, _S.DELIVERED),
    (_S.DELIVERED, _S.READ),
    (_S.PENDING, _S.FAILED),
]

# Forward skips along the linear order are also permitted (strictly-forward moves).
_LEGAL_FORWARD_SKIPS = [
    (_S.PENDING, _S.DELIVERED),
    (_S.PENDING, _S.READ),
    (_S.SENT, _S.READ),
]

# Regressions, illegal Failed transitions, self-loops, and Sent/Delivered->Failed.
_ILLEGAL_TRANSITIONS = [
    # Regressions along the linear order.
    (_S.SENT, _S.PENDING),
    (_S.DELIVERED, _S.SENT),
    (_S.DELIVERED, _S.PENDING),
    (_S.READ, _S.DELIVERED),
    (_S.READ, _S.SENT),
    (_S.READ, _S.PENDING),
    # READ is terminal.
    (_S.READ, _S.FAILED),
    # FAILED is terminal -- nothing leaves it.
    (_S.FAILED, _S.PENDING),
    (_S.FAILED, _S.SENT),
    (_S.FAILED, _S.DELIVERED),
    (_S.FAILED, _S.READ),
    # FAILED only reachable from PENDING.
    (_S.SENT, _S.FAILED),
    (_S.DELIVERED, _S.FAILED),
]

# Every self-loop is rejected (status must change to advance).
_SELF_LOOPS = [(s, s) for s in MessageStatus]


class TestMessageStatusGuard:
    """Validates: Requirements 6.6 (status advancement guard)."""

    @pytest.mark.parametrize(("current", "target"), _LEGAL_ADVANCES + _LEGAL_FORWARD_SKIPS)
    def test_legal_advances_allowed(self, current: MessageStatus, target: MessageStatus) -> None:
        assert can_advance_status(current, target) is True
        # validate_message_transition must not raise for a legal advance.
        validate_message_transition(current, target)

    @pytest.mark.parametrize(("current", "target"), _ILLEGAL_TRANSITIONS + _SELF_LOOPS)
    def test_illegal_transitions_rejected(
        self, current: MessageStatus, target: MessageStatus
    ) -> None:
        assert can_advance_status(current, target) is False
        with pytest.raises(MessageStatusTransitionError):
            validate_message_transition(current, target)

    def test_next_message_status_follows_linear_order(self) -> None:
        assert next_message_status(_S.PENDING) is _S.SENT
        assert next_message_status(_S.SENT) is _S.DELIVERED
        assert next_message_status(_S.DELIVERED) is _S.READ
        # READ and FAILED are terminal.
        assert next_message_status(_S.READ) is None
        assert next_message_status(_S.FAILED) is None



class TestMessageStatusProperties:
    """Property-based checks of the status guard. Validates: Requirements 6.6."""

    _LINEAR = (_S.PENDING, _S.SENT, _S.DELIVERED, _S.READ)

    @given(current=ds.message_statuses(), target=ds.message_statuses())
    def test_guard_and_validator_agree(
        self, current: MessageStatus, target: MessageStatus
    ) -> None:
        # validate_message_transition raises iff can_advance_status is False.
        if can_advance_status(current, target):
            validate_message_transition(current, target)  # must not raise
        else:
            with pytest.raises(MessageStatusTransitionError):
                validate_message_transition(current, target)

    @given(current=ds.message_statuses(), target=ds.message_statuses())
    def test_advances_are_strictly_monotonic_on_linear_order(
        self, current: MessageStatus, target: MessageStatus
    ) -> None:
        # On the linear order, an allowed advance always moves strictly forward
        # (never regresses and never self-loops).
        if (
            current in self._LINEAR
            and target in self._LINEAR
            and can_advance_status(current, target)
        ):
            assert self._LINEAR.index(target) > self._LINEAR.index(current)

    @given(current=ds.message_statuses(), target=ds.message_statuses())
    def test_no_self_loop_is_ever_allowed(
        self, current: MessageStatus, target: MessageStatus
    ) -> None:
        if current == target:
            assert can_advance_status(current, target) is False

    @given(current=ds.message_statuses())
    def test_failed_reachable_only_from_pending(self, current: MessageStatus) -> None:
        # Transitioning into FAILED is permitted exactly when current is PENDING.
        assert can_advance_status(current, _S.FAILED) is (current == _S.PENDING)
