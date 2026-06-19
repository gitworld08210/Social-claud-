"""Property-based + unit tests for the DM Controller send/lifecycle concerns.

Feature: twitter-clone-social-platform

These tests exercise :class:`twitter_clone.controllers.dm_controller.DmController`
against the deterministic in-memory :class:`tests.fakes.realtime.FakeRealtimeAdapter`.
They cover the optional property tasks 7.3-7.8:

* **Property 6** -- Valid send appends a pending message (task 7.3).
* **Property 7** -- Empty send rejection (task 7.4).
* **Property 4** -- Message status monotonicity (task 7.5).
* **Property 5** -- Optimistic reconciliation (task 7.6).
* **Property 8** -- Conversation ordering (task 7.7).
* **Property 12** -- No fabricated data (task 7.8).

Each property test's docstring is tagged
``Feature: twitter-clone-social-platform, Property N: <text>`` together with the
requirement clauses it validates, for traceability back to the design's 24
correctness properties.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests import strategies as ds
from tests.fakes.realtime import FakeRealtimeAdapter
from twitter_clone.bil.result import ErrorKind, Result
from twitter_clone.bil.types import Ack, OutboundEvent
from twitter_clone.controllers.dm_controller import (
    MESSAGE_SEND_EVENT,
    DmController,
    MessageDraft,
)
from twitter_clone.domain.enums import MessageStatus
from twitter_clone.domain.models import MediaRef, Message
from twitter_clone.domain.validation import (
    MessageStatusTransitionError,
    can_advance_status,
)

# --- Helpers / shared fixtures --------------------------------------------

_CONVERSATION = "conv-1"

#: The strict linear lifecycle order (FAILED is a terminal branch off PENDING).
_LINEAR: tuple[MessageStatus, ...] = (
    MessageStatus.PENDING,
    MessageStatus.SENT,
    MessageStatus.DELIVERED,
    MessageStatus.READ,
)

#: Whitespace characters used to build "blank" (visually-empty) drafts.
_WHITESPACE = " \t\n\r\f\v"


def _sequential_id_factory() -> Callable[[], str]:
    """Return a deterministic, collision-free ``local_id`` factory.

    Each call yields ``local-0``, ``local-1``, ... so a test can assert that
    every optimistic send received a fresh, unique client-generated id.
    """
    counter = itertools.count()
    return lambda: f"local-{next(counter)}"


def _blank_texts() -> st.SearchStrategy[str | None]:
    """Generate "blank" message texts: ``None``, ``""`` or whitespace-only."""
    return st.one_of(st.none(), st.text(alphabet=_WHITESPACE, max_size=8))


def _sendable_drafts() -> st.SearchStrategy[MessageDraft]:
    """Generate *sendable* drafts: non-empty text OR at least one media.

    Smart generator -- every produced draft satisfies the controller's
    "text non-empty OR media non-empty" send rule (Requirement 6.1), so the
    filter never discards a large fraction of examples.
    """
    non_empty_text = st.text(min_size=1, max_size=200).filter(lambda t: t.strip() != "")
    text_drafts = st.builds(
        MessageDraft,
        text=non_empty_text,
        media=st.lists(ds.media_refs(), max_size=4),
    )
    media_drafts = st.builds(
        MessageDraft,
        text=st.one_of(st.none(), st.text(alphabet=_WHITESPACE, max_size=4)),
        media=st.lists(ds.media_refs(), min_size=1, max_size=4),
    )
    return st.one_of(text_drafts, media_drafts)


def _pending_payload(conversation_id: str, local_id: str) -> dict[str, object]:
    """Build a ``message.new`` payload for a still-Pending optimistic message.

    Feeding this through :meth:`DmController.receive` is a public-API way to seed
    a PENDING message into the store so :meth:`DmController.reconcile` can be
    exercised on the Pending -> Sent content-replacement path.
    """
    return {
        "local_id": local_id,
        "conversation_id": conversation_id,
        "sender_id": "peer",
        "status": "pending",
        "id": None,
        "text": "optimistic",
        "media": [],
        "created_at": 0,
    }


def _assert_monotonic_chain(chain: list[MessageStatus]) -> None:
    """Assert an accepted status chain respects the message lifecycle.

    Statuses on the linear order advance strictly forward (never regress, never
    self-loop); FAILED, if present, is reached only from PENDING and is terminal.
    """
    linear_positions = [_LINEAR.index(status) for status in chain if status in _LINEAR]
    assert all(
        earlier < later
        for earlier, later in zip(linear_positions, linear_positions[1:], strict=False)
    )
    if MessageStatus.FAILED in chain:
        failed_index = chain.index(MessageStatus.FAILED)
        assert failed_index > 0
        assert chain[failed_index - 1] is MessageStatus.PENDING
        assert failed_index == len(chain) - 1


class _AppendSnapshotAdapter(FakeRealtimeAdapter):
    """Fake adapter that snapshots the controller's store at each ``send`` call.

    Optimistic send appends a PENDING message and *then* reconciles it against
    the ack synchronously, so the post-send public state is already SENT. This
    spy captures the conversation exactly at the moment ``send`` is invoked --
    i.e. after the optimistic append but before reconciliation -- letting a test
    observe the message in its Pending, no-server-id state (Requirement 6.1).
    """

    def __init__(self) -> None:
        super().__init__()
        self.controller: DmController | None = None
        # Per send() call: list of (local_id, status, server_id) snapshots.
        self.append_snapshots: list[list[tuple[str, MessageStatus, str | None]]] = []

    def send(self, event: OutboundEvent) -> Result[Ack]:
        controller = self.controller
        if controller is not None and event.type == MESSAGE_SEND_EVENT:
            conversation_id = event.payload["conversation_id"]
            self.append_snapshots.append(
                [
                    (message.local_id, message.status, message.id)
                    for message in controller.messages(conversation_id)
                ]
            )
        return super().send(event)


# --- Property 6 (task 7.3): Valid send appends a pending message -----------


class TestValidSendAppendsPending:
    """Feature: twitter-clone-social-platform, Property 6.

    Validates: Requirements 6.1.
    """

    @given(draft=_sendable_drafts())
    def test_valid_send_appends_exactly_one_pending_message(self, draft: MessageDraft) -> None:
        """Feature: twitter-clone-social-platform, Property 6: Valid send appends
        a pending message -- a non-empty draft (text non-empty OR media non-empty)
        appends exactly one PENDING message with a fresh local_id.

        Validates: Requirements 6.1
        """
        adapter = _AppendSnapshotAdapter()
        controller = DmController(
            adapter, current_user_id="me", id_factory=_sequential_id_factory()
        )
        adapter.controller = controller

        message = controller.send_message(_CONVERSATION, draft)

        assert message is not None
        # Exactly one snapshot was taken, and at append-time the conversation
        # held exactly one message -- the optimistic PENDING message.
        assert len(adapter.append_snapshots) == 1
        snapshot = adapter.append_snapshots[0]
        assert len(snapshot) == 1
        snap_local_id, snap_status, snap_server_id = snapshot[0]
        assert snap_status is MessageStatus.PENDING
        assert snap_server_id is None  # no server id while still optimistic
        assert snap_local_id == message.local_id  # fresh client-generated local id
        # The appended message mirrors the draft content and the current user.
        assert message.sender_id == "me"
        assert message.conversation_id == _CONVERSATION
        assert message.text == draft.text
        assert message.media == list(draft.media)

    def test_each_send_uses_a_fresh_local_id(self) -> None:
        """Successive optimistic sends each receive a distinct fresh local_id.

        Validates: Requirements 6.1
        """
        adapter = FakeRealtimeAdapter()
        controller = DmController(adapter, id_factory=_sequential_id_factory())

        local_ids = []
        for index in range(5):
            message = controller.send_message(_CONVERSATION, MessageDraft(text=f"m{index}"))
            assert message is not None
            local_ids.append(message.local_id)

        assert len(set(local_ids)) == 5


# --- Property 7 (task 7.4): Empty send rejection ---------------------------


class TestEmptySendRejection:
    """Feature: twitter-clone-social-platform, Property 7.

    Validates: Requirements 6.2.
    """

    @given(text=_blank_texts())
    def test_empty_draft_is_rejected_and_state_unchanged(self, text: str | None) -> None:
        """Feature: twitter-clone-social-platform, Property 7: Empty send
        rejection -- an empty draft (whitespace-only text, no media) is rejected
        (returns None) and the conversation state is unchanged.

        Validates: Requirements 6.2
        """
        adapter = FakeRealtimeAdapter()
        controller = DmController(adapter)

        result = controller.send_message(_CONVERSATION, MessageDraft(text=text, media=[]))

        assert result is None
        assert controller.messages(_CONVERSATION) == []
        # Nothing was emitted to the backend on a rejected send.
        assert adapter.sent_events == []

    @given(text=_blank_texts())
    def test_empty_send_preserves_existing_conversation(self, text: str | None) -> None:
        """A rejected empty send leaves a pre-existing conversation untouched.

        Validates: Requirements 6.2
        """
        adapter = FakeRealtimeAdapter()
        controller = DmController(adapter)

        first = controller.send_message(_CONVERSATION, MessageDraft(text="hello"))
        assert first is not None
        before = controller.messages(_CONVERSATION)
        sent_before = len(adapter.sent_events)

        result = controller.send_message(_CONVERSATION, MessageDraft(text=text, media=[]))

        assert result is None
        after = controller.messages(_CONVERSATION)
        assert after == before
        assert [message.local_id for message in after] == [first.local_id]
        assert len(adapter.sent_events) == sent_before


# --- Property 4 (task 7.5): Message status monotonicity --------------------


class TestMessageStatusMonotonicity:
    """Feature: twitter-clone-social-platform, Property 4.

    Validates: Requirements 6.5, 6.6, 7.3.
    """

    @given(targets=st.lists(ds.message_statuses(), max_size=12))
    def test_advance_status_never_regresses(self, targets: list[MessageStatus]) -> None:
        """Feature: twitter-clone-social-platform, Property 4: Message status
        monotonicity -- over random transition sequences, advance_status respects
        PENDING -> SENT -> DELIVERED -> READ and never regresses; FAILED only from
        PENDING; illegal transitions are rejected and leave the status unchanged.

        Validates: Requirements 6.5, 6.6
        """
        controller = DmController(FakeRealtimeAdapter())
        message = Message(local_id="l1", conversation_id=_CONVERSATION, sender_id="me")
        assert message.status is MessageStatus.PENDING

        accepted = [MessageStatus.PENDING]
        for target in targets:
            current = message.status
            if can_advance_status(current, target):
                controller.advance_status(message, target)
                assert message.status is target
                accepted.append(target)
            else:
                with pytest.raises(MessageStatusTransitionError):
                    controller.advance_status(message, target)
                # Illegal transition rejected -- status preserved.
                assert message.status is current

        _assert_monotonic_chain(accepted)

    @given(targets=st.lists(ds.message_statuses(), max_size=10))
    def test_receipts_advance_status_monotonically(self, targets: list[MessageStatus]) -> None:
        """Feature: twitter-clone-social-platform, Property 4: Message status
        monotonicity -- realtime receipts routed through update_status advance an
        acknowledged message only along the legal lifecycle; a regressive/illegal
        receipt is tolerated and leaves the status unchanged.

        Validates: Requirements 6.6, 7.3
        """
        adapter = FakeRealtimeAdapter()
        adapter.seed_ack(Ack(server_id="srv-1", ts=1))
        controller = DmController(adapter)

        message = controller.send_message(_CONVERSATION, MessageDraft(text="hi"))
        assert message is not None
        assert message.status is MessageStatus.SENT

        seen = [MessageStatus.SENT]
        for target in targets:
            current = message.status
            controller.update_status(
                {"id": "srv-1", "conversation_id": _CONVERSATION, "status": target.value}
            )
            updated = message.status
            if updated is not current:
                # The only way the status changed is a legal forward advance.
                assert can_advance_status(current, updated)
                assert updated is target
                seen.append(updated)
            else:
                # A receipt that did not change the status must have been illegal.
                assert not can_advance_status(current, target)

        _assert_monotonic_chain(seen)


# --- Property 5 (task 7.6): Optimistic reconciliation ----------------------


class TestOptimisticReconciliation:
    """Feature: twitter-clone-social-platform, Property 5.

    Validates: Requirements 6.3, 6.4.
    """

    @given(draft=_sendable_drafts(), server_id=ds.ids(), ts=ds.timestamps())
    def test_ack_reconciles_to_single_sent_message(
        self, draft: MessageDraft, server_id: str, ts: int
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 5: Optimistic
        reconciliation -- after an Ok ack, exactly one rendered message exists for
        the server id with no surviving duplicate of the local id, in status SENT.

        Validates: Requirements 6.3, 6.4
        """
        adapter = FakeRealtimeAdapter()
        adapter.seed_ack(Ack(server_id=server_id, ts=ts))
        controller = DmController(adapter, current_user_id="me")

        message = controller.send_message(_CONVERSATION, draft)

        assert message is not None
        rendered = controller.messages(_CONVERSATION)
        assert len(rendered) == 1
        assert rendered[0] is message
        # Server identity applied, status advanced to SENT, server timestamp kept.
        assert message.id == server_id
        assert message.status is MessageStatus.SENT
        assert message.created_at == ts
        # Exactly one rendered message for the local id and for the server id.
        assert sum(1 for m in rendered if m.local_id == message.local_id) == 1
        assert sum(1 for m in rendered if m.id == server_id) == 1

    def test_reconcile_replaces_pending_content_in_same_slot(self) -> None:
        """reconcile() swaps a Pending optimistic message's content for the
        backend content in the same slot, advancing to SENT with no duplicate.

        Validates: Requirements 6.3, 6.4
        """
        adapter = FakeRealtimeAdapter()
        controller = DmController(adapter)
        local_id = "opt-1"
        controller.receive(_pending_payload(_CONVERSATION, local_id))

        backend_media = MediaRef(url="https://cdn.example.com/x/y", mime_type="image/png")
        server_message = Message(
            local_id=local_id,
            conversation_id=_CONVERSATION,
            sender_id="peer",
            id="srv-9",
            text="from-backend",
            media=[backend_media],
            created_at=777,
        )

        assert controller.reconcile(_CONVERSATION, local_id, server_message) is True

        rendered = controller.messages(_CONVERSATION)
        assert len(rendered) == 1  # same slot, no duplicate
        slot = rendered[0]
        assert slot.local_id == local_id
        assert slot.id == "srv-9"
        assert slot.status is MessageStatus.SENT
        assert slot.text == "from-backend"
        assert slot.media == [backend_media]
        assert slot.created_at == 777


