"""Property-based tests for Reels playback focus and window management.

Covers the task 6.2 playback layer (:class:`ReelsPlaybackController`) against
test-only fakes:

* **Property 21 (task 6.3)** -- autoplay respects manual pause (Req 5.2).
* **Property 22 (task 6.4)** -- single active reel after a focus change (Req 5.3).
* **Property 23 (task 6.5)** -- repeat-on-completion of the focused, non-paused
  reel (Req 5.4).
* **Property 24 (task 6.6)** -- exactly the windowed reels retain live players;
  all others are released (Req 5.5).

The :class:`ReelPlayer` boundary is a :class:`typing.Protocol`, so these tests
inject a recording double (:class:`_FakeReelPlayer`) produced by a
:class:`_RecordingPlayerFactory`; each double records the order and counts of
``play`` / ``pause`` / ``seek_to_start`` / ``release`` calls so the behavioural
properties can be asserted directly. Reels are seeded into a
:class:`~tests.fakes.rest.FakeRestAdapter` as a single exhausted page and loaded
through :meth:`ReelsController.open`.

TEST-ONLY: never imported by production code (Requirement 3).
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from tests import strategies as ds
from tests.fakes.rest import FakeRestAdapter
from twitter_clone.bil.result import Result, ok
from twitter_clone.bil.types import ReelPage
from twitter_clone.controllers.reels_controller import (
    ReelsController,
    ReelsPlaybackController,
)
from twitter_clone.domain.models import Id, Reel

# ---------------------------------------------------------------------------
# Test-only recording player double + factory
# ---------------------------------------------------------------------------


class _FakeReelPlayer:
    """A recording :class:`ReelPlayer` double.

    Records the ordered sequence of method names in :attr:`calls` and exposes
    per-method counters so tests can assert both *that* and *in what order*
    playback operations happened.
    """

    def __init__(self, reel: Reel) -> None:
        self.reel = reel
        self.calls: list[str] = []
        self.play_count = 0
        self.pause_count = 0
        self.seek_count = 0
        self.release_count = 0

    def play(self) -> None:
        self.play_count += 1
        self.calls.append("play")

    def pause(self) -> None:
        self.pause_count += 1
        self.calls.append("pause")

    def seek_to_start(self) -> None:
        self.seek_count += 1
        self.calls.append("seek_to_start")

    def release(self) -> None:
        self.release_count += 1
        self.calls.append("release")


class _RecordingPlayerFactory:
    """A :data:`ReelPlayerFactory` producing :class:`_FakeReelPlayer` doubles.

    ``players`` maps a reel id to its *most recently created* live player (a reel
    re-entering the window after release gets a fresh player). ``all_players``
    keeps the full creation history so tests can inspect released players too.
    """

    def __init__(self) -> None:
        self.players: dict[Id, _FakeReelPlayer] = {}
        self.all_players: list[_FakeReelPlayer] = []

    def __call__(self, reel: Reel) -> _FakeReelPlayer:
        player = _FakeReelPlayer(reel)
        self.players[reel.id] = player
        self.all_players.append(player)
        return player


# ---------------------------------------------------------------------------
# Strategies + helpers
# ---------------------------------------------------------------------------


def _unique_reels(
    *, min_size: int = 1, max_size: int = 8
) -> st.SearchStrategy[list[Reel]]:
    """A list of reels with distinct ids (so focus indices map 1:1 to items)."""
    return st.lists(
        ds.reels(), min_size=min_size, max_size=max_size, unique_by=lambda r: r.id
    )


def _impression_ok(_reel_id: Id) -> Result[None]:
    """A no-op impression reporter returning a successful result."""
    return ok(None)


def _build(
    reels_list: list[Reel], *, window_radius: int = 1
) -> tuple[ReelsController, ReelsPlaybackController, _RecordingPlayerFactory]:
    """Seed a single exhausted reels page, load it, and wire the playback layer."""
    rest = FakeRestAdapter()
    rest.seed_reels(ReelPage(items=list(reels_list), next_cursor=None))
    controller = ReelsController(rest, _impression_ok)
    controller.open()
    factory = _RecordingPlayerFactory()
    pbc = ReelsPlaybackController(controller, factory, window_radius=window_radius)
    return controller, pbc, factory


def _expected_window_ids(items: list[Reel], focus: int, radius: int) -> set[Id]:
    """Ids of reels within the clamped active window ``focus +/- radius``."""
    lo = max(0, focus - radius)
    hi = min(len(items) - 1, focus + radius)
    return {items[i].id for i in range(lo, hi + 1)}


# ---------------------------------------------------------------------------
# Property 21 (task 6.3): autoplay respects manual pause
# ---------------------------------------------------------------------------


class TestReelAutoplayRespectsManualPause:
    """Feature: twitter-clone-social-platform, Property 21: Reel autoplay
    respects manual pause -- a focused reel autoplays iff the user has not
    manually paused it.

    Validates: Requirements 5.2
    """

    @given(reels_list=_unique_reels(), data=st.data())
    def test_focused_reel_autoplays_iff_not_manually_paused(
        self, reels_list: list[Reel], data: st.DataObject
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 21: Reel autoplay
        respects manual pause.

        Validates: Requirements 5.2
        """
        focus = data.draw(st.integers(min_value=0, max_value=len(reels_list) - 1))
        manually_paused = data.draw(st.booleans())

        controller, pbc, factory = _build(reels_list)
        focused_id = controller.items[focus].id

        if manually_paused:
            # Flag the reel as manually paused *before* it becomes focused.
            pbc.set_manual_pause(focused_id, True)

        pbc.set_focus(focus)

        focused_player = factory.players[focused_id]
        if manually_paused:
            # iff direction 1: manually paused => NOT played on focus.
            assert focused_player.play_count == 0
            assert pbc.playing_reel_id != focused_id
            assert pbc.playing_reel_id is None
        else:
            # iff direction 2: not paused => played, and it is the active reel.
            assert focused_player.play_count >= 1
            assert pbc.playing_reel_id == focused_id

    @given(reels_list=_unique_reels(), data=st.data())
    def test_clearing_manual_pause_on_focused_reel_resumes_autoplay(
        self, reels_list: list[Reel], data: st.DataObject
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 21: Reel autoplay
        respects manual pause -- clearing the flag on the focused reel resumes it.

        Validates: Requirements 5.2
        """
        focus = data.draw(st.integers(min_value=0, max_value=len(reels_list) - 1))
        controller, pbc, factory = _build(reels_list)
        focused_id = controller.items[focus].id

        pbc.set_manual_pause(focused_id, True)
        pbc.set_focus(focus)
        assert pbc.playing_reel_id is None  # paused => not playing

        pbc.set_manual_pause(focused_id, False)  # clear the flag on focused reel
        assert pbc.playing_reel_id == focused_id
        assert factory.players[focused_id].play_count >= 1


# ---------------------------------------------------------------------------
# Property 22 (task 6.4): single active reel
# ---------------------------------------------------------------------------


class TestSingleActiveReel:
    """Feature: twitter-clone-social-platform, Property 22: Single active reel --
    after any focus change the previously focused reel is paused and at most one
    reel is playing.

    Validates: Requirements 5.3
    """

    @given(reels_list=_unique_reels(min_size=2), data=st.data())
    def test_focus_change_pauses_previous_and_keeps_single_player(
        self, reels_list: list[Reel], data: st.DataObject
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 22: Single active reel.

        Validates: Requirements 5.3
        """
        n = len(reels_list)
        indices = data.draw(
            st.lists(st.integers(min_value=0, max_value=n - 1), min_size=1, max_size=8)
        )

        controller, pbc, factory = _build(reels_list)
        items = controller.items

        prev: int | None = None
        for idx in indices:
            if prev is not None and prev != idx:
                # The previously focused reel was playing; capture its live
                # player and assert this focus change pauses it.
                prev_player = factory.players[items[prev].id]
                pauses_before = prev_player.pause_count
                pbc.set_focus(idx)
                assert prev_player.pause_count > pauses_before
            else:
                pbc.set_focus(idx)

            # At most one reel plays, and it is exactly the focused reel.
            assert pbc.playing_reel_id == items[idx].id
            prev = idx


# ---------------------------------------------------------------------------
# Property 23 (task 6.5): repeat on completion
# ---------------------------------------------------------------------------


class TestReelRepeatOnCompletion:
    """Feature: twitter-clone-social-platform, Property 23: Reel repeat on
    completion -- a focused, non-manually-paused reel that reaches its end
    restarts playback from the beginning; a non-focused or manually-paused reel
    does not restart.

    Validates: Requirements 5.4
    """

    @given(reels_list=_unique_reels(), data=st.data())
    def test_focused_non_paused_reel_restarts_from_beginning(
        self, reels_list: list[Reel], data: st.DataObject
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 23: Reel repeat on
        completion -- restart is seek_to_start() then play().

        Validates: Requirements 5.4
        """
        focus = data.draw(st.integers(min_value=0, max_value=len(reels_list) - 1))
        use_complete = data.draw(st.booleans())

        controller, pbc, factory = _build(reels_list)
        focused_id = controller.items[focus].id
        pbc.set_focus(focus)
        player = factory.players[focused_id]

        seek_before = player.seek_count
        play_before = player.play_count

        if use_complete:
            pbc.on_playback_complete()  # forwards to the focused reel
        else:
            pbc.on_reel_ended(focused_id)

        # Restarted exactly once, rewinding before resuming.
        assert player.seek_count == seek_before + 1
        assert player.play_count == play_before + 1
        assert player.calls[-2:] == ["seek_to_start", "play"]
        assert pbc.playing_reel_id == focused_id

    @given(reels_list=_unique_reels(), data=st.data())
    def test_manually_paused_focused_reel_does_not_restart(
        self, reels_list: list[Reel], data: st.DataObject
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 23: Reel repeat on
        completion -- a manually-paused focused reel does NOT restart.

        Validates: Requirements 5.4
        """
        focus = data.draw(st.integers(min_value=0, max_value=len(reels_list) - 1))
        controller, pbc, factory = _build(reels_list)
        focused_id = controller.items[focus].id
        pbc.set_focus(focus)

        pbc.set_manual_pause(focused_id, True)
        player = factory.players[focused_id]
        seek_before = player.seek_count
        play_before = player.play_count

        pbc.on_reel_ended(focused_id)

        assert player.seek_count == seek_before  # no rewind
        assert player.play_count == play_before  # no resume

    @given(reels_list=_unique_reels(min_size=2), data=st.data())
    def test_non_focused_reel_does_not_restart(
        self, reels_list: list[Reel], data: st.DataObject
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 23: Reel repeat on
        completion -- completion of a non-focused reel does NOT restart anything.

        Validates: Requirements 5.4
        """
        n = len(reels_list)
        focus = data.draw(st.integers(min_value=0, max_value=n - 1))
        controller, pbc, factory = _build(reels_list, window_radius=1)
        items = controller.items
        pbc.set_focus(focus)

        neighbor = focus + 1 if focus + 1 < n else focus - 1
        neighbor_id = items[neighbor].id

        seeks_before = sum(p.seek_count for p in factory.all_players)
        plays_before = sum(p.play_count for p in factory.all_players)

        pbc.on_reel_ended(neighbor_id)

        # No reel was rewound or (re)played as a result.
        assert sum(p.seek_count for p in factory.all_players) == seeks_before
        assert sum(p.play_count for p in factory.all_players) == plays_before
        assert pbc.playing_reel_id == items[focus].id


# ---------------------------------------------------------------------------
# Property 24 (task 6.6): reel window management
# ---------------------------------------------------------------------------


class TestReelWindowManagement:
    """Feature: twitter-clone-social-platform, Property 24: Reel window
    management -- exactly the reels within the active window retain live players,
    and all others are released.

    Validates: Requirements 5.5
    """

    @given(reels_list=_unique_reels(), data=st.data())
    def test_live_players_equal_active_window(
        self, reels_list: list[Reel], data: st.DataObject
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 24: Reel window
        management -- live_player_ids equals the clamped focus +/- radius window.

        Validates: Requirements 5.5
        """
        n = len(reels_list)
        radius = data.draw(st.integers(min_value=0, max_value=3))
        focus = data.draw(st.integers(min_value=0, max_value=n - 1))

        controller, pbc, _ = _build(reels_list, window_radius=radius)
        pbc.set_focus(focus)

        assert pbc.live_player_ids == _expected_window_ids(controller.items, focus, radius)

    @given(reels_list=_unique_reels(min_size=2), data=st.data())
    def test_window_invariant_holds_across_focus_sequence_and_releases(
        self, reels_list: list[Reel], data: st.DataObject
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 24: Reel window
        management -- the invariant holds after every focus change and reels
        leaving the window have their players released.

        Validates: Requirements 5.5
        """
        n = len(reels_list)
        radius = data.draw(st.integers(min_value=0, max_value=2))
        indices = data.draw(
            st.lists(st.integers(min_value=0, max_value=n - 1), min_size=1, max_size=8)
        )

        controller, pbc, factory = _build(reels_list, window_radius=radius)
        items = controller.items

        prev_focus: int | None = None
        for idx in indices:
            prev_window = (
                _expected_window_ids(items, prev_focus, radius)
                if prev_focus is not None
                else set()
            )
            # Snapshot the live player objects before this focus change.
            live_before = {
                rid: factory.players[rid] for rid in prev_window if rid in factory.players
            }

            pbc.set_focus(idx)

            new_window = _expected_window_ids(items, idx, radius)
            # Invariant: live players are exactly the active window.
            assert pbc.live_player_ids == new_window

            # Reels that left the window had their (captured) player released.
            for rid, player in live_before.items():
                if rid not in new_window:
                    assert player.release_count >= 1

            prev_focus = idx
