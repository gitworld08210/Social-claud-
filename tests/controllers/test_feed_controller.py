"""Property-based + unit tests for the Feed Controller (infinite scroll).

These exercise :class:`twitter_clone.controllers.feed_controller.FeedController`
against the test-only :class:`tests.fakes.rest.FakeRestAdapter`, which records
every ``get_feed(cursor, limit)`` call and is driven by ``seed_feed`` /
``fail_feed``. No production code imports the fake (Requirement 3).

Properties covered (each rests conceptually on the design's correctness
properties P1-P3 for the feed):

* Property 1 -- Feed deduplication (Requirement 4.2)
* Property 2 -- Cursor-driven termination (Requirements 4.3, 4.4)
* Property 3 -- Pagination guard invariants (Requirements 4.5, 4.7)
* Unit     -- Feed error handling retains the timeline (Requirement 4.6)
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from tests import strategies as ds
from tests.fakes.rest import FakeRestAdapter
from twitter_clone.bil.result import AdapterError, ErrorKind
from twitter_clone.controllers.feed_controller import FeedController
from twitter_clone.domain.models import Cursor, FeedPage, Post, User

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------


@st.composite
def _overlapping_page_sequence(
    draw: st.DrawFn,
) -> tuple[list[Post], list[list[Post]]]:
    """Build a pool of posts (unique ids) and a sequence of pages.

    Pages draw items from the shared pool *by index* so the same post id can
    appear on multiple pages -- forcing the overlapping-id scenario that the
    deduplication property must absorb.
    """
    pool = draw(
        st.lists(ds.posts(), min_size=1, max_size=8, unique_by=lambda p: p.id)
    )
    high = len(pool) - 1
    n_pages = draw(st.integers(min_value=1, max_value=5))
    pages: list[list[Post]] = []
    for _ in range(n_pages):
        idxs = draw(
            st.lists(
                st.integers(min_value=0, max_value=high),
                min_size=0,
                max_size=len(pool),
            )
        )
        pages.append([pool[i] for i in idxs])
    return pool, pages


# ---------------------------------------------------------------------------
# Property 1 -- Feed deduplication
# ---------------------------------------------------------------------------


class TestFeedDeduplication:
    """Feature: twitter-clone-social-platform, Property 1."""

    @given(_overlapping_page_sequence())
    def test_loaded_timeline_has_no_duplicate_ids(
        self, pool_and_pages: tuple[list[Post], list[list[Post]]]
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 1: across sequences
        of pages with overlapping post ids, the loaded timeline has no duplicate
        ids.

        Validates: Requirements 4.2
        """
        _pool, pages = pool_and_pages

        adapter = FakeRestAdapter()
        # Every page carries a non-null next cursor so the controller keeps
        # accepting pages (termination is exercised by Property 2, not here).
        for i, items in enumerate(pages):
            adapter.seed_feed(FeedPage(items=items, next_cursor=Cursor(token=f"c{i}")))

        controller = FeedController(adapter, page_size=10)
        for _ in pages:
            controller.load_next_page()

        ids = [p.id for p in controller.items]
        expected_ids = {p.id for items in pages for p in items}

        # No duplicate ids, and the set of loaded ids is exactly the union of
        # the distinct ids that appeared across all pages.
        assert len(ids) == len(set(ids))
        assert set(ids) == expected_ids
        assert len(controller.items) == len(expected_ids)
        assert controller.seen_ids == expected_ids


# ---------------------------------------------------------------------------
# Property 2 -- Cursor-driven termination
# ---------------------------------------------------------------------------


