"""In-memory fake :class:`~twitter_clone.bil.adapters.SignalingAdapter`.

A deterministic, test-only implementation of the WebRTC negotiation transport.
It records every offer, answer, and ICE candidate sent, and lets tests drive
registered ``on_signal`` handlers by injecting inbound signaling events
(offers, answers, candidates) -- exactly what Call Engine tests need to exercise
the signaling lifecycle.

Controlling the fake from a test
--------------------------------
* **Outbound** -- ``send_offer`` / ``send_answer`` / ``send_ice_candidate``
  append to ``sent_offers`` / ``sent_answers`` / ``sent_ice`` and return a
  seeded result (default ``Ok(None)``). Use ``fail_offer`` / ``fail_answer`` /
  ``fail_ice`` to force a normalized error on the next matching call.
* **Inbound** -- :meth:`inject_signal` drives every handler registered via
  ``on_signal`` (incoming offer/answer/candidate). Injected events are recorded
  in ``injected_signals``.
* **Handlers** -- ``on_signal`` returns an idempotent :class:`FakeSubscription`.

TEST-ONLY: never imported by production code (Requirement 3).
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable

from tests.fakes.subscription import FakeSubscription
from twitter_clone.bil.adapters import SignalingAdapter
from twitter_clone.bil.result import ErrorKind, Ok, Result, err
from twitter_clone.bil.types import SDP, IceCandidate, SignalEvent, Subscription
from twitter_clone.domain.models import Id


class FakeSignalingAdapter(SignalingAdapter):
    """Deterministic in-memory fake of :class:`SignalingAdapter`."""

    def __init__(self) -> None:
        #: ``(call_id, sdp)`` for each ``send_offer`` call, in order.
        self.sent_offers: list[tuple[Id, SDP]] = []
        #: ``(call_id, sdp)`` for each ``send_answer`` call, in order.
        self.sent_answers: list[tuple[Id, SDP]] = []
        #: ``(call_id, candidate)`` for each ``send_ice_candidate`` call.
        self.sent_ice: list[tuple[Id, IceCandidate]] = []
        #: Every inbound signal delivered via :meth:`inject_signal`.
        self.injected_signals: list[SignalEvent] = []

        # Canned response queues.
        self._offer: deque[Result[None]] = deque()
        self._answer: deque[Result[None]] = deque()
        self._ice: deque[Result[None]] = deque()

        # Registered inbound-signal handlers.
        self._handlers: list[Callable[[SignalEvent], None]] = []

    # -- seeding / scenario helpers --------------------------------------

    def queue_offer(self, *results: Result[None]) -> None:
        """Enqueue raw ``send_offer`` ``Result`` values."""
        self._offer.extend(results)

    def fail_offer(self, kind: ErrorKind, message: str, *, retryable: bool = False) -> None:
        """Force the next ``send_offer`` to fail."""
        self._offer.append(err(kind, message, retryable=retryable))

    def queue_answer(self, *results: Result[None]) -> None:
        """Enqueue raw ``send_answer`` ``Result`` values."""
        self._answer.extend(results)

    def fail_answer(self, kind: ErrorKind, message: str, *, retryable: bool = False) -> None:
        """Force the next ``send_answer`` to fail."""
        self._answer.append(err(kind, message, retryable=retryable))

    def queue_ice(self, *results: Result[None]) -> None:
        """Enqueue raw ``send_ice_candidate`` ``Result`` values."""
        self._ice.extend(results)

    def fail_ice(self, kind: ErrorKind, message: str, *, retryable: bool = False) -> None:
        """Force the next ``send_ice_candidate`` to fail."""
        self._ice.append(err(kind, message, retryable=retryable))

    def inject_signal(self, event: SignalEvent) -> None:
        """Deliver an inbound signaling event to every ``on_signal`` handler."""
        self.injected_signals.append(event)
        for handler in list(self._handlers):
            handler(event)

    @property
    def handler_count(self) -> int:
        """Number of currently attached inbound-signal handlers."""
        return len(self._handlers)

    # -- SignalingAdapter contract ---------------------------------------

    def send_offer(self, call_id: Id, sdp: SDP) -> Result[None]:
        self.sent_offers.append((call_id, sdp))
        if self._offer:
            return self._offer.popleft()
        return Ok(None)

    def send_answer(self, call_id: Id, sdp: SDP) -> Result[None]:
        self.sent_answers.append((call_id, sdp))
        if self._answer:
            return self._answer.popleft()
        return Ok(None)

    def send_ice_candidate(self, call_id: Id, candidate: IceCandidate) -> Result[None]:
        self.sent_ice.append((call_id, candidate))
        if self._ice:
            return self._ice.popleft()
        return Ok(None)

    def on_signal(self, handler: Callable[[SignalEvent], None]) -> Subscription:
        self._handlers.append(handler)

        def _detach() -> None:
            if handler in self._handlers:
                self._handlers.remove(handler)

        return FakeSubscription(_detach)
