"""In-memory fake :class:`~twitter_clone.bil.adapters.RestAdapter`.

A deterministic, test-only implementation of the request/response (HTTP)
contract. Each method is driven by a per-method queue of canned
:data:`~twitter_clone.bil.result.Result` values seeded by the test; every call
is recorded so controller tests can assert on the arguments the controller
passed (cursors, page sizes, drafts, ...).

Controlling the fake from a test
--------------------------------
* **Canned success responses** -- ``seed_feed(FeedPage(...))``,
  ``seed_reels(ReelPage(...))``, ``seed_messages(MessagePage(...))``,
  ``seed_conversations([...])``, ``seed_live_streams([...])``,
  ``seed_thread([...])``, ``seed_created_post(Post(...))``.
* **Forced errors / timeouts** -- ``fail_feed(ErrorKind.TIMEOUT, "...")`` (and
  the matching ``fail_*`` helpers) enqueue an ``Err`` so the next call returns a
  normalized typed error (Requirement 2.5).
* **Raw results** -- ``queue_feed(ok(...) | err(...))`` enqueues an arbitrary
  ``Result`` when finer control is needed.
* **Defaults** -- when a queue is empty the paginated/list endpoints return an
  empty, exhausted page (``next_cursor=None``); ``create_post`` returns an
  ``Err`` because a post cannot be fabricated without a seeded value.
* **Assertions** -- inspect ``feed_requests``, ``reels_requests``,
  ``messages_requests``, ``thread_requests``, ``created_posts``,
  ``get_conversations_calls``, and ``get_live_streams_calls``.

TEST-ONLY: never imported by production code (Requirement 3).
"""

from __future__ import annotations

from collections import deque

from twitter_clone.bil.adapters import RestAdapter
from twitter_clone.bil.result import ErrorKind, Ok, Result, err, ok
from twitter_clone.bil.types import MessagePage, PostDraft, ReelPage
from twitter_clone.domain.models import (
    Conversation,
    Cursor,
    FeedPage,
    Id,
    LiveStream,
    Post,
)


