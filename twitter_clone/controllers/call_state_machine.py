"""Call state machine for the Call Engine (1:1 voice/video).

This module encodes the deterministic transition function ``δ`` from the
design's *Call State Machine* (``callTransition`` algorithm). It is the pure,
data-driven core that the signaling lifecycle and media controls (task 12.2)
drive by feeding :class:`CallEvent` values.

Transition function ``δ`` (design):

* ``Idle      --start-->        Connecting``
* ``Idle      --incoming-->     Ringing``
* ``Ringing   --accept-->       Connecting``
* ``Ringing   --reject-->       Ended``
* ``Connecting --iceConnected--> Active``
* ``Connecting --fail-->        Failed``
* ``Active    --hangup-->       Ended``
* ``Active    --disconnect-->   Connecting``

Behavior (Requirements 9.2, 9.4, 9.5):

* A :class:`CallEvent` causes a transition **only** when ``(state, event)`` is
  defined in ``δ`` (Requirement 9.4).
* If the event is not defined for the current state, the current state is
  **retained unchanged** -- the invalid event is ignored (Requirement 9.5).
* ``incoming`` from ``Idle`` yields ``Ringing`` (Requirement 9.2).
"""

from __future__ import annotations

from enum import Enum, unique
from typing import TYPE_CHECKING

from twitter_clone.domain.enums import CallState

if TYPE_CHECKING:
    from twitter_clone.domain.models import Call


@unique
class CallEvent(Enum):
    """Events that can drive the call state machine.

    These correspond one-to-one with the labelled edges of ``δ`` in the
    design's *Call State Machine* section.
    """

    START = "start"
    INCOMING = "incoming"
    ACCEPT = "accept"
    REJECT = "reject"
    ICE_CONNECTED = "ice_connected"
    FAIL = "fail"
    HANGUP = "hangup"
    DISCONNECT = "disconnect"


# The transition function δ as a data-driven mapping. Only the pairs present
# here are defined transitions; every other (state, event) pair is undefined
# and therefore retains the current state (Requirements 9.4, 9.5).
_DELTA: dict[tuple[CallState, CallEvent], CallState] = {
    (CallState.IDLE, CallEvent.START): CallState.CONNECTING,
    (CallState.IDLE, CallEvent.INCOMING): CallState.RINGING,
    (CallState.RINGING, CallEvent.ACCEPT): CallState.CONNECTING,
    (CallState.RINGING, CallEvent.REJECT): CallState.ENDED,
    (CallState.CONNECTING, CallEvent.ICE_CONNECTED): CallState.ACTIVE,
    (CallState.CONNECTING, CallEvent.FAIL): CallState.FAILED,
    (CallState.ACTIVE, CallEvent.HANGUP): CallState.ENDED,
    (CallState.ACTIVE, CallEvent.DISCONNECT): CallState.CONNECTING,
}


def is_defined_transition(state: CallState, event: CallEvent) -> bool:
    """Return whether ``event`` is defined for ``state`` in ``δ``.

    This is ``ev ∈ dom(δ(state, ·))`` from the design. When ``False``, applying
    the event leaves the state unchanged (Requirement 9.5).
    """
    return (state, event) in _DELTA


def next_call_state(state: CallState, event: CallEvent) -> CallState:
    """Return ``δ(state, event)`` as a pure function over :class:`CallState`.

    Transitions to the target state only when the transition is defined for the
    current state and event (Requirement 9.4); otherwise the current ``state``
    is returned unchanged so the call retains its state (Requirement 9.5).

    Args:
        state: The current call state.
        event: The event being applied.

    Returns:
        The target state if ``(state, event)`` is defined in ``δ``, else the
        unchanged ``state``.
    """
    return _DELTA.get((state, event), state)


def call_transition(call: Call, event: CallEvent) -> Call:
    """Apply ``event`` to ``call`` and update its state in place.

    Mirrors the design's ``callTransition`` algorithm: it computes
    ``δ(call.state, event)`` and assigns it to ``call.state``. When the event
    is undefined for the current state, ``δ`` returns the current state, so the
    assignment is a no-op and the call's state (and all other fields such as
    ``muted`` and ``camera_on``) is retained unchanged (Requirements 9.4, 9.5).

    Args:
        call: The call to transition. Mutated in place.
        event: The event being applied.

    Returns:
        The same ``call`` instance, with ``state`` updated to the target state
        when the transition is defined.
    """
    call.state = next_call_state(call.state, event)
    return call
