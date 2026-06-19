"""Domain validation rules.

Two rules from the design's *Validation Rules* are encoded here:

1. **Post validity** (:func:`validate_post`): ``text`` must be within the
   configured limit, AND the post must have non-empty ``text`` OR at least one
   ``media`` item.

2. **Message status advancement** (:func:`can_advance_status`,
   :func:`validate_message_transition`): status advances only along
   ``PENDING -> SENT -> DELIVERED -> READ`` (monotonic, never regressing),
   with ``FAILED`` reachable only from ``PENDING``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from twitter_clone.config import DEFAULT_CONFIG, DomainConfig
from twitter_clone.domain.enums import MessageStatus

if TYPE_CHECKING:
    from twitter_clone.domain.models import Post


class DomainValidationError(ValueError):
    """Base class for all domain validation failures."""


class PostValidationError(DomainValidationError):
    """Raised when a ``Post`` violates its content rules."""


class MessageStatusTransitionError(DomainValidationError):
    """Raised when an illegal ``Message`` status advancement is attempted."""


# The strict linear progression. Index position defines ordering for the
# "never regresses" rule. ``FAILED`` is intentionally excluded -- it is a
# terminal branch reachable only from ``PENDING``.
_LINEAR_ORDER: tuple[MessageStatus, ...] = (
    MessageStatus.PENDING,
    MessageStatus.SENT,
    MessageStatus.DELIVERED,
    MessageStatus.READ,
)


def validate_post(post: Post, config: DomainConfig = DEFAULT_CONFIG) -> None:
    """Validate a post against the content rules.

    Args:
        post: The post to validate.
        config: Domain configuration supplying the text limit.

    Raises:
        PostValidationError: If the text exceeds the configured limit, or if
            the post has neither non-empty text nor any media.
    """
    text = post.text or ""
    if len(text) > config.post_text_limit:
        raise PostValidationError(
            f"Post text length {len(text)} exceeds limit {config.post_text_limit}"
        )

    has_text = len(text.strip()) > 0
    has_media = len(post.media) > 0
    if not (has_text or has_media):
        raise PostValidationError("Post must have non-empty text or at least one media item")


def can_advance_status(current: MessageStatus, target: MessageStatus) -> bool:
    """Return whether advancing from ``current`` to ``target`` is permitted.

    Permitted advancements:

    * Forward along ``PENDING -> SENT -> DELIVERED -> READ`` (strictly later in
      the linear order; equal or earlier is rejected, so status never
      regresses).
    * ``PENDING -> FAILED`` (``FAILED`` is reachable only from ``PENDING``).

    Everything else (including any transition out of ``FAILED`` or ``READ``,
    and any non-progressing transition) is rejected.
    """
    if current == target:
        return False

    # Failed is a terminal branch reachable only from Pending.
    if target == MessageStatus.FAILED:
        return current == MessageStatus.PENDING
    if current == MessageStatus.FAILED:
        return False

    # Both states lie on the linear order: only strictly-forward moves allowed.
    return _LINEAR_ORDER.index(target) > _LINEAR_ORDER.index(current)


def validate_message_transition(current: MessageStatus, target: MessageStatus) -> None:
    """Raise if advancing from ``current`` to ``target`` is not permitted.

    Raises:
        MessageStatusTransitionError: If the transition is illegal.
    """
    if not can_advance_status(current, target):
        raise MessageStatusTransitionError(
            f"Illegal message status transition: {current.name} -> {target.name}"
        )


def next_message_status(current: MessageStatus) -> MessageStatus | None:
    """Return the next status in the linear progression, or ``None`` if terminal.

    ``FAILED`` and ``READ`` are terminal and return ``None``.
    """
    if current in (MessageStatus.FAILED, MessageStatus.READ):
        return None
    idx = _LINEAR_ORDER.index(current)
    return _LINEAR_ORDER[idx + 1]
