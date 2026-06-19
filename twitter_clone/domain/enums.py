"""Domain enumerations.

These mirror the ``enum`` members in the design's Data Models section:

* ``MessageStatus``  -> ``Message_Status`` in the requirements glossary.
* ``CallState``      -> ``Call_State`` in the requirements glossary.
* ``CallKind``       -> ``Call.kind`` (Voice/Video).
* ``LiveStreamState``-> ``LiveStream.state`` (Scheduled/Live/Ended).
"""

from __future__ import annotations

from enum import Enum, unique


@unique
class MessageStatus(Enum):
    """Lifecycle of a direct message.

    Advancement is constrained by :mod:`twitter_clone.domain.validation`:
    ``PENDING -> SENT -> DELIVERED -> READ`` (monotonic, never regressing),
    with ``FAILED`` reachable only from ``PENDING``.
    """

    PENDING = "pending"
    SENT = "sent"
    DELIVERED = "delivered"
    READ = "read"
    FAILED = "failed"


@unique
class CallState(Enum):
    """State of a one-to-one call (see the Call state machine in the design)."""

    IDLE = "idle"
    RINGING = "ringing"
    CONNECTING = "connecting"
    ACTIVE = "active"
    ENDED = "ended"
    FAILED = "failed"


@unique
class CallKind(Enum):
    """Kind of a one-to-one call."""

    VOICE = "voice"
    VIDEO = "video"


@unique
class LiveStreamState(Enum):
    """Lifecycle state of a live broadcast."""

    SCHEDULED = "scheduled"
    LIVE = "live"
    ENDED = "ended"
