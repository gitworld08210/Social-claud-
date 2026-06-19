"""Reels Controller -- loading, cursor pagination, and impression reporting.

This module implements the *data-loading* concerns of the Reels viewer
(Component 3 in the design): fetching pages of reels through the Backend
Integration Layer, cursor-driven pagination with deduplication, and reporting
a view impression once a reel has been viewed.

Scope (task 6.1) -- this controller deliberately owns **only**:

* :meth:`ReelsController.open` -- request the first page of reels through the
  BIL and populate state (Requirement 5.1).
* :meth:`ReelsController.maybe_prefetch` / :meth:`ReelsController.request_next_page`
  -- request the next page within the prefetch threshold while the reels list
  is not exhausted, using the current cursor, guarding against concurrent or
  past-exhaustion requests (Requirement 5.7).
* :meth:`ReelsController.mark_viewed` -- report a view impression through the
  BIL (an injected reporter seam) once per reel (Requirement 5.6).

**Playback focus and window management (task 6.2)** lives in this same module as
a *separate, cohesive layer* -- :class:`ReelsPlaybackController` -- so the two
concerns stay decoupled while sharing a module. That layer **composes** a
:class:`ReelsController` (it never subclasses or mutates it): it reads the
ordered :attr:`ReelsController.items` list and calls :meth:`maybe_prefetch` on
every focus change (the 6.1 seam), and it drives an injected
:class:`ReelPlayer` boundary -- created per reel through a
:data:`ReelPlayerFactory` -- for autoplay-on-focus, pause-off-focus,
repeat-on-completion, and player preload/release (Requirements 5.2--5.5). None
of the loading logic in :class:`ReelsController` is changed.

The pagination algorithm mirrors the design's ``loadNextFeedPage`` pseudocode
(dedup by id, monotone cursor, exhausted-iff-null-next-cursor) applied to
reels. Everything here is pure standard library and depends only on BIL
*contracts* -- never a concrete endpoint (Requirement 2.2).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol, runtime_checkable

from twitter_clone.bil.adapters import RestAdapter
from twitter_clone.bil.result import AdapterError, Err, Result
from twitter_clone.bil.types import ReelPage
from twitter_clone.domain.models import Cursor, Id, Reel

#: Default number of reels requested per page. ``> 0`` to satisfy the
#: ``get_reels`` precondition (``limit > 0``).
DEFAULT_REELS_PAGE_SIZE: int = 10

#: Default prefetch threshold: when the focused reel is within this many reels
#: of the end of the loaded list, the next page is requested (Requirement 5.7).
DEFAULT_REELS_PREFETCH_THRESHOLD: int = 3

#: A BIL-bound seam for reporting a view impression. Given the viewed reel's
#: id, it reports the impression through the backend and returns a normalized
#: :data:`~twitter_clone.bil.result.Result`. The concrete implementation is
#: injected (and bound to the real API later); the ``RestAdapter`` contract has
#: no dedicated impression method yet, so impression reporting is modeled as
#: this injected dependency rather than baked into the controller.
ImpressionReporter = Callable[[Id], Result[None]]


class ReelsController:
    """Drives reels loading, cursor pagination, and impression reporting.

    State (read-only to collaborators such as the task 6.2 playback layer):

    * :attr:`items` -- the ordered, deduplicated list of loaded reels.
    * :attr:`cursor` -- the active backend cursor for the next page (``None``
      before the first load or once exhausted).
    * :attr:`at_end` -- ``True`` once the backend returns a null next cursor.
    * :attr:`loading` -- ``True`` while a page request is in flight.
    * :attr:`error` -- the last normalized error, or ``None``.
    """

    def __init__(
        self,
        rest: RestAdapter,
        impression_reporter: ImpressionReporter,
        *,
        page_size: int = DEFAULT_REELS_PAGE_SIZE,
        prefetch_threshold: int = DEFAULT_REELS_PREFETCH_THRESHOLD,
    ) -> None:
        """Construct the controller.

        Args:
            rest: The REST BIL contract used to fetch reel pages. Only the
                contract is depended upon -- never a concrete endpoint.
            impression_reporter: Injected BIL-bound seam that reports a view
                impression for a reel id (see :data:`ImpressionReporter`).
            page_size: Reels requested per page. Must be ``> 0``.
            prefetch_threshold: Distance (in reels) from the end at which the
                next page is prefetched. Must be ``>= 0``.

        Raises:
            ValueError: If ``page_size <= 0`` or ``prefetch_threshold < 0``.
        """
        if page_size <= 0:
            raise ValueError("page_size must be > 0")
        if prefetch_threshold < 0:
            raise ValueError("prefetch_threshold must be >= 0")

        self._rest = rest
        self._report_impression = impression_reporter
        self._page_size = page_size
        self._prefetch_threshold = prefetch_threshold

        self.items: list[Reel] = []
        self.cursor: Cursor | None = None
        self.at_end: bool = False
        self.loading: bool = False
        self.error: AdapterError | None = None

        # Ids already loaded (dedup) and ids already reported as impressions
        # (so the reporter fires once per reel).
        self._seen_ids: set[Id] = set()
        self._reported_ids: set[Id] = set()

    # ------------------------------------------------------------------
    # Loading / pagination
    # ------------------------------------------------------------------

    def open(self) -> Result[ReelPage]:
        """Open the viewer: reset state and request the first page.

        Implements Requirement 5.1 -- opening the Reels viewer requests a page
        of reels through the BIL. Any previously loaded state is cleared so a
        re-open starts from a clean first page.

        Returns:
            The normalized :data:`Result` of the first ``get_reels`` call.
        """
        self.items = []
        self.cursor = None
        self.at_end = False
        self.loading = False
        self.error = None
        self._seen_ids = set()
        self._reported_ids = set()
        return self._load_page()

    def request_next_page(self) -> Result[ReelPage] | None:
        """Request the next page using the current cursor, with guards.

        Guards (Requirement 5.7, and aligned with the feed pagination guard):
        no request is started while one is already in flight (:attr:`loading`)
        or once the list is exhausted (:attr:`at_end`).

        Returns:
            The :data:`Result` of the ``get_reels`` call, or ``None`` if the
            request was guarded out (in-flight or exhausted).
        """
        if self.loading or self.at_end:
            return None
        return self._load_page()

    def maybe_prefetch(self, focus_index: int) -> Result[ReelPage] | None:
        """Prefetch the next page if ``focus_index`` is within the threshold.

        Implements Requirement 5.7: when the user scrolls within the prefetch
        threshold of the end of the loaded reels and the list is not exhausted,
        the next page is requested using the current cursor. This is the seam a
        task 6.2 focus-change handler calls with the newly focused index.

        Args:
            focus_index: Index of the currently focused reel within
                :attr:`items`.

        Returns:
            The :data:`Result` of the triggered ``get_reels`` call, or ``None``
            if no request was made (focus not near the end, or a request was
            guarded out).
        """
        remaining = len(self.items) - 1 - focus_index
        if remaining > self._prefetch_threshold:
            return None
        return self.request_next_page()

    def _load_page(self) -> Result[ReelPage]:
        """Fetch one page via the BIL and fold it into state.

        Postconditions mirror the design's ``loadNextFeedPage``:

        * :attr:`items` grows by exactly the reels whose id was not already
          loaded (dedup by id).
        * :attr:`cursor` becomes the page's next cursor (monotone).
        * :attr:`at_end` is ``True`` iff the page's next cursor is ``None``.
        * :attr:`loading` is reset to ``False``.

        On error the previously loaded reels are retained and :attr:`error` is
        populated (no partial mutation of the loaded list).
        """
        self.loading = True
        result = self._rest.get_reels(self.cursor, self._page_size)
        if isinstance(result, Err):
            self.loading = False
            self.error = result.error
            return result

        page = result.value
        self.error = None
        fresh = [reel for reel in page.items if reel.id not in self._seen_ids]
        self.items.extend(fresh)
        self._seen_ids.update(reel.id for reel in fresh)
        self.cursor = page.next_cursor
        self.at_end = page.next_cursor is None
        self.loading = False
        return result

    # ------------------------------------------------------------------
    # Impression reporting
    # ------------------------------------------------------------------

    def mark_viewed(self, reel_id: Id) -> Result[None] | None:
        """Report a view impression for ``reel_id`` through the BIL.

        Implements Requirement 5.6: when a reel has been viewed, a view
        impression is reported through the Backend Integration Layer (here, the
        injected :data:`ImpressionReporter` seam). The report is sent at most
        once per reel: a reel whose impression has already been successfully
        reported is not reported again. If reporting fails, the reel is left
        unmarked so a later view can retry.

        Args:
            reel_id: Id of the reel that was viewed.

        Returns:
            The :data:`Result` of the impression report, or ``None`` if the
            impression for this reel was already reported (deduplicated).
        """
        if reel_id in self._reported_ids:
            return None
        result = self._report_impression(reel_id)
        if not isinstance(result, Err):
            self._reported_ids.add(reel_id)
        return result


# ======================================================================
# Playback focus and window management (task 6.2 -- Requirements 5.2--5.5)
# ======================================================================

#: Default radius of the active window around the focused reel. ``1`` means the
#: window is the focused clip plus its immediate neighbors (focus index +/- 1),
#: matching the design's "preload only N+/-1 clips" performance note.
DEFAULT_REELS_WINDOW_RADIUS: int = 1


@runtime_checkable
class ReelPlayer(Protocol):
    """An injected, per-reel video player boundary.

    There is no real video player in pure-Python; like the
    :class:`~twitter_clone.media.engine.MediaEngine`, the player is expressed as
    a :class:`typing.Protocol` the real client binds later. One
    :class:`ReelPlayer` instance is the *live player* for a single reel: it is
    produced by an injected :data:`ReelPlayerFactory` when the reel enters the
    active window and torn down via :meth:`release` when the reel leaves it.
    While live, a player can be played, paused, and rewound.

    The methods are intentionally argument-free: the player is already bound to
    its reel by the factory, so consumers never re-identify the clip.
    """

    def play(self) -> None:
        """Start (or resume) playback of this reel from the current position."""
        ...

    def pause(self) -> None:
        """Pause playback, leaving the current position intact."""
        ...

    def seek_to_start(self) -> None:
        """Rewind playback to the beginning of the reel (used for repeat)."""
        ...

    def release(self) -> None:
        """Tear down this player and free its underlying decoder/resources."""
        ...


#: Factory that binds a fresh :class:`ReelPlayer` to a given :class:`Reel`. The
#: real client injects a factory that wires up an actual video element / decoder;
#: tests inject one producing player doubles. The playback controller calls this
#: exactly when a reel enters the active window (Requirement 5.5).
ReelPlayerFactory = Callable[[Reel], ReelPlayer]


class ReelsPlaybackController:
    """Drives reel playback focus, autoplay, repeat, and player windowing.

    This is the task 6.2 playback layer. It **composes** a
    :class:`ReelsController` rather than extending it: it reads that controller's
    ordered :attr:`~ReelsController.items` list to map focus indices to reels and
    calls :meth:`~ReelsController.maybe_prefetch` on every focus change (the 6.1
    loading seam), but it never mutates the loading state. All real playback is
    delegated to per-reel :class:`ReelPlayer` instances produced by an injected
    :data:`ReelPlayerFactory`.

    Behavior (Requirements 5.2--5.5):

    * **5.2 -- autoplay on focus:** when a reel becomes focused and the user has
      not manually paused it, its player is played.
    * **5.3 -- pause off focus / single active reel:** when focus changes, the
      previously focused reel is paused, so at most one reel is ever playing.
    * **5.4 -- repeat on completion:** when the focused reel's player reports it
      reached the end (via :meth:`on_reel_ended` / :meth:`on_playback_complete`)
      and the user has not manually paused it, playback is rewound to the
      beginning and resumed.
    * **5.5 -- window management:** when a reel becomes focused, players are
      created for the reels inside the active window (focus index +/- the window
      radius) and players for reels outside the window are released, so exactly
      the windowed reels retain live players.

    State (read-only to collaborators):

    * :attr:`focus_index` -- index of the currently focused reel, or ``None``
      before the first focus change.
    * :attr:`playing_reel_id` -- id of the at-most-one currently playing reel.
    * :attr:`live_player_ids` -- ids of reels that currently hold a live player.
    * :attr:`manually_paused_ids` -- ids the user has manually paused.
    """

    def __init__(
        self,
        controller: ReelsController,
        player_factory: ReelPlayerFactory,
        *,
        window_radius: int = DEFAULT_REELS_WINDOW_RADIUS,
    ) -> None:
        """Construct the playback controller.

        Args:
            controller: The task 6.1 :class:`ReelsController` whose loaded
                :attr:`~ReelsController.items` define focusable reels and whose
                :meth:`~ReelsController.maybe_prefetch` is the loading seam.
            player_factory: Injected factory binding a :class:`ReelPlayer` to a
                reel; called when a reel enters the active window.
            window_radius: Number of neighbors on each side of the focused reel
                to keep loaded. Must be ``>= 0``; defaults to ``1`` (focus +/- 1).

        Raises:
            ValueError: If ``window_radius < 0``.
        """
        if window_radius < 0:
            raise ValueError("window_radius must be >= 0")

        self._controller = controller
        self._player_factory = player_factory
        self._window_radius = window_radius

        self.focus_index: int | None = None
        # Live players keyed by reel id (the reels currently within the window).
        self._players: dict[Id, ReelPlayer] = {}
        # Reels the user has explicitly paused (suppresses autoplay / repeat).
        self._manually_paused: set[Id] = set()
        # The at-most-one reel currently playing (None when nothing plays).
        self._playing_id: Id | None = None

    # ------------------------------------------------------------------
    # Read-only state
    # ------------------------------------------------------------------

    @property
    def playing_reel_id(self) -> Id | None:
        """Id of the reel currently playing, or ``None`` if none is playing."""
        return self._playing_id

    @property
    def live_player_ids(self) -> set[Id]:
        """Snapshot of the reel ids that currently hold a live player."""
        return set(self._players)

    @property
    def manually_paused_ids(self) -> set[Id]:
        """Snapshot of the reel ids the user has manually paused."""
        return set(self._manually_paused)

    def is_manually_paused(self, reel_id: Id) -> bool:
        """Return whether ``reel_id`` is currently flagged as manually paused."""
        return reel_id in self._manually_paused

    # ------------------------------------------------------------------
    # Focus changes (the heart of 5.2 / 5.3 / 5.5 + the 6.1 prefetch seam)
    # ------------------------------------------------------------------

    def set_focus(self, index: int) -> None:
        """Focus the reel at ``index``, performing the full focus-change effect.

        In order, this:

        1. Pauses the previously focused reel, if any (Requirement 5.3), so at
           most one reel ever plays.
        2. Reconciles the active window: creates players for reels now inside the
           window and releases players for reels now outside it (Requirement
           5.5).
        3. Autoplays the newly focused reel unless the user has manually paused
           it (Requirement 5.2).
        4. Calls :meth:`ReelsController.maybe_prefetch` with ``index`` (the task
           6.1 loading seam) so the next page is fetched near the end.

        Args:
            index: Index of the newly focused reel within the loaded reels.

        Raises:
            IndexError: If ``index`` is out of range of the loaded reels.
        """
        items = self._controller.items
        if not 0 <= index < len(items):
            raise IndexError(
                f"focus index {index} out of range for {len(items)} loaded reels"
            )

        previous = self.focus_index
        if previous is not None and previous != index:
            # Req 5.3: pause the reel leaving the focused position.
            self._pause_focused(previous)

        self.focus_index = index

        # Req 5.5: preload the active window; release players outside it.
        self._reconcile_window(index)

        # Req 5.2: autoplay the focused reel iff it is not manually paused.
        focused_id = items[index].id
        if focused_id not in self._manually_paused:
            self._play(focused_id)

        # Task 6.1 seam: let the loading layer prefetch near the end.
        self._controller.maybe_prefetch(index)

    def on_focus_change(self, index: int) -> None:
        """Alias for :meth:`set_focus` (the name a scroll/snap handler may use)."""
        self.set_focus(index)

    # ------------------------------------------------------------------
    # Manual pause control (5.2 -- autoplay respects the manual-pause flag)
    # ------------------------------------------------------------------

    def set_manual_pause(self, reel_id: Id, paused: bool) -> None:
        """Set or clear the manual-paused flag for ``reel_id``.

        Setting the flag pauses the reel's live player immediately (if any).
        Clearing the flag resumes autoplay **only** when ``reel_id`` is the
        currently focused reel, preserving Requirement 5.2: a focused reel plays
        iff the user has not manually paused it.

        Args:
            reel_id: Id of the reel whose manual-pause flag is being set.
            paused: ``True`` to manually pause, ``False`` to clear the flag.
        """
        if paused:
            self._manually_paused.add(reel_id)
            player = self._players.get(reel_id)
            if player is not None:
                player.pause()
            if self._playing_id == reel_id:
                self._playing_id = None
        else:
            self._manually_paused.discard(reel_id)
            # Req 5.2: clearing the pause on the focused reel resumes autoplay.
            if reel_id == self._focused_reel_id():
                self._play(reel_id)

    def toggle_pause(self, reel_id: Id) -> bool:
        """Flip the manual-paused flag for ``reel_id`` and return the new value.

        A convenience over :meth:`set_manual_pause` for a play/pause button.

        Returns:
            ``True`` if the reel is now manually paused, ``False`` otherwise.
        """
        now_paused = reel_id not in self._manually_paused
        self.set_manual_pause(reel_id, now_paused)
        return now_paused

    # ------------------------------------------------------------------
    # Playback completion (5.4 -- repeat on completion)
    # ------------------------------------------------------------------

    def on_reel_ended(self, reel_id: Id) -> None:
        """Handle a player reporting that ``reel_id`` reached the end.

        Implements Requirement 5.4: if ``reel_id`` is the currently focused reel
        and the user has not manually paused it, playback is rewound to the
        beginning and resumed (repeat-on-completion). Completion of a non-focused
        reel, or of a manually paused reel, is ignored (no restart), so a paused
        clip stays paused at its end.

        Args:
            reel_id: Id of the reel whose playback completed.
        """
        if reel_id != self._focused_reel_id():
            return
        if reel_id in self._manually_paused:
            return
        player = self._players.get(reel_id)
        if player is None:
            return
        # Req 5.4: restart from the beginning.
        player.seek_to_start()
        player.play()
        self._playing_id = reel_id

    def on_playback_complete(self) -> None:
        """Handle completion of the focused reel without naming it explicitly.

        A convenience entry point for a player that only signals "the clip I am
        driving finished"; it forwards to :meth:`on_reel_ended` for the currently
        focused reel. No-op when nothing is focused.
        """
        focused_id = self._focused_reel_id()
        if focused_id is not None:
            self.on_reel_ended(focused_id)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _focused_reel_id(self) -> Id | None:
        """Return the id of the focused reel, or ``None`` if none is focused."""
        if self.focus_index is None:
            return None
        items = self._controller.items
        if 0 <= self.focus_index < len(items):
            return items[self.focus_index].id
        return None

    def _pause_focused(self, index: int) -> None:
        """Pause the reel at ``index`` (the reel leaving focus), if it has one."""
        items = self._controller.items
        if not 0 <= index < len(items):
            return
        reel_id = items[index].id
        player = self._players.get(reel_id)
        if player is not None:
            player.pause()
        if self._playing_id == reel_id:
            self._playing_id = None

    def _reconcile_window(self, focus_index: int) -> None:
        """Bring live players in line with the active window around ``focus_index``.

        Releases players whose reel fell outside the window and creates players
        for windowed reels that lack one, so afterwards exactly the windowed
        reels hold live players (Requirement 5.5).
        """
        items = self._controller.items
        lo = max(0, focus_index - self._window_radius)
        hi = min(len(items) - 1, focus_index + self._window_radius)
        window_indices = range(lo, hi + 1)
        window_ids = {items[i].id for i in window_indices}

        # Release players for reels that fell outside the active window.
        for reel_id in list(self._players):
            if reel_id not in window_ids:
                self._release(reel_id)

        # Preload (create a live player for) window reels that lack one.
        for i in window_indices:
            reel = items[i]
            if reel.id not in self._players:
                self._players[reel.id] = self._player_factory(reel)

    def _play(self, reel_id: Id) -> None:
        """Play ``reel_id``, ensuring it becomes the single active reel.

        Pauses any other currently playing reel first, then plays this one and
        records it as the active reel (Requirement 5.3 -- at most one plays).
        """
        player = self._players.get(reel_id)
        if player is None:
            return
        if self._playing_id is not None and self._playing_id != reel_id:
            current = self._players.get(self._playing_id)
            if current is not None:
                current.pause()
        player.play()
        self._playing_id = reel_id

    def _release(self, reel_id: Id) -> None:
        """Release and forget the live player for ``reel_id`` (if any)."""
        player = self._players.pop(reel_id, None)
        if player is not None:
            player.release()
        if self._playing_id == reel_id:
            self._playing_id = None
