"""Call Engine -- signaling lifecycle and media controls for 1:1 calls.

This module implements the Call Engine (design Component 6) on top of the pure
call state machine from :mod:`twitter_clone.controllers.call_state_machine`
(task 12.1). It drives the deterministic transition function ``δ`` via
:func:`~twitter_clone.controllers.call_state_machine.call_transition` while
orchestrating two injected boundaries:

* the :class:`~twitter_clone.bil.adapters.SignalingAdapter` -- the WebRTC
  negotiation transport used to relay SDP offers/answers and ICE candidates;
* a :class:`CallMediaController` -- the local media / peer-connection boundary.

Why ``CallMediaController`` is an injected interface
----------------------------------------------------
Real one-to-one calls rely on browser/native ``getUserMedia`` and an
``RTCPeerConnection`` -- capabilities that have **no server-side Python
implementation**. Mirroring how the Live Streaming Controller depends on the
injected :class:`~twitter_clone.media.engine.MediaEngine`, the Call Engine
depends only on the :class:`CallMediaController` *contract* (a
:class:`typing.Protocol`); the real client binds the concrete WebRTC-backed
implementation and tests bind a double.

Responsibilities (task 12.2):

* :meth:`CallEngine.start_call` -- acquire local media for the requested kind
  and, when acquired, drive ``START`` and create + send an SDP offer
  (Requirement 9.1). Denied media takes the failure path (Requirement 9.7).
* :meth:`CallEngine.receive_offer` / the inbound ``OFFER`` signal -- set the
  call to ``Ringing`` (Requirement 9.2, already encoded in ``δ``).
* :meth:`CallEngine.accept_call` -- create + send an SDP answer and drive
  ``ACCEPT`` (Requirement 9.3).
* ICE exchange -- :meth:`CallEngine.send_local_ice_candidate` transmits local
  candidates; inbound ``ICE_CANDIDATE`` signals are applied to the media
  controller; :meth:`CallEngine.mark_ice_connected` drives ``ICE_CONNECTED`` to
  ``Active``.
* :meth:`CallEngine.toggle_microphone` / :meth:`CallEngine.toggle_camera` --
  during an active call, flip the corresponding media toggle (``muted`` /
  ``camera_on``) **and** the transmitted media tracks (Requirement 9.6).
* The failure path -- denied media, ICE failure, or an unreachable relay each
  set the call to ``Failed`` and release the acquired media tracks
  (Requirement 9.7).

Everything here is pure standard library and depends only on contracts, never
on a concrete signaling endpoint or media stack.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Final, Protocol, runtime_checkable
from uuid import uuid4

from twitter_clone.bil.adapters import SignalingAdapter
from twitter_clone.bil.result import is_err
from twitter_clone.bil.types import SDP, IceCandidate, SignalEvent, SignalKind, Subscription
from twitter_clone.controllers.call_state_machine import (
    CallEvent,
    call_transition,
    is_defined_transition,
)
from twitter_clone.domain.enums import CallKind, CallState
from twitter_clone.domain.models import Call, Id, User

__all__ = ["CallEngine", "CallMediaController", "CallMediaHandle"]

logger: Final = logging.getLogger(__name__)


def _default_id_factory() -> str:
    """Return a fresh client-generated call identifier (uuid4 hex).

    Injectable via :class:`CallEngine` so tests can supply deterministic ids.
    """
    return uuid4().hex


@runtime_checkable
class CallMediaHandle(Protocol):
    """An opaque handle to acquired local media / an active call session.

    Returned by :meth:`CallMediaController.acquire_local_media`. It is
    deliberately structureless: the engine only checks whether acquisition
    succeeded (a non-``None`` handle) and never inspects its internals, which
    lets the concrete media controller bind any representation it likes.
    """


@runtime_checkable
class CallMediaController(Protocol):
    """The injected local-media / peer-connection boundary for a 1:1 call.

    A :class:`typing.Protocol` so any object exposing these methods satisfies
    the contract -- the real WebRTC-backed controller in the client, or a test
    double. No concrete implementation lives here; the real one wraps
    ``getUserMedia`` and an ``RTCPeerConnection``.
    """

    def acquire_local_media(self, kind: CallKind) -> CallMediaHandle | None:
        """Acquire local capture devices for a call of ``kind``.

        Returns an opaque :class:`CallMediaHandle` when capture is granted, or
        ``None`` when access is denied. Implementations MAY raise instead of
        returning ``None``; the engine treats either outcome as a denial and
        takes the failure path (Requirement 9.7).
        """
        ...

    def create_offer(self) -> SDP:
        """Create the local SDP **offer** for the acquired media (caller side)."""
        ...

    def create_answer(self) -> SDP:
        """Create the local SDP **answer** (callee side, after ``set_remote``)."""
        ...

    def set_remote(self, sdp: SDP) -> None:
        """Apply a remote session description (the peer's offer or answer)."""
        ...

    def add_ice(self, candidate: IceCandidate) -> None:
        """Add a remote ICE candidate received from the peer."""
        ...

    def toggle_mic(self, on: bool) -> None:
        """Enable (``on=True``) or mute (``on=False``) the transmitted audio track."""
        ...

    def toggle_camera(self, on: bool) -> None:
        """Enable (``on=True``) or stop (``on=False``) the transmitted video track."""
        ...

    def release(self) -> None:
        """Release all acquired media tracks / tear down the peer connection.

        Must be safe to call even when nothing was acquired and safe to call
        more than once (idempotent): the engine releases on the failure path
        (Requirement 9.7) and when a call ends.
        """
        ...


class CallEngine:
    """Drives the call state machine, WebRTC signaling, and media controls.

    The engine keeps a registry of the calls it knows about (keyed by id) so the
    inbound-signal handler can resolve the call an event targets, and it tracks
    which calls hold the remote offer awaiting an answer. The single injected
    :class:`CallMediaController` models the local media / peer connection for the
    active 1:1 session.

    Args:
        signaling: The Backend Integration Layer signaling contract used to
            relay SDP offers/answers and ICE candidates. The engine registers an
            inbound handler on construction (see :meth:`dispose`).
        media: The injected local-media / peer-connection controller.
        id_factory: Factory producing fresh call ids for locally started calls.
            Defaults to uuid4 hex; injectable for deterministic tests.
    """

    def __init__(
        self,
        signaling: SignalingAdapter,
        media: CallMediaController,
        *,
        id_factory: Callable[[], str] = _default_id_factory,
    ) -> None:
        self._signaling = signaling
        self._media = media
        self._id_factory = id_factory

        # Registry of known calls by id (inbound-signal resolution target).
        self._calls: dict[Id, Call] = {}
        # Remote offers awaiting an answer, keyed by call id (callee side).
        self._pending_offers: dict[Id, SDP] = {}

        # Route inbound signaling events (answers, ICE, offers) to this engine.
        self._subscription: Subscription = self._signaling.on_signal(self._handle_signal)

    # ------------------------------------------------------------------
    # Registry access
    # ------------------------------------------------------------------

    def get(self, call_id: Id) -> Call | None:
        """Return the registered call with ``call_id``, or ``None``."""
        return self._calls.get(call_id)

    def register(self, call: Call) -> None:
        """Add (or refresh) a call in the registry keyed by its id."""
        self._calls[call.id] = call

    # ------------------------------------------------------------------
    # Caller side (Requirement 9.1)
    # ------------------------------------------------------------------

    def start_call(self, peer: User, kind: CallKind) -> Call:
        """Start an outgoing call: acquire media, then offer (Requirement 9.1).

        Acquires local media for ``kind`` first. **Only if** the media is
        acquired does the engine drive ``START`` (``Idle -> Connecting``), create
        an SDP offer, and send it through the signaling contract. If local media
        access is denied, or the offer cannot be relayed (the signaling send
        fails -- e.g. an unreachable relay), the call takes the failure path:
        its state is set to ``Failed`` and any acquired media is released
        (Requirement 9.7).

        Args:
            peer: The user being called.
            kind: Voice or video.

        Returns:
            The :class:`Call`, in ``Connecting`` once the offer has been sent, or
            in ``Failed`` if media was denied or the offer could not be relayed.
        """
        call = Call(id=self._id_factory(), peer=peer, kind=kind)
        self.register(call)

        if not self._try_acquire(call, kind):
            # Req 9.7: local media access denied -> Failed + release.
            self._fail(call)
            return call

        # Req 9.1: media acquired -> drive START and offer.
        call_transition(call, CallEvent.START)  # Idle -> Connecting
        offer = self._media.create_offer()
        result = self._signaling.send_offer(call.id, offer)
        if is_err(result):
            # Req 9.7: relay/signaling unreachable -> Failed + release.
            logger.warning("call %r: failed to send offer: %r", call.id, result.error)
            self._fail(call)
            return call

        return call

    # ------------------------------------------------------------------
    # Callee side (Requirements 9.2, 9.3)
    # ------------------------------------------------------------------

    def receive_offer(
        self, peer: User, kind: CallKind, call_id: Id, offer: SDP
    ) -> Call:
        """Handle an incoming call offer: create the call and ring it.

        Creates and registers a :class:`Call` for the incoming offer, stores the
        remote offer to apply when the local user accepts, and drives
        ``INCOMING`` (``Idle -> Ringing``) (Requirement 9.2). The peer and kind
        are resolved from the incoming-call invitation by the caller of this
        method (they are not carried on the lower-level signaling wire type).

        Args:
            peer: The user who initiated the call.
            kind: Voice or video, as advertised by the invitation.
            call_id: The id assigned to the call by the originator.
            offer: The remote SDP offer to answer on accept.

        Returns:
            The newly registered, now-``Ringing`` :class:`Call`.
        """
        call = Call(id=call_id, peer=peer, kind=kind)
        self.register(call)
        self._apply_incoming_offer(call, offer)
        return call

    def accept_call(self, call: Call) -> Call:
        """Accept a ringing call: answer it (Requirement 9.3).

        Acquires local media for the call kind, applies the stored remote offer,
        drives ``ACCEPT`` (``Ringing -> Connecting``), and creates + sends an SDP
        answer through the signaling contract. If media access is denied or the
        answer cannot be relayed, the call takes the failure path: ``Failed`` +
        release (Requirement 9.7).

        Args:
            call: The ringing call being accepted.

        Returns:
            The call, in ``Connecting`` once the answer has been sent, or in
            ``Failed`` on the failure path.
        """
        if not self._try_acquire(call, call.kind):
            # Req 9.7: local media access denied -> Failed + release.
            self._fail(call)
            return call

        remote_offer = self._pending_offers.get(call.id)
        if remote_offer is not None:
            self._media.set_remote(remote_offer)

        # Req 9.3: drive ACCEPT and answer.
        call_transition(call, CallEvent.ACCEPT)  # Ringing -> Connecting
        answer = self._media.create_answer()
        result = self._signaling.send_answer(call.id, answer)
        if is_err(result):
            # Req 9.7: relay/signaling unreachable -> Failed + release.
            logger.warning("call %r: failed to send answer: %r", call.id, result.error)
            self._fail(call)
            return call

        self._pending_offers.pop(call.id, None)
        return call

    def reject_call(self, call: Call) -> Call:
        """Reject a ringing call, driving ``REJECT`` (``Ringing -> Ended``).

        Releases any acquired media and forgets the pending offer.
        """
        call_transition(call, CallEvent.REJECT)
        self._teardown(call)
        return call

    # ------------------------------------------------------------------
    # ICE exchange (Requirements 9.1/9.3 lifecycle, 9.7 failure)
    # ------------------------------------------------------------------

    def send_local_ice_candidate(self, call: Call, candidate: IceCandidate) -> Call:
        """Transmit a locally gathered ICE candidate through the signaling contract.

        If the candidate cannot be relayed (the signaling send fails -- e.g. an
        unreachable relay/TURN server), the call takes the failure path:
        ``Failed`` + release (Requirement 9.7).
        """
        result = self._signaling.send_ice_candidate(call.id, candidate)
        if is_err(result):
            logger.warning(
                "call %r: failed to send ICE candidate: %r", call.id, result.error
            )
            self._fail(call)
        return call

    def mark_ice_connected(self, call: Call) -> Call:
        """Drive ``ICE_CONNECTED`` (``Connecting -> Active``) once ICE connects."""
        call_transition(call, CallEvent.ICE_CONNECTED)
        return call

    def mark_ice_failed(self, call: Call) -> Call:
        """Handle ICE negotiation failure: ``Failed`` + release (Requirement 9.7)."""
        logger.warning("call %r: ICE negotiation failed", call.id)
        self._fail(call)
        return call

    # ------------------------------------------------------------------
    # Media controls (Requirement 9.6)
    # ------------------------------------------------------------------

    def toggle_microphone(self, call: Call) -> Call:
        """Toggle the microphone during an active call (Requirement 9.6).

        Flips ``call.muted`` **and** the transmitted audio track via the media
        controller. Only applies while the call is ``Active``; otherwise the
        call is returned unchanged.
        """
        if call.state is not CallState.ACTIVE:
            return call
        new_muted = not call.muted
        # Update the transmitted track: muted => audio off.
        self._media.toggle_mic(not new_muted)
        call.muted = new_muted
        return call

    def toggle_camera(self, call: Call) -> Call:
        """Toggle the camera during an active call (Requirement 9.6).

        Flips ``call.camera_on`` **and** the transmitted video track via the
        media controller. Only applies while the call is ``Active``; otherwise
        the call is returned unchanged.
        """
        if call.state is not CallState.ACTIVE:
            return call
        new_camera_on = not call.camera_on
        self._media.toggle_camera(new_camera_on)
        call.camera_on = new_camera_on
        return call

    # ------------------------------------------------------------------
    # Call termination
    # ------------------------------------------------------------------

    def hangup(self, call: Call) -> Call:
        """Hang up an active call, driving ``HANGUP`` (``Active -> Ended``).

        Releases the acquired media tracks once the call has ended.
        """
        call_transition(call, CallEvent.HANGUP)
        self._teardown(call)
        return call

    def dispose(self) -> None:
        """Detach the inbound-signal handler. Safe to call more than once."""
        self._subscription.unsubscribe()

    # ------------------------------------------------------------------
    # Inbound signaling (wired to SignalingAdapter.on_signal)
    # ------------------------------------------------------------------

    def _handle_signal(self, event: SignalEvent) -> None:
        """Dispatch an inbound signaling event to the call it targets.

        * ``OFFER`` -- for a call already registered (e.g. a pre-seeded incoming
          call shell), store the remote offer and drive ``INCOMING -> Ringing``
          (Requirement 9.2).
        * ``ANSWER`` -- apply the remote answer to the media controller (caller
          side, after the callee accepts).
        * ``ICE_CANDIDATE`` -- add the remote ICE candidate to the media
          controller.

        Events for an unknown call id, or malformed events missing their
        payload, are logged and ignored so domain state is left unchanged.
        """
        call = self._calls.get(event.call_id)
        if call is None:
            logger.warning(
                "ignoring signaling event: no registered call with id %r",
                event.call_id,
            )
            return

        if event.kind is SignalKind.OFFER:
            if event.sdp is None:
                logger.warning("ignoring OFFER for %r: missing sdp", call.id)
                return
            self._apply_incoming_offer(call, event.sdp)
        elif event.kind is SignalKind.ANSWER:
            if event.sdp is None:
                logger.warning("ignoring ANSWER for %r: missing sdp", call.id)
                return
            self._media.set_remote(event.sdp)
        elif event.kind is SignalKind.ICE_CANDIDATE:
            if event.candidate is None:
                logger.warning("ignoring ICE_CANDIDATE for %r: missing candidate", call.id)
                return
            self._media.add_ice(event.candidate)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _apply_incoming_offer(self, call: Call, offer: SDP) -> None:
        """Store the remote offer and ring the call (Requirement 9.2)."""
        self._pending_offers[call.id] = offer
        call_transition(call, CallEvent.INCOMING)  # Idle -> Ringing

    def _try_acquire(self, call: Call, kind: CallKind) -> bool:
        """Attempt to acquire local media; return whether it was granted.

        Treats both a ``None`` return and a raised exception as a denial
        (Requirement 9.7), so the caller can take the failure path uniformly.
        """
        try:
            handle = self._media.acquire_local_media(kind)
        except Exception:  # noqa: BLE001 - any capture failure is a denial (Req 9.7)
            logger.warning("call %r: local media acquisition raised", call.id, exc_info=True)
            return False
        if handle is None:
            logger.warning("call %r: local media access denied", call.id)
            return False
        return True

    def _fail(self, call: Call) -> None:
        """Set the call to ``Failed`` and release media (Requirement 9.7).

        Drives ``FAIL`` when it is defined for the current state (the
        ``Connecting --fail--> Failed`` edge of ``δ``); otherwise -- e.g. when
        media is denied before the call ever leaves ``Idle``, or denied while
        ``Ringing`` -- sets ``Failed`` directly, since ``δ`` defines no ``fail``
        edge from those states. Either way the acquired media tracks are
        released.
        """
        if is_defined_transition(call.state, CallEvent.FAIL):
            call_transition(call, CallEvent.FAIL)
        else:
            call.state = CallState.FAILED
        self._teardown(call)

    def _teardown(self, call: Call) -> None:
        """Release acquired media tracks and forget any pending offer.

        ``CallMediaController.release`` is idempotent and safe to call even when
        nothing was acquired, so this is the single place the failure path
        (Requirement 9.7) and normal termination both release media.
        """
        self._pending_offers.pop(call.id, None)
        self._media.release()
