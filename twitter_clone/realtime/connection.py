"""Realtime reconnection / connection manager (task 10.1).

This module implements the *connection-lifecycle* half of the Realtime Event
Bus -- the ``reconnect`` algorithm from the design -- alongside the inbound
dispatch implemented in :mod:`twitter_clone.realtime.event_bus`. Its
responsibilities map one-to-one onto Requirement 12:

* **Reconnect with exponential backoff (Requirement 12.1).** While the realtime
  connection is not ``OPEN`` the manager keeps retrying ``connect(token)``,
  waiting ``backoff_delay(attempt, base, max)`` (plus jitter) before each
  attempt. The delay is the minimum of the configured maximum and
  ``base * 2 ** attempt`` and therefore **never exceeds** the maximum delay.
* **Re-subscribe and flush on re-establish (Requirement 12.2).** When a connect
  attempt succeeds the manager re-subscribes to *exactly* the set of channels it
  had subscribed to before the drop and flushes *all* queued outbound events, in
  the order they were enqueued.
* **Disconnected queueing + degraded presence (Requirement 12.3).** While the
  connection is not ``OPEN`` every outbound realtime event is queued (none are
  lost) and presence is reported as degraded.

Determinism / testability
--------------------------
Everything that would otherwise depend on wall-clock time or randomness is
injected through the constructor:

* ``sleeper`` -- a ``Callable[[float], None]`` invoked to wait. Tests pass a
  recording no-op so the reconnect loop never blocks.
* ``jitter`` -- a ``Callable[[], float]`` added to the (bounded) backoff delay.
  Tests pass a constant (e.g. ``lambda: 0.0``) for reproducibility.

The backoff math itself lives in the module-level pure function
:func:`backoff_delay`, which can be property-tested in isolation (Property 16)
without constructing a manager.

The manager drives the :class:`~twitter_clone.realtime.event_bus.EventBus`
connection state through any object satisfying :class:`ConnectionStateSink`
(the event bus exposes ``set_connection_state``), so the dispatch side observes
``CONNECTING`` / ``OPEN`` / ``CLOSED`` transitions as they happen.

Pure standard library: ``logging``, ``typing`` / ``collections.abc``, plus the
BIL contract types.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Final, Protocol

from twitter_clone.bil.adapters import RealtimeAdapter
from twitter_clone.bil.result import Result, is_ok
from twitter_clone.bil.types import (
    Ack,
    AuthToken,
    ChannelId,
    ConnectionState,
    OutboundEvent,
)

__all__ = [
    "backoff_delay",
    "ConnectionStateSink",
    "TokenSource",
    "Sleeper",
    "Jitter",
    "RealtimeConnectionManager",
]

logger: Final = logging.getLogger(__name__)


def backoff_delay(attempt: int, base_delay: float, max_delay: float) -> float:
    """Return the exponential-backoff delay for ``attempt`` (Requirement 12.1).

    The delay is ``min(max_delay, base_delay * 2 ** attempt)``. This is a pure
    function of its arguments -- no clock, no randomness -- so it is directly
    property-testable (Property 16). Two invariants hold for every non-negative
    ``attempt``:

    * the result equals ``min(max_delay, base_delay * 2 ** attempt)``; and
    * the result **never exceeds** ``max_delay``.

    Jitter is intentionally *not* part of this function: the reconnect loop adds
    jitter to the value returned here when it actually waits, keeping the bound
    above a property of the pure delay.

    Args:
        attempt: The zero-based retry attempt count. Must be ``>= 0``.
        base_delay: The base delay (seconds). Must be ``> 0``.
        max_delay: The ceiling on the delay (seconds). Must be ``>= 0``.

    Raises:
        ValueError: if ``attempt`` is negative, ``base_delay`` is not positive,
            or ``max_delay`` is negative.
    """
    if attempt < 0:
        raise ValueError(f"attempt must be non-negative, got {attempt}")
    if base_delay <= 0:
        raise ValueError(f"base_delay must be positive, got {base_delay}")
    if max_delay < 0:
        raise ValueError(f"max_delay must be non-negative, got {max_delay}")

    # ``2 ** attempt`` is an arbitrary-precision int; for large attempts the
    # float multiplication can overflow. Because the result is clamped to
    # ``max_delay`` anyway, an overflow simply means "use the ceiling".
    try:
        scaled: float = base_delay * (2**attempt)
    except OverflowError:
        return max_delay
    return min(max_delay, scaled)


class ConnectionStateSink(Protocol):
    """Anything the manager can push connection-state transitions into.

    Satisfied by :class:`twitter_clone.realtime.event_bus.EventBus` via its
    ``set_connection_state`` method; expressed as a Protocol so the manager is
    decoupled from the concrete bus implementation.
    """

    def set_connection_state(self, state: ConnectionState) -> None:
        """Record the latest realtime connection state."""
        ...


#: Supplies the current auth token for a connect attempt. Bound to
#: ``AuthManager.current_token`` by the composition root. Returns ``None`` when
#: the client is not authenticated, in which case a connect attempt is skipped.
TokenSource = Callable[[], AuthToken | None]

#: Injected wait primitive (seconds -> None). Real runtime uses ``time.sleep``;
#: tests pass a non-blocking recorder.
Sleeper = Callable[[float], None]

#: Injected jitter source (-> seconds) added to the bounded backoff delay before
#: waiting. Tests pass a constant for determinism.
Jitter = Callable[[], float]


class RealtimeConnectionManager:
    """Owns realtime (re)connection, channel re-subscription, and outbound queueing.

    The manager sits between the feature controllers (which call
    :meth:`subscribe` and :meth:`send`) and the BIL
    :class:`~twitter_clone.bil.adapters.RealtimeAdapter`. It tracks the set of
    subscribed channels and a FIFO queue of outbound events so that, after a
    drop, it can restore the prior subscriptions and replay the queue exactly
    (Requirement 12.2). While disconnected it never drops an outbound event and
    reports presence as degraded (Requirement 12.3).

    Args:
        adapter: The realtime transport contract.
        token_source: Supplies the current auth token for each connect attempt.
        state_sink: Receives ``CONNECTING`` / ``OPEN`` / ``CLOSED`` transitions
            (typically the :class:`EventBus`).
        sleeper: Injected wait primitive (so the reconnect loop is deterministic
            in tests).
        jitter: Injected jitter source added to each backoff delay.
        base_delay: Base backoff delay in seconds (must be ``> 0``).
        max_delay: Maximum backoff delay in seconds (must be ``>= base_delay``).
        channels: Optional initial set of channels to (re-)subscribe to.
    """

    def __init__(
        self,
        adapter: RealtimeAdapter,
        token_source: TokenSource,
        state_sink: ConnectionStateSink,
        *,
        sleeper: Sleeper,
        jitter: Jitter,
        base_delay: float,
        max_delay: float,
        channels: list[ChannelId] | None = None,
    ) -> None:
        if base_delay <= 0:
            raise ValueError(f"base_delay must be positive, got {base_delay}")
        if max_delay < base_delay:
            raise ValueError(
                f"max_delay ({max_delay}) must be >= base_delay ({base_delay})"
            )

        self._adapter = adapter
        self._token_source = token_source
        self._state_sink = state_sink
        self._sleeper = sleeper
        self._jitter = jitter
        self._base_delay = base_delay
        self._max_delay = max_delay

        # Insertion-ordered, de-duplicated set of subscribed channels. A dict
        # with ``None`` values preserves order (Python 3.7+) and gives O(1)
        # membership, so re-subscribe replays *exactly* the prior channels in a
        # deterministic order (Requirement 12.2).
        self._subscribed_channels: dict[ChannelId, None] = {}
        for channel in channels or []:
            self._subscribed_channels[channel] = None

        # FIFO queue of outbound events buffered while not OPEN. Never silently
        # truncated (Requirement 12.3).
        self._outbound_queue: list[OutboundEvent] = []

        # The connection starts closed; nothing has been established yet.
        self._state: ConnectionState = ConnectionState.CLOSED
        # Zero-based retry counter feeding ``backoff_delay``.
        self._attempt: int = 0

    # -- observable state -------------------------------------------------

    @property
    def connection_state(self) -> ConnectionState:
        """The manager's current view of the realtime connection state."""
        return self._state

    @property
    def is_open(self) -> bool:
        """Whether the connection is ``OPEN``."""
        return self._state is ConnectionState.OPEN

    @property
    def presence_degraded(self) -> bool:
        """Whether presence is degraded.

        Presence is degraded exactly while the connection is not ``OPEN``
        (Requirement 12.3); it is derived from the connection state so the two
        can never drift out of sync.
        """
        return not self.is_open

    @property
    def attempt(self) -> int:
        """The current zero-based reconnect attempt counter."""
        return self._attempt

    @property
    def subscribed_channels(self) -> list[ChannelId]:
        """The channels the manager will (re-)subscribe to, in subscription order."""
        return list(self._subscribed_channels)

    @property
    def queued_events(self) -> list[OutboundEvent]:
        """A snapshot of the outbound events currently queued (FIFO order)."""
        return list(self._outbound_queue)

    # -- state transitions ------------------------------------------------

    def _set_state(self, state: ConnectionState) -> None:
        """Update internal state and mirror it onto the state sink (event bus)."""
        self._state = state
        self._state_sink.set_connection_state(state)

    def handle_disconnect(self) -> None:
        """Mark the connection as dropped.

        Moves the manager to ``CLOSED`` (so :attr:`presence_degraded` becomes
        true and subsequent sends queue) and arms the next reconnect cycle by
        resetting the attempt counter. Call this when the transport reports a
        lost connection; then drive :meth:`run_reconnect_loop` to recover.
        """
        self._set_state(ConnectionState.CLOSED)
        self._attempt = 0

    # -- subscriptions ----------------------------------------------------

    def subscribe(self, channel: ChannelId) -> None:
        """Record ``channel`` as subscribed and subscribe now if connected.

        The channel is added to the tracked set regardless of connection state
        so it is restored on the next re-establish (Requirement 12.2). If the
        connection is currently ``OPEN`` the subscription is also issued
        immediately; otherwise it is deferred until reconnect.
        """
        self._subscribed_channels[channel] = None
        if self.is_open:
            self._adapter.subscribe(channel)

    # -- outbound send ----------------------------------------------------

    def send(self, event: OutboundEvent) -> Result[Ack] | None:
        """Send an outbound event, or queue it while disconnected.

        * **Connection open.** The event is sent through the adapter and the
          adapter's :class:`~twitter_clone.bil.result.Result` is returned. If
          the send fails, the event is re-queued (it is not lost) so it will be
          replayed on the next re-establish, and the failing ``Result`` is
          returned.
        * **Connection not open.** The event is appended to the outbound queue
          (none lost, FIFO preserved) and ``None`` is returned to signal "queued,
          not yet sent" (Requirement 12.3).
        """
        if not self.is_open:
            self._outbound_queue.append(event)
            return None

        result = self._adapter.send(event)
        if not is_ok(result):
            # Treat a failed send as a transient drop: keep the event so the
            # flush after the next successful connect replays it in order.
            self._outbound_queue.append(event)
        return result

    # -- reconnect lifecycle ----------------------------------------------

    def connect_once(self) -> bool:
        """Attempt a single connect (no backoff wait). Returns success.

        Sets the state to ``CONNECTING``, fetches the current token, and tries
        ``adapter.connect``. On success the connection is brought to ``OPEN`` and
        the re-subscribe + flush sequence runs (:meth:`_on_established`). If no
        token is available the attempt is skipped and the manager returns to
        ``CLOSED``.
        """
        self._set_state(ConnectionState.CONNECTING)
        token = self._token_source()
        if token is None:
            logger.warning("no auth token available; skipping connect attempt")
            self._set_state(ConnectionState.CLOSED)
            return False

        result = self._adapter.connect(token)
        if is_ok(result):
            self._on_established()
            return True

        self._set_state(ConnectionState.CLOSED)
        return False

    def run_reconnect_loop(self, *, max_attempts: int | None = None) -> bool:
        """Reconnect with exponential backoff until ``OPEN`` (Requirement 12.1).

        Mirrors the design's ``reconnect`` loop: *while the connection is not
        open*, wait ``backoff_delay(attempt, base, max) + jitter()`` and then try
        to connect, incrementing the attempt counter each iteration. The
        per-iteration wait is bounded by ``max_delay`` (before jitter), and the
        attempt counter strictly increases, guaranteeing progress.

        ``max_attempts`` bounds the number of iterations so callers (and tests)
        can run the loop without risking an unbounded spin when the backend stays
        unreachable; when omitted the loop runs until the connection opens.

        Returns ``True`` if the connection is ``OPEN`` on exit, ``False`` if the
        attempt budget was exhausted first.
        """
        while not self.is_open:
            if max_attempts is not None and self._attempt >= max_attempts:
                logger.warning(
                    "reconnect attempt budget (%d) exhausted while still %s",
                    max_attempts,
                    self._state.value,
                )
                return False

            delay = backoff_delay(self._attempt, self._base_delay, self._max_delay)
            self._sleeper(delay + self._jitter())
            self.connect_once()
            self._attempt += 1

        return True

    # -- re-establish bookkeeping -----------------------------------------

    def _on_established(self) -> None:
        """Bring a freshly connected transport to ``OPEN`` and restore session.

        Order matters: the state is set to ``OPEN`` first so that the immediate
        re-subscribe and queue-flush issue against an open connection, then the
        attempt counter is reset so a future drop starts backoff from zero.
        """
        self._set_state(ConnectionState.OPEN)
        self._resubscribe_all()
        self._flush_outbound_queue()
        self._attempt = 0

    def _resubscribe_all(self) -> None:
        """Re-subscribe to exactly the prior channel set (Requirement 12.2)."""
        for channel in self._subscribed_channels:
            self._adapter.subscribe(channel)

    def _flush_outbound_queue(self) -> None:
        """Flush all queued outbound events in FIFO order (Requirement 12.2).

        Each queued event is sent through the adapter in the order it was
        enqueued. If a send fails mid-flush the connection has likely dropped
        again: the failing event and every event after it are retained (still in
        order) so they are not lost and will be replayed on the next
        re-establish.
        """
        pending = self._outbound_queue
        self._outbound_queue = []
        for index, event in enumerate(pending):
            result = self._adapter.send(event)
            if not is_ok(result):
                # Preserve order: requeue the failed event and the remainder
                # ahead of anything enqueued since the flush began.
                self._outbound_queue = pending[index:] + self._outbound_queue
                logger.warning(
                    "flush interrupted after %d event(s); %d event(s) re-queued",
                    index,
                    len(self._outbound_queue),
                )
                return
