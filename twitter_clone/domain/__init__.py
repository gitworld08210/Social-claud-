"""Core domain models, enums, and validation rules.

This package is pure data + rules. It has no knowledge of transports, the
backend, or the UI. Controllers and the Backend Integration Layer depend on
these models; the models depend on nothing outside the standard library.
"""

from __future__ import annotations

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
from twitter_clone.domain.validation import (
    DomainValidationError,
    MessageStatusTransitionError,
    PostValidationError,
    can_advance_status,
    next_message_status,
    validate_message_transition,
    validate_post,
)

__all__ = [
    # enums
    "CallKind",
    "CallState",
    "LiveStreamState",
    "MessageStatus",
    # models
    "Call",
    "Conversation",
    "Cursor",
    "FeedPage",
    "LiveStream",
    "MediaRef",
    "Message",
    "Post",
    "PostMetrics",
    "Reel",
    "ReelMetrics",
    "User",
    # validation
    "DomainValidationError",
    "MessageStatusTransitionError",
    "PostValidationError",
    "can_advance_status",
    "next_message_status",
    "validate_message_transition",
    "validate_post",
]
