"""Property + unit tests for the realtime connection manager (tasks 10.2-10.4).

Covers the three correctness properties grounded in Requirement 12 (Realtime
Reconnection with Exponential Backoff), exercised against the deterministic
:class:`~tests.fakes.realtime.FakeRealtimeAdapter`:

* **Property 16 (Reconnect backoff bound)** -- the pure
  :func:`~twitter_clone.realtime.connection.backoff_delay` returns
  ``min(max_delay, base_delay * 2 ** attempt)`` and never exceeds the maximum.
* **Property 17 (Reconnect re-subscribe and flush)** -- re-establishing the
  connection re-subscribes to *exactly* the prior channel set (de-duplicated,
  order preserved) and flushes *all* queued outbound events in FIFO order.
* **Property 18 (Disconnected queueing)** -- every outbound event emitted while
  the connection is not open is queued (none lost, FIFO) and presence is
  reported as degraded; once open, sends go through.

Determinism: the manager is driven with an injected non-blocking ``sleeper``
(records delays), a constant ``jitter`` (``lambda: 0.0``), a fixed-token
``token_source``, and a recording connection-state sink -- so the reconnect
loop never blocks and the assertions are reproducible.
"""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests import strategies as ds
from tests.fakes import FakeRealtimeAdapter
from twitter_clone.bil.result import ErrorKind, is_ok
from twitter_clone.bil.types import (
    AuthToken,
    ChannelId,
    ConnectionState,
    OutboundEvent,
)
from twitter_clone.realtime.connection import (
    RealtimeConnectionManager,
    backoff_delay,
)

# --- Test doubles ----------------------------------------------------------


class RecordingStateSink:
    """A minimal ``ConnectionStateSink`` that records every transition."""

    def __init__(self) -> None:
        self.states: list[ConnectionState] = []

    def set_connection_state(self, state: ConnectionState) -> None:
        self.states.append(state)


