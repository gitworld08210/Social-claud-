"""Realtime Event Bus.

Normalizes server-pushed events (new messages, receipts, presence, typing,
stream events, call signaling) into typed domain events and dispatches each to
exactly one domain handler. Also owns reconnection with exponential backoff,
re-subscribe, and queued-event flush.

Inbound dispatch is implemented in :mod:`twitter_clone.realtime.event_bus`
(task 9.1); reconnection/backoff with re-subscribe, queue flush, and
disconnected queueing lives in :mod:`twitter_clone.realtime.connection`
(task 10.1).
"""

from twitter_clone.realtime.connection import (
    ConnectionStateSink,
    RealtimeConnectionManager,
    backoff_delay,
)
from twitter_clone.realtime.event_bus import (
    KNOWN_EVENT_TYPES,
    EventBus,
    EventHandler,
    EventType,
)

__all__ = [
    "EventBus",
    "EventHandler",
    "EventType",
    "KNOWN_EVENT_TYPES",
    "RealtimeConnectionManager",
    "ConnectionStateSink",
    "backoff_delay",
]