# --- Property 8 (task 7.7): Conversation ordering --------------------------


class TestConversationOrdering:
    """Feature: twitter-clone-social-platform, Property 8.

    Validates: Requirements 7.6.
    """

    @given(created_ats=st.lists(ds.timestamps(), min_size=1, max_size=20))
    def test_messages_ordered_by_created_at_stably(self, created_ats: list[int]) -> None:
        """Feature: twitter-clone-social-platform, Property 8: Conversation
        ordering -- ordered_messages sorts by created_at and is stable for equal
        timestamps (ties keep insertion order).

        Validates: Requirements 7.6
        """
        adapter = FakeRealtimeAdapter()
        controller = DmController(adapter)

        inserted: list[tuple[str, int]] = []
        for index, ts in enumerate(created_ats):
            local_id = f"local-{index}"
            controller.receive(
                {
                    "local_id": local_id,
                    "conversation_id": _CONVERSATION,
                    "sender_id": "peer",
                    "status": "sent",
                    "id": f"srv-{index}",
                    "text": None,
                    "media": [],
                    "created_at": ts,
                }
            )
            inserted.append((local_id, ts))

        ordered = controller.ordered_messages(_CONVERSATION)

        assert [message.created_at for message in ordered] == sorted(created_ats)
        # Stable: Python's sorted preserves insertion order for equal keys, so the
        # controller's stable sort must match a stable sort of the insertions.
        expected_local_ids = [lid for lid, _ in sorted(inserted, key=lambda pair: pair[1])]
        assert [message.local_id for message in ordered] == expected_local_ids

    def test_ordering_uses_server_timestamp_once_acknowledged(self) -> None:
        """Acknowledged messages order by their authoritative server timestamp,
        not their insertion order.

        Validates: Requirements 7.6
        """
        adapter = FakeRealtimeAdapter()
        # The first send is acked with a *later* server ts than the second.
        adapter.seed_ack(Ack(server_id="s1", ts=200), Ack(server_id="s2", ts=100))
        controller = DmController(adapter)

        first = controller.send_message(_CONVERSATION, MessageDraft(text="first"))
        second = controller.send_message(_CONVERSATION, MessageDraft(text="second"))
        assert first is not None
        assert second is not None

        ordered = controller.ordered_messages(_CONVERSATION)
        assert [message.local_id for message in ordered] == [second.local_id, first.local_id]
        assert [message.created_at for message in ordered] == [100, 200]


