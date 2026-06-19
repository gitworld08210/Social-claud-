"""Tests for the Call Engine (1:1 voice/video) -- tasks 12.3 and 12.4.

This module covers two facets of the Call Engine:

* **Task 12.3 / Property 11 (Call transition validity)** -- a property-based
  test (Hypothesis) plus an exhaustive table test that the deterministic
  transition function ``δ`` in
  :mod:`twitter_clone.controllers.call_state_machine` only ever realizes edges
  that are members of ``δ`` and leaves the state unchanged for events that are
  undefined for the current state.
* **Task 12.4 (call failure handling)** -- unit tests over
  :class:`twitter_clone.controllers.call_engine.CallEngine` that each failure
  path (local media denied by returning ``None``, local media denied by
  raising, ICE negotiation failure, and an unreachable signaling relay) sets the
  call to ``Failed`` and releases the acquired media tracks.

The engine is exercised against the in-memory
:class:`~tests.fakes.signaling.FakeSignalingAdapter` and a recording
:class:`_FakeCallMediaController` double defined here; no real WebRTC stack,
network, or mocks of internal call-engine logic are used.
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from tests.fakes.signaling import FakeSignalingAdapter
from twitter_clone.bil.result import ErrorKind
from twitter_clone.bil.types import SDP, IceCandidate, SdpKind
from twitter_clone.controllers.call_engine import CallEngine, CallMediaHandle
from twitter_clone.controllers.call_state_machine import (
    CallEvent,
    call_transition,
    is_defined_transition,
    next_call_state,
)
from twitter_clone.domain.enums import CallKind, CallState
from twitter_clone.domain.models import Call, User

# ---------------------------------------------------------------------------
# Reference transition function δ (mirrors the design / state-machine module).
#
# Defined here independently of the implementation so the tests assert against
# the *specification* of δ rather than re-using the module under test.
# ---------------------------------------------------------------------------

_REFERENCE_DELTA: dict[tuple[CallState, CallEvent], CallState] = {
    (CallState.IDLE, CallEvent.START): CallState.CONNECTING,
    (CallState.IDLE, CallEvent.INCOMING): CallState.RINGING,
    (CallState.RINGING, CallEvent.ACCEPT): CallState.CONNECTING,
    (CallState.RINGING, CallEvent.REJECT): CallState.ENDED,
    (CallState.CONNECTING, CallEvent.ICE_CONNECTED): CallState.ACTIVE,
    (CallState.CONNECTING, CallEvent.FAIL): CallState.FAILED,
    (CallState.ACTIVE, CallEvent.HANGUP): CallState.ENDED,
    (CallState.ACTIVE, CallEvent.DISCONNECT): CallState.CONNECTING,
}


_PEER = User(id="peer-1", handle="@peer", display_name="Peer")


# ---------------------------------------------------------------------------
# Test double: a recording CallMediaController.
# ---------------------------------------------------------------------------


class _FakeHandle:
    """A trivial opaque media handle (structurally a ``CallMediaHandle``)."""


class _FakeCallMediaController:
    """A recording test double for the injected ``CallMediaController``.

    Records every method invocation so failure-path assertions can check, for
    example, that :meth:`release` was called. Acquisition behavior is
    configurable to simulate denial: ``acquire_result=None`` returns ``None``
    (access denied) and ``acquire_raises`` raises to simulate a capture
    exception. By default acquisition succeeds with a fresh handle.

    Satisfies the :class:`twitter_clone.controllers.call_engine.CallMediaController`
    structural protocol.
    """

    def __init__(
        self,
        *,
        acquire_result: CallMediaHandle | None = None,
        deny: bool = False,
        acquire_raises: bool = False,
    ) -> None:
        # When deny is True, acquisition returns None (access denied); otherwise
        # it returns the provided handle (or a fresh one).
        self._acquire_result: CallMediaHandle | None = (
            None if deny else (acquire_result or _FakeHandle())
        )
        self._acquire_raises = acquire_raises

        self.acquired_kinds: list[CallKind] = []
        self.create_offer_calls = 0
        self.create_answer_calls = 0
        self.set_remote_calls: list[SDP] = []
        self.add_ice_calls: list[IceCandidate] = []
        self.toggle_mic_calls: list[bool] = []
        self.toggle_camera_calls: list[bool] = []
        self.release_calls = 0

    # -- CallMediaController contract -----------------------------------

    def acquire_local_media(self, kind: CallKind) -> CallMediaHandle | None:
        self.acquired_kinds.append(kind)
        if self._acquire_raises:
            raise RuntimeError("simulated getUserMedia failure")
        return self._acquire_result

    def create_offer(self) -> SDP:
        self.create_offer_calls += 1
        return SDP(kind=SdpKind.OFFER, sdp="v=0 offer")

    def create_answer(self) -> SDP:
        self.create_answer_calls += 1
        return SDP(kind=SdpKind.ANSWER, sdp="v=0 answer")

    def set_remote(self, sdp: SDP) -> None:
        self.set_remote_calls.append(sdp)

    def add_ice(self, candidate: IceCandidate) -> None:
        self.add_ice_calls.append(candidate)

    def toggle_mic(self, on: bool) -> None:
        self.toggle_mic_calls.append(on)

    def toggle_camera(self, on: bool) -> None:
        self.toggle_camera_calls.append(on)

    def release(self) -> None:
        self.release_calls += 1


def _make_engine(
    media: _FakeCallMediaController,
) -> tuple[CallEngine, FakeSignalingAdapter]:
    """Build a CallEngine wired to a fake signaling adapter and the given media."""
    signaling = FakeSignalingAdapter()
    engine = CallEngine(signaling, media, id_factory=lambda: "call-1")
    return engine, signaling


# ===========================================================================
# Task 12.3 / Property 11 -- Call transition validity
# ===========================================================================


class TestCallTransitionValidity:
    """Property 11: every realized transition is in δ; undefined events no-op."""

    @given(events=st.lists(st.sampled_from(list(CallEvent)), max_size=30))
    def test_realized_transitions_are_members_of_delta(
        self, events: list[CallEvent]
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 11: Call transition
        validity -- for any sequence of CallEvents applied via call_transition
        starting from IDLE, every realized transition is a member of δ for the
        current state/event, and an event undefined for the current state leaves
        the state unchanged.

        Validates: Requirements 9.2, 9.4, 9.5
        """
        call = Call(id="c1", peer=_PEER, kind=CallKind.VIDEO, state=CallState.IDLE)
        for event in events:
            prev = call.state
            call_transition(call, event)
            if is_defined_transition(prev, event):
                # A defined event must move to exactly δ(prev, event).
                assert call.state == next_call_state(prev, event)
                assert (prev, event) in _REFERENCE_DELTA
                assert call.state == _REFERENCE_DELTA[(prev, event)]
            else:
                # An undefined event leaves the state unchanged (Req 9.5).
                assert call.state == prev
                assert (prev, event) not in _REFERENCE_DELTA

    def test_delta_table_matches_reference_for_all_pairs(self) -> None:
        """Exhaustive (state, event) table check of δ.

        Enumerates every (CallState, CallEvent) pair and verifies
        next_call_state matches the reference δ for defined pairs and the
        identity (unchanged state) for undefined pairs.

        Validates: Requirements 9.2, 9.4, 9.5
        """
        for state in CallState:
            for event in CallEvent:
                defined = (state, event) in _REFERENCE_DELTA
                assert is_defined_transition(state, event) is defined
                if defined:
                    assert next_call_state(state, event) == _REFERENCE_DELTA[
                        (state, event)
                    ]
                else:
                    # Undefined => identity: state retained unchanged.
                    assert next_call_state(state, event) == state

    def test_incoming_from_idle_rings(self) -> None:
        """INCOMING from IDLE yields RINGING (Req 9.2).

        Validates: Requirements 9.2
        """
        call = Call(id="c1", peer=_PEER, kind=CallKind.VOICE, state=CallState.IDLE)
        call_transition(call, CallEvent.INCOMING)
        assert call.state == CallState.RINGING