class FakeRestAdapter(RestAdapter):
    """Deterministic in-memory fake of :class:`RestAdapter`.

    Subclasses the abstract contract so ``mypy --strict`` confirms every
    abstract method is implemented with a conforming signature.
    """

    def __init__(self) -> None:
        # Per-method canned response queues (FIFO).
        self._feed: deque[Result[FeedPage]] = deque()
        self._thread: deque[Result[list[Post]]] = deque()
        self._create_post: deque[Result[Post]] = deque()
        self._conversations: deque[Result[list[Conversation]]] = deque()
        self._messages: deque[Result[MessagePage]] = deque()
        self._reels: deque[Result[ReelPage]] = deque()
        self._live_streams: deque[Result[list[LiveStream]]] = deque()

        # Recorded calls for test assertions.
        self.feed_requests: list[tuple[Cursor | None, int]] = []
        self.thread_requests: list[Id] = []
        self.created_posts: list[PostDraft] = []
        self.get_conversations_calls: int = 0
        self.messages_requests: list[tuple[Id, Cursor | None]] = []
        self.reels_requests: list[tuple[Cursor | None, int]] = []
        self.get_live_streams_calls: int = 0

    # -- seeding helpers --------------------------------------------------

    def queue_feed(self, *results: Result[FeedPage]) -> None:
        """Enqueue raw feed ``Result`` values, returned in order."""
        self._feed.extend(results)

    def seed_feed(self, *pages: FeedPage) -> None:
        """Enqueue successful feed pages, returned in order."""
        self._feed.extend(ok(page) for page in pages)

    def fail_feed(self, kind: ErrorKind, message: str, *, retryable: bool = False) -> None:
        """Enqueue a normalized error for the next ``get_feed`` call."""
        self._feed.append(err(kind, message, retryable=retryable))

    def queue_thread(self, *results: Result[list[Post]]) -> None:
        """Enqueue raw thread ``Result`` values."""
        self._thread.extend(results)

    def seed_thread(self, *threads: list[Post]) -> None:
        """Enqueue successful thread responses."""
        self._thread.extend(ok(thread) for thread in threads)

    def fail_thread(self, kind: ErrorKind, message: str, *, retryable: bool = False) -> None:
        """Enqueue a normalized error for the next ``get_thread`` call."""
        self._thread.append(err(kind, message, retryable=retryable))

    def queue_created_post(self, *results: Result[Post]) -> None:
        """Enqueue raw ``create_post`` ``Result`` values."""
        self._create_post.extend(results)

    def seed_created_post(self, *posts: Post) -> None:
        """Enqueue successful ``create_post`` responses."""
        self._create_post.extend(ok(post) for post in posts)

    def fail_create_post(self, kind: ErrorKind, message: str, *, retryable: bool = False) -> None:
        """Enqueue a normalized error for the next ``create_post`` call."""
        self._create_post.append(err(kind, message, retryable=retryable))

    def queue_conversations(self, *results: Result[list[Conversation]]) -> None:
        """Enqueue raw ``get_conversations`` ``Result`` values."""
        self._conversations.extend(results)

    def seed_conversations(self, *batches: list[Conversation]) -> None:
        """Enqueue successful ``get_conversations`` responses."""
        self._conversations.extend(ok(batch) for batch in batches)

    def fail_conversations(self, kind: ErrorKind, message: str, *, retryable: bool = False) -> None:
        """Enqueue a normalized error for the next ``get_conversations`` call."""
        self._conversations.append(err(kind, message, retryable=retryable))

    def queue_messages(self, *results: Result[MessagePage]) -> None:
        """Enqueue raw ``get_messages`` ``Result`` values."""
        self._messages.extend(results)

    def seed_messages(self, *pages: MessagePage) -> None:
        """Enqueue successful message pages."""
        self._messages.extend(ok(page) for page in pages)

    def fail_messages(self, kind: ErrorKind, message: str, *, retryable: bool = False) -> None:
        """Enqueue a normalized error for the next ``get_messages`` call."""
        self._messages.append(err(kind, message, retryable=retryable))

    def queue_reels(self, *results: Result[ReelPage]) -> None:
        """Enqueue raw ``get_reels`` ``Result`` values."""
        self._reels.extend(results)

    def seed_reels(self, *pages: ReelPage) -> None:
        """Enqueue successful reel pages."""
        self._reels.extend(ok(page) for page in pages)

    def fail_reels(self, kind: ErrorKind, message: str, *, retryable: bool = False) -> None:
        """Enqueue a normalized error for the next ``get_reels`` call."""
        self._reels.append(err(kind, message, retryable=retryable))

    def queue_live_streams(self, *results: Result[list[LiveStream]]) -> None:
        """Enqueue raw ``get_live_streams`` ``Result`` values."""
        self._live_streams.extend(results)

    def seed_live_streams(self, *batches: list[LiveStream]) -> None:
        """Enqueue successful ``get_live_streams`` responses."""
        self._live_streams.extend(ok(batch) for batch in batches)

    def fail_live_streams(self, kind: ErrorKind, message: str, *, retryable: bool = False) -> None:
        """Enqueue a normalized error for the next ``get_live_streams`` call."""
        self._live_streams.append(err(kind, message, retryable=retryable))

    # -- RestAdapter contract --------------------------------------------

    def get_feed(self, cursor: Cursor | None, limit: int) -> Result[FeedPage]:
        self.feed_requests.append((cursor, limit))
        if self._feed:
            return self._feed.popleft()
        return Ok(FeedPage(items=[], next_cursor=None))

    def get_thread(self, post_id: Id) -> Result[list[Post]]:
        self.thread_requests.append(post_id)
        if self._thread:
            return self._thread.popleft()
        return Ok([])

    def create_post(self, draft: PostDraft) -> Result[Post]:
        self.created_posts.append(draft)
        if self._create_post:
            return self._create_post.popleft()
        return err(ErrorKind.VALIDATION, "no create_post response seeded")

    def get_conversations(self) -> Result[list[Conversation]]:
        self.get_conversations_calls += 1
        if self._conversations:
            return self._conversations.popleft()
        return Ok([])

    def get_messages(
        self, conversation_id: Id, cursor: Cursor | None
    ) -> Result[MessagePage]:
        self.messages_requests.append((conversation_id, cursor))
        if self._messages:
            return self._messages.popleft()
        return Ok(MessagePage(items=[], next_cursor=None))

    def get_reels(self, cursor: Cursor | None, limit: int) -> Result[ReelPage]:
        self.reels_requests.append((cursor, limit))
        if self._reels:
            return self._reels.popleft()
        return Ok(ReelPage(items=[], next_cursor=None))

    def get_live_streams(self) -> Result[list[LiveStream]]:
        self.get_live_streams_calls += 1
        if self._live_streams:
            return self._live_streams.popleft()
        return Ok([])