# --- Property 12 (task 7.8): No fabricated data ----------------------------


class TestNoFabricatedData:
    """Feature: twitter-clone-social-platform, Property 12.

    Validates: Requirements 3.1, 3.2, 3.3, 13.1.
    """

    @given(
        drafts=st.lists(_sendable_drafts(), min_size=1, max_size=8),
        outcomes=st.lists(st.booleans(), min_size=1, max_size=8),
    )
    def test_backend_confirmed_messages_carry_a_server_id(
        self, drafts: list[MessageDraft], outcomes: list[bool]
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 12: No fabricated data
        -- a rendered message is either a local optimistic message (Pending or
        Failed) or a backend-confirmed message; any message in a backend-confirmed
        status (Sent/Delivered/Read) carries a real server id, never fabricated.

        Validates: Requirements 3.1, 3.2
        """
        adapter = FakeRealtimeAdapter()
        for index, ok in enumerate(outcomes):
            if ok:
                adapter.seed_ack(Ack(server_id=f"srv-{index}", ts=index))
            else:
                adapter.fail_send(ErrorKind.NETWORK, "send failed")
        controller = DmController(adapter)

        for index in range(min(len(drafts), len(outcomes))):
            controller.send_message(_CONVERSATION, drafts[index])

        for message in controller.messages(_CONVERSATION):
            if message.status in (
                MessageStatus.SENT,
                MessageStatus.DELIVERED,
                MessageStatus.READ,
            ):
                # Backend-confirmed -> must carry a backend-sourced server id.
                assert message.id is not None
            else:
                # Otherwise it is a purely local optimistic message.
                assert message.status in (MessageStatus.PENDING, MessageStatus.FAILED)
                assert message.id is None

    def test_acknowledged_optimistic_replaced_by_backend_content(self) -> None:
        """An acknowledged optimistic message is replaced by backend content in
        the same slot (no duplicate), and its media resolves to the backend ref.

        Validates: Requirements 3.3, 13.1
        """
        adapter = FakeRealtimeAdapter()
        controller = DmController(adapter)
        local_id = "opt-1"
        controller.receive(_pending_payload(_CONVERSATION, local_id))

        pending = controller.messages(_CONVERSATION)[0]
        assert pending.status is MessageStatus.PENDING
        assert pending.id is None  # optimistic, no fabricated server identity

        backend_media = MediaRef(url="https://cdn.example.com/a/b", mime_type="video/mp4")
        server_message = Message(
            local_id=local_id,
            conversation_id=_CONVERSATION,
            sender_id="peer",
            id="srv-42",
            text="authoritative",
            media=[backend_media],
            created_at=1234,
        )

        assert controller.reconcile(_CONVERSATION, local_id, server_message) is True

        rendered = controller.messages(_CONVERSATION)
        assert len(rendered) == 1
        slot = rendered[0]
        assert slot.id == "srv-42"
        assert slot.text == "authoritative"
        assert slot.media == [backend_media]  # backend/CDN-resolved media ref
        assert slot.status is MessageStatus.SENT

    def test_failed_replacement_keeps_optimistic_content_visible(self) -> None:
        """If backend content cannot be applied (no authoritative server id), the
        optimistic content stays visible and unchanged for a later retry.

        Validates: Requirements 3.3
        """
        adapter = FakeRealtimeAdapter()
        controller = DmController(adapter)
        local_id = "opt-1"
        controller.receive(_pending_payload(_CONVERSATION, local_id))

        # An authoritative message must carry a non-empty server id; an empty id
        # makes the replacement fail atomically.
        bad_server_message = Message(
            local_id=local_id,
            conversation_id=_CONVERSATION,
            sender_id="peer",
            id="",
            text="should-not-apply",
        )

        assert controller.reconcile(_CONVERSATION, local_id, bad_server_message) is False

        slot = controller.messages(_CONVERSATION)[0]
        assert slot.id is None
        assert slot.text == "optimistic"
        assert slot.status is MessageStatus.PENDING