# ===========================================================================
# Task 12.4 -- Call failure handling (Requirement 9.7)
# ===========================================================================


class TestCallFailureHandling:
    """Each failure path sets the call to FAILED and releases media (Req 9.7)."""

    def test_media_denied_returns_none_on_start_fails_and_releases(self) -> None:
        """(a) acquire_local_media returns None at start -> FAILED + release.

        Validates: Requirements 9.7
        """
        media = _FakeCallMediaController(deny=True)
        engine, signaling = _make_engine(media)

        call = engine.start_call(_PEER, CallKind.VIDEO)

        assert call.state == CallState.FAILED
        assert media.release_calls >= 1
        # Media denied before any offer: nothing should have been relayed.
        assert signaling.sent_offers == []
        assert media.create_offer_calls == 0

    def test_media_denied_by_raising_on_start_fails_and_releases(self) -> None:
        """(b) acquire_local_media raises at start -> FAILED + release.

        Validates: Requirements 9.7
        """
        media = _FakeCallMediaController(acquire_raises=True)
        engine, signaling = _make_engine(media)

        call = engine.start_call(_PEER, CallKind.VOICE)

        assert call.state == CallState.FAILED
        assert media.release_calls >= 1
        assert signaling.sent_offers == []

    def test_ice_failure_from_connecting_fails_and_releases(self) -> None:
        """(c) mark_ice_failed from CONNECTING -> FAILED + release.

        Validates: Requirements 9.7
        """
        media = _FakeCallMediaController()  # acquisition succeeds
        engine, _ = _make_engine(media)

        # Drive a successful start so the call is CONNECTING with media acquired.
        call = engine.start_call(_PEER, CallKind.VIDEO)
        assert call.state == CallState.CONNECTING
        release_before = media.release_calls

        engine.mark_ice_failed(call)

        assert call.state == CallState.FAILED
        assert media.release_calls == release_before + 1

    def test_relay_failure_on_start_fails_and_releases(self) -> None:
        """(d) signaling relay failure (fail_offer) on start_call -> FAILED + release.

        Validates: Requirements 9.7
        """
        media = _FakeCallMediaController()  # acquisition succeeds
        engine, signaling = _make_engine(media)
        # Force the next send_offer to fail (e.g. unreachable relay).
        signaling.fail_offer(ErrorKind.NETWORK, "relay unreachable")

        call = engine.start_call(_PEER, CallKind.VIDEO)

        assert call.state == CallState.FAILED
        assert media.release_calls >= 1
        # The offer was attempted (recorded) but the relay failed.
        assert len(signaling.sent_offers) == 1