class RecordingSleeper:
    """A non-blocking ``Sleeper`` that records the delays it was asked to wait."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    def __call__(self, delay: float) -> None:
        self.delays.append(delay)


_FIXED_TOKEN = AuthToken(value="fixed-test-token")


def _make_manager(
    adapter: FakeRealtimeAdapter | None = None,
    *,
    channels: list[ChannelId] | None = None,
    base_delay: float = 0.5,
    max_delay: float = 30.0,
) -> tuple[
    RealtimeConnectionManager,
    FakeRealtimeAdapter,
    RecordingStateSink,
    RecordingSleeper,
]:
    """Build a manager wired to deterministic test doubles."""
    adapter = adapter or FakeRealtimeAdapter()
    sink = RecordingStateSink()
    sleeper = RecordingSleeper()
    manager = RealtimeConnectionManager(
        adapter,
        lambda: _FIXED_TOKEN,
        sink,
        sleeper=sleeper,
        jitter=lambda: 0.0,
        base_delay=base_delay,
        max_delay=max_delay,
        channels=channels,
    )
    return manager, adapter, sink, sleeper


def _channels() -> st.SearchStrategy[list[ChannelId]]:
    """Channel-id lists drawn from a small alphabet so duplicates recur often.

    A small alphabet guarantees the generator regularly produces repeated
    channel ids, which is exactly the input space that exercises the
    de-duplication requirement of Property 17.
    """
    return st.lists(st.text(alphabet="abcde", min_size=1, max_size=3), max_size=10)


# --- Property 16: Reconnect backoff bound ----------------------------------


class TestProperty16ReconnectBackoffBound:
    """Validates: Requirements 12.1."""

    @given(
        attempt=st.integers(min_value=0, max_value=200),
        base_delay=st.floats(
            min_value=1e-9, max_value=1e9, allow_nan=False, allow_infinity=False
        ),
        max_delay=st.floats(
            min_value=0.0, max_value=1e12, allow_nan=False, allow_infinity=False
        ),
    )
    def test_delay_is_clamped_exponential_and_never_exceeds_max(
        self, attempt: int, base_delay: float, max_delay: float
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 16: Reconnect backoff
        bound -- for attempt n the delay equals min(maxDelay, baseDelay * 2^n)
        and never exceeds maxDelay.

        Validates: Requirements 12.1
        """
        delay = backoff_delay(attempt, base_delay, max_delay)

        # Core invariant: the backoff delay is bounded above by the maximum.
        assert delay <= max_delay
        # And it is non-negative.
        assert delay >= 0.0

        # It equals min(max, base * 2**n), using the same overflow guard the
        # implementation applies for very large attempt counts.
        try:
            scaled = base_delay * (2**attempt)
        except OverflowError:
            expected = max_delay
        else:
            expected = min(max_delay, scaled)
        assert delay == expected

    def test_overflow_for_huge_attempt_returns_max_delay(self) -> None:
        """Feature: twitter-clone-social-platform, Property 16: Reconnect backoff
        bound -- an attempt count large enough to overflow the float scaling
        still yields exactly the (bounded) maximum delay.

        Validates: Requirements 12.1
        """
        # 2 ** 5000 is an enormous int; multiplying a float by it overflows,
        # and the bounded result must collapse to the ceiling.
        assert backoff_delay(5000, 1e9, 42.0) == 42.0

    def test_monotonic_until_clamped_then_pinned_to_max(self) -> None:
        """Feature: twitter-clone-social-platform, Property 16: Reconnect backoff
        bound -- delays grow as 2^n until they hit the ceiling, then stay there.

        Validates: Requirements 12.1
        """
        base, ceiling = 1.0, 8.0
        assert backoff_delay(0, base, ceiling) == 1.0
        assert backoff_delay(1, base, ceiling) == 2.0
        assert backoff_delay(2, base, ceiling) == 4.0
        assert backoff_delay(3, base, ceiling) == 8.0  # base*2^3 == ceiling
        assert backoff_delay(4, base, ceiling) == 8.0  # clamped
        assert backoff_delay(50, base, ceiling) == 8.0  # still clamped

    def test_raises_on_invalid_inputs(self) -> None:
        """Feature: twitter-clone-social-platform, Property 16: Reconnect backoff
        bound -- invalid inputs (negative attempt, non-positive base, negative
        max) are rejected.

        Validates: Requirements 12.1
        """
        with pytest.raises(ValueError):
            backoff_delay(-1, 1.0, 10.0)
        with pytest.raises(ValueError):
            backoff_delay(0, 0.0, 10.0)
        with pytest.raises(ValueError):
            backoff_delay(0, -1.0, 10.0)
        with pytest.raises(ValueError):
            backoff_delay(0, 1.0, -1.0)

    @given(
        attempt=st.integers(min_value=-1000, max_value=-1),
        base_delay=st.floats(
            min_value=1e-9, max_value=1e9, allow_nan=False, allow_infinity=False
        ),
        max_delay=st.floats(
            min_value=0.0, max_value=1e12, allow_nan=False, allow_infinity=False
        ),
    )
    def test_negative_attempt_always_raises(
        self, attempt: int, base_delay: float, max_delay: float
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 16: Reconnect backoff
        bound -- any negative attempt count raises regardless of the delays.

        Validates: Requirements 12.1
        """
        with pytest.raises(ValueError):
            backoff_delay(attempt, base_delay, max_delay)


# --- Property 17: Reconnect re-subscribe and flush -------------------------


class TestProperty17ReconnectResubscribeAndFlush:
    """Validates: Requirements 12.2."""

    @given(channels=_channels(), events=st.lists(ds.outbound_events(), max_size=8))
    def test_reestablish_resubscribes_exactly_and_flushes_in_order(
        self, channels: list[ChannelId], events: list[OutboundEvent]
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 17: Reconnect
        re-subscribe and flush -- re-establishing the connection re-subscribes to
        exactly the prior channels (de-duplicated, order preserved) and flushes
        all queued outbound events in FIFO order.

        Validates: Requirements 12.2
        """
        manager, adapter, _sink, _sleeper = _make_manager()

        # Subscribe + send while the connection is closed: subscriptions are
        # recorded for later replay and events queue rather than being issued.
        for channel in channels:
            manager.subscribe(channel)
        for event in events:
            assert manager.send(event) is None

        expected_channels = list(dict.fromkeys(channels))  # dedup, order kept

        # Nothing has reached the transport yet while closed.
        assert adapter.subscriptions == []
        assert adapter.sent_events == []
        assert manager.subscribed_channels == expected_channels
        assert manager.queued_events == list(events)

        # Re-establish the connection.
        assert manager.connect_once() is True
        assert manager.is_open is True

        # Re-subscribed to EXACTLY the prior channel set, in order, deduped.
        assert adapter.subscriptions == expected_channels
        # Flushed ALL queued events, in the order they were enqueued.
        assert adapter.sent_events == list(events)
        # The outbound queue is now empty.
        assert manager.queued_events == []

    def test_run_reconnect_loop_resubscribes_and_flushes_after_a_failed_attempt(
        self,
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 17: Reconnect
        re-subscribe and flush -- driving the backoff reconnect loop through a
        failed attempt then a success still restores exactly the prior channels
        and flushes the queue.

        Validates: Requirements 12.2
        """
        manager, adapter, _sink, sleeper = _make_manager()
        manager.subscribe("c1")
        manager.subscribe("c2")
        manager.subscribe("c1")  # duplicate -> deduped
        event = OutboundEvent(type="typing", payload={"on": True})
        assert manager.send(event) is None

        # First connect attempt fails; the loop retries and the default
        # adapter then succeeds on the next attempt.
        adapter.fail_connect(ErrorKind.TIMEOUT, "transient")
        assert manager.run_reconnect_loop(max_attempts=5) is True

        assert manager.is_open is True
        assert adapter.subscriptions == ["c1", "c2"]
        assert adapter.sent_events == [event]
        assert manager.queued_events == []
        # The loop waited (with backoff) before its attempts.
        assert len(sleeper.delays) >= 1


# --- Property 18: Disconnected queueing ------------------------------------


class TestProperty18DisconnectedQueueing:
    """Validates: Requirements 12.3."""

    @given(events=st.lists(ds.outbound_events(), min_size=1, max_size=10))
    def test_events_while_closed_are_queued_fifo_and_presence_degraded(
        self, events: list[OutboundEvent]
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 18: Disconnected
        queueing -- events emitted while not open are all queued (none lost,
        FIFO) and presence is marked degraded; once open, sends go through.

        Validates: Requirements 12.3
        """
        manager, adapter, _sink, _sleeper = _make_manager()
        assert manager.is_open is False

        for index, event in enumerate(events, start=1):
            result = manager.send(event)
            # While closed, send returns None (queued, not yet sent)...
            assert result is None
            # ...and the queue preserves FIFO order with nothing dropped.
            assert manager.queued_events == list(events[:index])
            # Presence is degraded exactly while the connection is not open.
            assert manager.presence_degraded is True
            assert manager.presence_degraded == (not manager.is_open)

        # None lost, and nothing reached the transport while closed.
        assert manager.queued_events == list(events)
        assert adapter.sent_events == []

        # Once open, the invariant flips and sends go through.
        assert manager.connect_once() is True
        assert manager.is_open is True
        assert manager.presence_degraded is False
        assert manager.presence_degraded == (not manager.is_open)

        # The previously queued events were flushed on re-establish...
        assert adapter.sent_events == list(events)
        # ...and a fresh send now goes straight through with a real Result.
        fresh = OutboundEvent(type="message.send", payload={"body": "hi"})
        result = manager.send(fresh)
        assert result is not None
        assert is_ok(result)
        assert adapter.sent_events[-1] == fresh
        assert manager.queued_events == []

    @given(events=st.lists(ds.outbound_events(), max_size=6))
    def test_presence_degraded_tracks_connection_state(
        self, events: list[OutboundEvent]
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 18: Disconnected
        queueing -- presence_degraded is the exact negation of is_open before and
        after the connection is established.

        Validates: Requirements 12.3
        """
        manager, _adapter, _sink, _sleeper = _make_manager()

        # Closed: degraded.
        assert manager.presence_degraded == (not manager.is_open)
        assert manager.presence_degraded is True

        for event in events:
            assert manager.send(event) is None
            assert manager.presence_degraded == (not manager.is_open)

        # Open: not degraded.
        assert manager.connect_once() is True
        assert manager.presence_degraded == (not manager.is_open)
        assert manager.presence_degraded is False

        # A subsequent drop degrades presence again.
        manager.handle_disconnect()
        assert manager.is_open is False
        assert manager.presence_degraded == (not manager.is_open)
        assert manager.presence_degraded is True
