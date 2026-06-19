"""Feed Controller: infinite-scrolling timeline with cursor pagination.

This controller implements the design's ``loadNextFeedPage`` algorithm and the
scroll/prefetch trigger that drives it. It owns the feed view state and depends
only on the Backend Integration Layer :class:`~twitter_clone.bil.adapters.RestAdapter`
contract (injected via the constructor), never a concrete endpoint -- so the
same logic runs against the real backend in production and against a test-only
fake adapter in tests.

State maintained (mirrors the design's ``FeedState``):

* ``items``    -- the ordered, deduplicated list of loaded :class:`Post` items.
* ``seen_ids`` -- the set of post ids already loaded (drives dedup).
* ``cursor``   -- the active opaque pagination cursor (``None`` initially and
  once the feed is exhausted).
* ``at_end``   -- ``True`` once the backend returns a ``None`` next cursor.
* ``loading``  -- ``True`` while a page request is in flight.
* ``error``    -- the last normalized :class:`AdapterError`, or ``None``.

Requirements traced: 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.7.
"""

from __future__ import annotations

from twitter_clone.bil.adapters import RestAdapter
from twitter_clone.bil.result import AdapterError, Err, Ok
from twitter_clone.domain.models import Cursor, Id, Post

#: Default number of posts requested per page when no explicit limit is given.
DEFAULT_PAGE_SIZE: int = 20


class FeedController:
    """Drives the infinite-scrolling timeline.

    The controller is constructed with a :class:`RestAdapter` so that tests can
    inject a fake while production injects the real adapter. ``page_size`` is
    the default request limit used by the scroll trigger.
    """

    def __init__(
        self,
        rest_adapter: RestAdapter,
        *,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> None:
        if page_size <= 0:
            raise ValueError("page_size must be a positive integer")
        self._rest: RestAdapter = rest_adapter
        self._page_size: int = page_size

        # --- Feed view state -------------------------------------------------
        self.items: list[Post] = []
        self.seen_ids: set[Id] = set()
        self.cursor: Cursor | None = None
        self.at_end: bool = False
        self.loading: bool = False
        self.error: AdapterError | None = None

    # ------------------------------------------------------------------ #
    # Read-only state views                                              #
    # ------------------------------------------------------------------ #

    @property
    def page_size(self) -> int:
        """The default page size used by the scroll/prefetch trigger."""
        return self._page_size

    @property
    def has_error(self) -> bool:
        """Whether the last page request exposed an error state (Req 4.6)."""
        return self.error is not None

    def can_load(self) -> bool:
        """Whether a new page request is permitted right now.

        A request is permitted only when no request is in flight and the feed
        is not exhausted (Requirements 4.5 and 4.7).
        """
        return not self.loading and not self.at_end

    # ------------------------------------------------------------------ #
    # Core pagination                                                    #
    # ------------------------------------------------------------------ #

    def load_next_page(self, limit: int | None = None) -> bool:
        """Load the next feed page using the active cursor.

        Implements the design's ``loadNextFeedPage``:

        * **Guard** (Requirements 4.5, 4.7): do nothing if a request is already
          in flight (no second concurrent request) or the feed is exhausted.
        * Sets the loading state for the duration of the request (Req 4.7).
        * On error (Req 4.6): retains the previously loaded timeline, exposes
          the normalized error, and clears the loading state.
        * On success: appends only posts whose id is not already loaded
          (Req 4.2, dedup), updates ``seen_ids``, sets the active cursor to the
          page's next cursor (Req 4.3), marks the feed exhausted iff the next
          cursor is ``None`` (Req 4.4), and clears the loading/error state.

        Args:
            limit: Maximum number of posts to request. Defaults to
                :attr:`page_size`. Must be a positive integer.

        Returns:
            ``True`` if a request was issued, ``False`` if the guard short-
            circuited the call.
        """
        # Guard: no concurrent request, and never request past exhaustion.
        if not self.can_load():
            return False

        effective_limit = self._page_size if limit is None else limit
        if effective_limit <= 0:
            raise ValueError("limit must be a positive integer")

        # Mark the request in flight (Req 4.7).
        self.loading = True
        result = self._rest.get_feed(self.cursor, effective_limit)

        match result:
            case Err(error):
                # Req 4.6: retain the loaded timeline; expose error; clear load.
                self.error = error
                self.loading = False
                return True
            case Ok(page):
                # Req 4.2: append only posts not already loaded (dedup by id).
                fresh = [p for p in page.items if p.id not in self.seen_ids]
                self.items.extend(fresh)
                self.seen_ids.update(p.id for p in fresh)

                # Req 4.3: active cursor becomes the page's next cursor.
                self.cursor = page.next_cursor
                # Req 4.4: exhausted iff the next cursor is null.
                self.at_end = page.next_cursor is None

                # Successful load clears any prior error and the loading flag.
                self.error = None
                self.loading = False
                return True

    # ------------------------------------------------------------------ #
    # Scroll / prefetch trigger                                          #
    # ------------------------------------------------------------------ #

    def on_scroll(
        self,
        distance_to_end: int,
        threshold: int,
        limit: int | None = None,
    ) -> bool:
        """Prefetch trigger invoked as the user scrolls.

        Requests the next feed page when the user is within the prefetch
        ``threshold`` of the end of the loaded timeline AND no request is in
        flight AND the feed is not exhausted (Requirement 4.1; guards 4.5, 4.7).

        Args:
            distance_to_end: How far the scroll position is from the end of the
                loaded timeline (e.g. remaining items or pixels). Smaller means
                closer to the end.
            threshold: The prefetch threshold; a request fires when
                ``distance_to_end <= threshold``.
            limit: Optional page-size override forwarded to
                :meth:`load_next_page`.

        Returns:
            ``True`` if a page request was issued, ``False`` otherwise.
        """
        if distance_to_end <= threshold and self.can_load():
            return self.load_next_page(limit)
        return False
