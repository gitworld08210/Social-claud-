"""DM Controller -- optimistic send and message status lifecycle.

This module implements the *send* and *status-lifecycle* concerns of the DM
Controller (design Component 4, algorithm ``sendMessage``). It covers:

* **Valid send** (Requirement 6.1): a draft whose text is non-empty OR whose
  media set is non-empty appends exactly one :class:`Message` bearing a fresh,
  client-generated ``local_id`` in :data:`MessageStatus.PENDING` to the
  conversation.
* **Empty-send rejection** (Requirement 6.2): a draft whose text is empty
  (including whitespace-only) AND whose media set is empty is rejected and the
  conversation state is left unchanged.
* **Acknowledgement reconciliation** (Requirements 6.3, 6.4): on an ``Ok(ack)``
  from the realtime adapter the optimistic message's server ``id`` is set to
  ``ack.server_id`` and its status advances to :data:`MessageStatus.SENT`,
  keeping exactly one rendered message for the server id with no duplicate of
  the ``local_id`` (the same object is reconciled in place).
* **Send failure** (Requirement 6.5): on an ``Err`` the message status is set
  to :data:`MessageStatus.FAILED`.
* **Monotonic advancement** (Requirement 6.6): :meth:`DmController.advance_status`
  advances status only along ``PENDING -> SENT -> DELIVERED -> READ`` with
  ``FAILED`` reachable only from ``PENDING``, delegating the rule to
  :func:`twitter_clone.domain.validation.validate_message_transition`.

This module also implements the *display ordering* and *optimistic-content
replacement* concerns (task 7.2):

* **Conversation ordering** (Requirement 7.6): :meth:`DmController.ordered_messages`
  returns the conversation's messages sorted by creation timestamp, using the
  authoritative server timestamp once a message is acknowledged (an
  acknowledged message carries ``created_at = ack.ts``). Ordering is *stable*
  for equal timestamps -- ties keep their insertion (send/receive) order.
* **Optimistic content replacement** (Requirement 3.3): when a Pending
  optimistic message is acknowledged with authoritative backend content,
  :meth:`DmController.reconcile` swaps the optimistic content for the
  backend-supplied content *in the same rendered slot* (the same object is
  mutated in place), advancing ``PENDING -> SENT`` so no duplicate message is
  created.
* **Failed-replacement visibility** (Requirement 3.4): replacement is atomic --
  if the backend content cannot be applied (e.g. it lacks an authoritative
  server id, or the status transition is illegal), :meth:`reconcile` leaves the
  optimistic message untouched and still rendered, returning ``False`` so the
  caller can retry. The optimistic content is never dropped on a failed
  replacement.

This module also implements the *realtime receive* concerns (task 9.2). Each
handler takes the inbound event **payload** (a ``dict[str, Any]``) so it can be
registered directly on the Realtime Event Bus
(:data:`twitter_clone.realtime.event_bus.EventHandler`):

* **New-message receive** (Requirement 7.1): :meth:`DmController.receive`
  (aliased :meth:`DmController.on_message_new`) decodes the payload into a
  :class:`Message` and appends it to its conversation via the shared
  :meth:`_append` seam.
* **Delivery receipt** (Requirement 7.2): immediately after appending a received
  message, :meth:`receive` emits a ``message.receipt`` :class:`OutboundEvent`
  with status ``delivered`` for that message through the realtime adapter.
* **Receipt status update** (Requirement 7.3): :meth:`DmController.update_status`
  (aliased :meth:`DmController.on_message_receipt`) finds the referenced message
  by its server id and routes the status change through the single
  :meth:`advance_status` chokepoint. A stray, illegal, or regressive receipt is
  tolerated -- the :class:`MessageStatusTransitionError` is swallowed so a bad
  receipt never crashes the bus or corrupts state.
* **Presence** (Requirement 7.4): :meth:`DmController.on_presence` updates a
  participant-id -> presence-state map, queryable via
  :meth:`DmController.presence_of`.
* **Typing** (Requirement 7.5): :meth:`DmController.on_typing` maintains a
  conversation-id -> typing-participant-id set, queryable via
  :meth:`DmController.typing_in`.

All four handlers treat their payload as **untrusted** input at the realtime
boundary: a malformed payload is logged and ignored, leaving domain state
unchanged, rather than raising into the event bus.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Final
from uuid import uuid4

from twitter_clone.bil.adapters import RealtimeAdapter
from twitter_clone.bil.mapping import MappingError, decode_message
from twitter_clone.bil.result import Err, Ok
from twitter_clone.bil.types import OutboundEvent
from twitter_clone.domain.enums import MessageStatus
from twitter_clone.domain.models import Id, MediaRef, Message
from twitter_clone.domain.validation import (
    MessageStatusTransitionError,
    validate_message_transition,
)

logger: Final = logging.getLogger(__name__)

#: Outbound realtime event type used to emit an optimistic message send.
MESSAGE_SEND_EVENT: str = "message.send"

#: Outbound realtime event type used to emit a delivery/read receipt.
MESSAGE_RECEIPT_EVENT: str = "message.receipt"


def _opt_str(payload: dict[str, Any], key: str) -> str | None:
    """Return ``payload[key]`` if it is a string, else ``None`` (tolerant read)."""
    value = payload.get(key)
    return value if isinstance(value, str) else None


def _opt_bool(payload: dict[str, Any], key: str, default: bool) -> bool:
    """Return ``payload[key]`` if it is a bool, else ``default`` (tolerant read)."""
    value = payload.get(key)
    return value if isinstance(value, bool) else default


def _default_id_factory() -> str:
    """Return a fresh client-generated local identifier (uuid4 hex).

    Injectable via :class:`DmController` so tests can supply deterministic ids.
    """
    return uuid4().hex


@dataclass(frozen=True)
class MessageDraft:
    """A client-composed direct-message draft passed to :meth:`DmController.send_message`.

    A draft is *sendable* when its ``text`` is non-empty (ignoring surrounding
    whitespace) OR its ``media`` set is non-empty. Enforcement lives in the
    controller (Requirements 6.1, 6.2), not in this contract type.
    """

    text: str | None = None
    media: list[MediaRef] = field(default_factory=list)


def _is_blank(text: str | None) -> bool:
    """Return whether ``text`` is empty or whitespace-only (or ``None``)."""
    return text is None or text.strip() == ""


def _draft_is_sendable(draft: MessageDraft) -> bool:
    """Return whether ``draft`` has non-empty text OR a non-empty media set."""
    return not (_is_blank(draft.text) and len(draft.media) == 0)


class DmController:
    """Owns optimistic send and the message status lifecycle for conversations.

    The controller keeps, per conversation, the list of *rendered* messages
    (the conversation domain model itself carries only summary fields such as
    ``last_message`` and ``unread_count``, not the full thread). This store
    carries display ordering and optimistic-content replacement (task 7.2); a
    later task extends it with realtime receive handlers (9.2).

    Args:
        realtime_adapter: The Backend Integration Layer realtime contract used
            to emit ``message.send`` events. Injected so the production runtime
            binds a real adapter and tests bind a fake.
        current_user_id: Identifier stamped as the ``sender_id`` of locally
            composed messages.
        id_factory: Factory producing fresh client-generated ``local_id``
            values. Defaults to uuid4 hex; injectable so tests can control ids.
    """

    def __init__(
        self,
        realtime_adapter: RealtimeAdapter,
        *,
        current_user_id: Id = "me",
        id_factory: Callable[[], str] = _default_id_factory,
    ) -> None:
        self._realtime = realtime_adapter
        self._current_user_id = current_user_id
        self._id_factory = id_factory
        # conversation_id -> rendered messages (insertion order preserved).
        self._messages: dict[Id, list[Message]] = {}
        # participant id -> presence state (Requirement 7.4). The presence state
        # is the opaque backend-supplied indicator string (e.g. "online").
        self._presence: dict[Id, str] = {}
        # conversation_id -> set of participant ids currently typing
        # (Requirement 7.5).
        self._typing: dict[Id, set[Id]] = {}

    # -- Read access -------------------------------------------------------

    def messages(self, conversation_id: Id) -> list[Message]:
        """Return a snapshot of the rendered messages for a conversation.

        A copy is returned so callers cannot mutate the controller's internal
        list directly. The snapshot preserves *insertion* (send/receive) order;
        use :meth:`ordered_messages` for the timestamp-sorted display order
        (Requirement 7.6).
        """
        return list(self._messages.get(conversation_id, ()))

    def ordered_messages(self, conversation_id: Id) -> list[Message]:
        """Return the conversation's messages in display order (Requirement 7.6).

        Messages are sorted by their creation timestamp (``created_at``). A
        Pending optimistic message carries a client-side ``created_at`` until it
        is acknowledged, at which point :meth:`send_message` / :meth:`reconcile`
        stamp it with the authoritative server timestamp (``ack.ts``); the
        ordering therefore reflects the server timestamp once a message is
        acknowledged.

        The sort is *stable*: messages sharing an identical ``created_at`` keep
        their relative insertion (send/receive) order, so the display order is
        deterministic even when timestamps collide (e.g. several still-Pending
        messages with the same client-side timestamp).
        """
        # ``sorted`` is guaranteed stable, so equal-key elements retain their
        # original relative order -- exactly the tie-breaking rule we want.
        return sorted(
            self._messages.get(conversation_id, ()),
            key=lambda message: message.created_at,
        )

    def presence_of(self, user_id: Id) -> str | None:
        """Return the last-known presence state for a participant (Requirement 7.4).

        Returns the opaque backend-supplied presence indicator most recently
        applied by :meth:`on_presence`, or ``None`` if no presence event has
        been received for ``user_id`` yet.
        """
        return self._presence.get(user_id)

    def typing_in(self, conversation_id: Id) -> set[Id]:
        """Return the set of participants currently typing in a conversation.

        Implements the typing-indicator query for Requirement 7.5. A *copy* is
        returned so callers cannot mutate the controller's internal typing state.
        An empty set means nobody is currently shown as typing in that
        conversation.
        """
        return set(self._typing.get(conversation_id, ()))

    # -- Send + lifecycle --------------------------------------------------

    def send_message(self, conversation_id: Id, draft: MessageDraft) -> Message | None:
        """Optimistically send a draft and reconcile against the adapter ack.

        Mirrors the design ``sendMessage`` algorithm.

        Returns:
            The optimistic :class:`Message` (reconciled to ``SENT`` on success
            or set to ``FAILED`` on adapter error), or ``None`` if the draft was
            rejected as empty (Requirement 6.2), in which case the conversation
            state is left unchanged.
        """
        # Requirement 6.2: reject empty (incl. whitespace-only) text with no
        # media BEFORE touching any state, leaving the conversation unchanged.
        if not _draft_is_sendable(draft):
            return None

        # Requirement 6.1: append exactly one Pending message with a fresh,
        # client-generated local id.
        message = Message(
            local_id=self._id_factory(),
            conversation_id=conversation_id,
            sender_id=self._current_user_id,
            status=MessageStatus.PENDING,
            text=draft.text,
            media=list(draft.media),
        )
        self._append(conversation_id, message)

        # Emit the optimistic message through the realtime contract.
        event = OutboundEvent(
            type=MESSAGE_SEND_EVENT,
            payload={
                "local_id": message.local_id,
                "conversation_id": message.conversation_id,
                "text": message.text,
                "media": list(message.media),
            },
        )
        result = self._realtime.send(event)

        match result:
            case Ok(ack):
                # Requirements 6.3 & 6.4: reconcile the SAME optimistic object
                # in place -- set the server id and advance Pending -> Sent.
                # No new message is created, so exactly one rendered message
                # exists for the server id with no duplicate of the local id.
                message.id = ack.server_id
                message.created_at = ack.ts
                self.advance_status(message, MessageStatus.SENT)
            case Err(_):
                # Requirement 6.5: a send error sets the status to Failed.
                self.advance_status(message, MessageStatus.FAILED)

        return message

    def advance_status(self, message: Message, target: MessageStatus) -> None:
        """Advance a message's status, enforcing the monotonic lifecycle.

        Requirement 6.6: advancement is permitted only along
        ``PENDING -> SENT -> DELIVERED -> READ`` with ``FAILED`` reachable only
        from ``PENDING``. The rule is delegated to
        :func:`twitter_clone.domain.validation.validate_message_transition`,
        which raises
        :class:`~twitter_clone.domain.validation.MessageStatusTransitionError`
        on an illegal transition.

        This is the single chokepoint for status changes; realtime receipt
        handling (task 9.2) routes status updates through it as well.
        """
        validate_message_transition(message.status, target)
        message.status = target

    def reconcile(
        self,
        conversation_id: Id,
        local_id: Id,
        server_message: Message,
    ) -> bool:
        """Replace an optimistic message's content with backend-supplied content.

        Implements the optimistic-content replacement path (Requirement 3.3):
        when a Pending optimistic message is acknowledged, the authoritative
        backend ``server_message`` (carrying the server ``id``, the canonical
        ``text`` / ``media``, and the server ``created_at`` timestamp) is
        swapped into the *same rendered slot*. The optimistic ``Message`` object
        is mutated in place rather than appended, so exactly one rendered
        message survives for the server id with no duplicate of the local id
        (consistent with Requirements 6.3 / 6.4), and ordering picks up the
        server timestamp (Requirement 7.6).

        The replacement is *atomic* (Requirement 3.4): the backend content is
        validated and the status transition is checked *before* any field of
        the optimistic message is touched. If the replacement cannot be applied
        -- the target is missing, the backend content lacks an authoritative
        server id, or advancing the status would be illegal -- nothing is
        mutated and nothing is dropped: the optimistic message stays rendered
        with its original content and this method returns ``False`` so the
        caller may retry later.

        Args:
            conversation_id: The conversation owning the optimistic message.
            local_id: The client-generated id of the optimistic message to
                replace.
            server_message: The authoritative backend message whose content
                replaces the optimistic content.

        Returns:
            ``True`` if the optimistic content was replaced; ``False`` if the
            replacement could not be applied (in which case the optimistic
            message remains visible and unchanged, ready for a retry).
        """
        target = self._find_by_local_id(conversation_id, local_id)
        if target is None:
            # Requirement 3.4: nothing to replace -- there is no optimistic
            # content to drop, so report the replacement as not applied.
            return False

        # Requirement 3.4: validate the backend content BEFORE mutating, so a
        # rejected replacement leaves the optimistic message fully intact and
        # still rendered. Authoritative content must carry a non-empty server id.
        if not server_message.id:
            return False

        # Pre-check the status advance (PENDING -> SENT) without applying it, so
        # an illegal transition cannot leave the message half-updated. An
        # already-acknowledged message (e.g. SENT after an ack) keeps its
        # status; only a still-Pending message advances on content replacement.
        advance_to_sent = target.status == MessageStatus.PENDING
        if advance_to_sent:
            try:
                validate_message_transition(target.status, MessageStatus.SENT)
            except MessageStatusTransitionError:
                # Requirement 3.4: keep the optimistic content visible on a
                # failed replacement.
                return False

        # All checks passed -- apply the replacement in place (same slot, same
        # object), so no duplicate rendered message is produced.
        if advance_to_sent:
            target.status = MessageStatus.SENT
        target.id = server_message.id
        target.text = server_message.text
        target.media = list(server_message.media)
        target.created_at = server_message.created_at
        return True

    # -- Realtime receive handlers (task 9.2) ------------------------------

    def receive(self, payload: dict[str, Any]) -> None:
        """Handle a ``message.new`` event: append the message and acknowledge it.

        Registrable on the Realtime Event Bus (signature ``dict[str, Any]``).

        * Requirement 7.1: the inbound payload is decoded into a :class:`Message`
          (via :func:`twitter_clone.bil.mapping.decode_message`) and appended to
          its conversation through the shared :meth:`_append` seam -- the same
          store optimistic send builds, so received and sent messages render
          together and order by timestamp (Requirement 7.6).
        * Requirement 7.2: immediately after appending, a delivery receipt is
          sent back through the realtime adapter for the received message.

        The payload is untrusted: a malformed body is logged and ignored, leaving
        domain state unchanged (no message appended, no receipt sent).
        """
        try:
            message = decode_message(payload)
        except MappingError:
            logger.warning(
                "ignoring malformed message.new payload; leaving domain state unchanged"
            )
            return

        # Requirement 7.1: append the received message to its conversation.
        self._append(message.conversation_id, message)
        # Requirement 7.2: acknowledge receipt with a delivery receipt.
        self._send_delivery_receipt(message)

    def on_message_new(self, payload: dict[str, Any]) -> None:
        """Alias for :meth:`receive` matching the ``message.new`` event name."""
        self.receive(payload)

    def update_status(self, payload: dict[str, Any]) -> None:
        """Handle a ``message.receipt`` event: advance the message's status.

        Registrable on the Realtime Event Bus (signature ``dict[str, Any]``).

        Requirement 7.3: the referenced message (located by its server ``id``) has
        its status advanced toward the receipt's target status, routed through the
        single :meth:`advance_status` chokepoint so the monotonic lifecycle rule
        (Requirement 6.6) is enforced uniformly.

        The handler is deliberately *tolerant*: an unknown server id, an
        unparseable status, or a transition that would be illegal/regressive (a
        late or duplicate receipt) is swallowed -- the
        :class:`MessageStatusTransitionError` is caught so a stray receipt never
        crashes the bus or regresses state.
        """
        server_id = _opt_str(payload, "id")
        if server_id is None:
            logger.warning("ignoring message.receipt payload with no server id")
            return

        try:
            target = MessageStatus(payload.get("status"))
        except ValueError:
            logger.warning("ignoring message.receipt payload with unknown status")
            return

        conversation_id = _opt_str(payload, "conversation_id")
        message = self._locate_by_server_id(server_id, conversation_id)
        if message is None:
            # No matching rendered message -- nothing to update; stay inert.
            return

        try:
            self.advance_status(message, target)
        except MessageStatusTransitionError:
            # Requirement 7.3 (tolerance): a regressive/illegal receipt is
            # ignored rather than raised, leaving the message's status intact.
            logger.debug(
                "ignoring regressive/illegal receipt for %r: %s -> %s",
                server_id,
                message.status.name,
                target.name,
            )

    def on_message_receipt(self, payload: dict[str, Any]) -> None:
        """Alias for :meth:`update_status` matching the ``message.receipt`` name."""
        self.update_status(payload)

    def on_presence(self, payload: dict[str, Any]) -> None:
        """Handle a ``presence`` event: update a participant's presence indicator.

        Registrable on the Realtime Event Bus (signature ``dict[str, Any]``).

        Requirement 7.4: the presence state for the referenced participant
        (``user_id``) is updated to the supplied indicator (``state``), queryable
        via :meth:`presence_of`. A payload missing either field is logged and
        ignored.
        """
        user_id = _opt_str(payload, "user_id")
        state = _opt_str(payload, "state")
        if user_id is None or state is None:
            logger.warning("ignoring presence payload missing 'user_id' or 'state'")
            return
        self._presence[user_id] = state

    def on_typing(self, payload: dict[str, Any]) -> None:
        """Handle a ``typing`` event: toggle a participant's typing indicator.

        Registrable on the Realtime Event Bus (signature ``dict[str, Any]``).

        Requirement 7.5: the referenced participant (``user_id``) is shown as
        typing in the referenced conversation (``conversation_id``), queryable via
        :meth:`typing_in`. An optional ``typing`` boolean (default ``True``) lets a
        stop-typing event clear the indicator; clearing the last typer drops the
        conversation entry entirely. A payload missing either id is logged and
        ignored.
        """
        conversation_id = _opt_str(payload, "conversation_id")
        user_id = _opt_str(payload, "user_id")
        if conversation_id is None or user_id is None:
            logger.warning("ignoring typing payload missing 'conversation_id' or 'user_id'")
            return

        if _opt_bool(payload, "typing", True):
            self._typing.setdefault(conversation_id, set()).add(user_id)
        else:
            typers = self._typing.get(conversation_id)
            if typers is not None:
                typers.discard(user_id)
                if not typers:
                    del self._typing[conversation_id]

    def _send_delivery_receipt(self, message: Message) -> None:
        """Emit a ``delivered`` receipt for a received message (Requirement 7.2).

        The receipt references the message's server ``id`` when present (a
        backend-pushed message is already acknowledged), falling back to the
        ``local_id`` otherwise, so the backend can correlate the acknowledgement.
        The adapter result is intentionally not awaited/inspected here -- delivery
        acknowledgement is best-effort and does not gate local receive state.
        """
        receipt = OutboundEvent(
            type=MESSAGE_RECEIPT_EVENT,
            payload={
                "conversation_id": message.conversation_id,
                "id": message.id if message.id is not None else message.local_id,
                "status": MessageStatus.DELIVERED.value,
            },
        )
        self._realtime.send(receipt)

    def _locate_by_server_id(
        self, server_id: Id, conversation_id: Id | None
    ) -> Message | None:
        """Find a rendered message by server id, scoped to a conversation if known.

        When ``conversation_id`` is supplied the lookup is confined to that
        conversation; otherwise every conversation is scanned (a receipt may omit
        the conversation id).
        """
        if conversation_id is not None:
            return self._find_by_server_id(conversation_id, server_id)
        for known_conversation_id in self._messages:
            found = self._find_by_server_id(known_conversation_id, server_id)
            if found is not None:
                return found
        return None

    # -- Internal helpers (shared seam for task 9.2 realtime receive) ------

    def _append(self, conversation_id: Id, message: Message) -> None:
        """Append a message to a conversation's rendered list, creating it lazily.

        Shared by optimistic send and (later) the realtime new-message handler
        so both paths build the same store.
        """
        self._messages.setdefault(conversation_id, []).append(message)

    def _find_by_local_id(self, conversation_id: Id, local_id: Id) -> Message | None:
        """Return the message with ``local_id`` in a conversation, if present."""
        for message in self._messages.get(conversation_id, ()):
            if message.local_id == local_id:
                return message
        return None

    def _find_by_server_id(self, conversation_id: Id, server_id: Id) -> Message | None:
        """Return the message whose server ``id`` matches, if present."""
        for message in self._messages.get(conversation_id, ()):
            if message.id == server_id:
                return message
        return None