class TestCursorDrivenTermination:
    """Feature: twitter-clone-social-platform, Property 2."""

    @given(st.lists(ds.feed_pages(), min_size=1, max_size=6))
    def test_cursor_tracks_page_and_exhaustion_iff_null_cursor(
        self, pages: list[FeedPage]
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 2: after each page,
        the controller's active cursor equals the page's next cursor, and the
        feed is exhausted iff that next cursor is null.

        Validates: Requirements 4.3, 4.4
        """
        adapter = FakeRestAdapter()
        adapter.seed_feed(*pages)

        controller = FeedController(adapter, page_size=10)

        for page in pages:
            issued = controller.load_next_page()
            if not issued:
                # Guard stopped us: this only happens once the feed is already
                # exhausted by a prior null-cursor page.
                assert controller.at_end is True
                break

            # Req 4.3: active cursor becomes the page's next cursor.
            assert controller.cursor == page.next_cursor
            # Req 4.4: exhausted exactly when the next cursor is null.
            assert controller.at_end == (page.next_cursor is None)

            if page.next_cursor is None:
                # Controller is now exhausted; no further pages are consumed.
                break


# ---------------------------------------------------------------------------
# Property 3 -- Pagination guard invariants
# ---------------------------------------------------------------------------


class TestPaginationGuardInvariants:
    """Feature: twitter-clone-social-platform, Property 3."""

    @given(
        items=st.lists(ds.posts(), min_size=0, max_size=5, unique_by=lambda p: p.id),
        distance=st.integers(min_value=0, max_value=50),
        threshold=st.integers(min_value=0, max_value=50),
        limit=st.integers(min_value=1, max_value=50),
    )
    def test_no_request_past_exhaustion(
        self, items: list[Post], distance: int, threshold: int, limit: int
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 3: once exhausted, a
        scroll trigger starts no new feed request.

        Validates: Requirements 4.5, 4.7
        """
        adapter = FakeRestAdapter()
        # A single page with a null next cursor exhausts the feed.
        adapter.seed_feed(FeedPage(items=items, next_cursor=None))

        controller = FeedController(adapter, page_size=10)
        controller.load_next_page()

        assert controller.at_end is True
        assert controller.can_load() is False
        calls_before = len(adapter.feed_requests)

        # Even a trigger within threshold must not start a new request.
        triggered = controller.on_scroll(distance, threshold, limit)
        direct = controller.load_next_page(limit)

        assert triggered is False
        assert direct is False
        assert len(adapter.feed_requests) == calls_before

    @given(
        distance=st.integers(min_value=0, max_value=50),
        threshold=st.integers(min_value=0, max_value=50),
        limit=st.integers(min_value=1, max_value=50),
    )
    def test_no_second_concurrent_request_while_in_flight(
        self, distance: int, threshold: int, limit: int
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 3: while a request is
        in flight, the loading guard prevents a second concurrent request.

        Validates: Requirements 4.5, 4.7
        """
        adapter = FakeRestAdapter()
        adapter.seed_feed(FeedPage(items=[], next_cursor=Cursor(token="more")))

        controller = FeedController(adapter, page_size=10)
        # Model an in-flight request: loading is set, feed not exhausted.
        controller.loading = True

        assert controller.can_load() is False
        calls_before = len(adapter.feed_requests)

        triggered = controller.on_scroll(distance, threshold, limit)
        direct = controller.load_next_page(limit)

        # No new get_feed call is issued while a request is in flight.
        assert triggered is False
        assert direct is False
        assert len(adapter.feed_requests) == calls_before


# ---------------------------------------------------------------------------
# Unit -- Feed error handling (Requirement 4.6)
# ---------------------------------------------------------------------------


class TestFeedErrorHandling:
    """Validates: Requirements 4.6 (retain timeline + expose error state)."""

    def test_error_retains_previously_loaded_timeline(self) -> None:
        author = User(id="u1", handle="@alice", display_name="Alice")
        first_items = [
            Post(id="p1", author=author, text="hello"),
            Post(id="p2", author=author, text="world"),
        ]
        adapter = FakeRestAdapter()
        adapter.seed_feed(FeedPage(items=first_items, next_cursor=Cursor(token="c1")))
        adapter.fail_feed(ErrorKind.TIMEOUT, "backend timed out")

        controller = FeedController(adapter, page_size=10)

        # First load succeeds and populates the timeline.
        controller.load_next_page()
        assert controller.has_error is False
        loaded_ids = [p.id for p in controller.items]
        cursor_before = controller.cursor
        at_end_before = controller.at_end

        # Second load fails.
        issued = controller.load_next_page()

        assert issued is True
        # Error state is exposed.
        assert controller.has_error is True
        assert isinstance(controller.error, AdapterError)
        assert controller.error.kind is ErrorKind.TIMEOUT
        # Loading flag cleared so the user can retry.
        assert controller.loading is False
        # Previously loaded timeline is retained unchanged.
        assert [p.id for p in controller.items] == loaded_ids
        # Cursor / exhaustion are untouched by the failed request.
        assert controller.cursor == cursor_before
        assert controller.at_end == at_end_before

    def test_error_on_first_load_leaves_empty_timeline_and_sets_error(self) -> None:
        adapter = FakeRestAdapter()
        adapter.fail_feed(ErrorKind.NETWORK, "offline")

        controller = FeedController(adapter, page_size=10)
        issued = controller.load_next_page()

        assert issued is True
        assert controller.has_error is True
        assert isinstance(controller.error, AdapterError)
        assert controller.error.kind is ErrorKind.NETWORK
        assert controller.items == []
        assert controller.loading is False
        # Not exhausted by a failure: a retry is still permitted.
        assert controller.at_end is False
        assert controller.can_load() is True

    def test_successful_load_after_error_clears_error_state(self) -> None:
        author = User(id="u1", handle="@bob", display_name="Bob")
        adapter = FakeRestAdapter()
        adapter.fail_feed(ErrorKind.SERVER, "boom")
        adapter.seed_feed(
            FeedPage(items=[Post(id="p9", author=author, text="recovered")], next_cursor=None)
        )

        controller = FeedController(adapter, page_size=10)
        controller.load_next_page()
        assert controller.has_error is True

        controller.load_next_page()
        # A subsequent successful page clears the error and loads content.
        assert controller.has_error is False
        assert controller.error is None
        assert [p.id for p in controller.items] == ["p9"]
        assert controller.at_end is True
