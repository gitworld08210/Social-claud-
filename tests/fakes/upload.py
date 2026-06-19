"""In-memory fake :class:`~twitter_clone.bil.adapters.MediaUploadAdapter`.

A deterministic, test-only implementation of the media upload contract. It
records every uploaded blob and, by default, resolves each upload to a stable
CDN-backed :class:`~twitter_clone.domain.models.MediaRef` (Requirement 13.1:
uploads return a CDN-backed ref). Tests can seed specific refs or force an
interruption error (Requirement 13.2).

Controlling the fake from a test
--------------------------------
* **Canned refs** -- ``seed_ref(MediaRef(...))`` enqueues successful results;
  ``queue_upload(ok(...) | err(...))`` enqueues raw results.
* **Forced failure** -- ``fail_upload(ErrorKind.NETWORK, "interrupted")`` makes
  the next ``upload`` return a normalized error so a test can assert the draft
  is retained and the attachment marked failed.
* **Default** -- with an empty queue, ``upload`` returns a deterministic CDN
  ref at ``https://cdn.fake.test/media/{n}`` echoing the blob's mime type.
* **Assertions** -- inspect ``uploads`` (``(MediaBlob, MediaKind)`` per call).

TEST-ONLY: never imported by production code (Requirement 3).
"""

from __future__ import annotations

from collections import deque

from twitter_clone.bil.adapters import MediaUploadAdapter
from twitter_clone.bil.result import ErrorKind, Ok, Result, err
from twitter_clone.bil.types import MediaBlob, MediaKind
from twitter_clone.domain.models import MediaRef

#: Host used for deterministic defaulted CDN references.
_CDN_HOST = "https://cdn.fake.test/media"


class FakeMediaUploadAdapter(MediaUploadAdapter):
    """Deterministic in-memory fake of :class:`MediaUploadAdapter`."""

    def __init__(self) -> None:
        #: ``(blob, kind)`` for each ``upload`` call, in order.
        self.uploads: list[tuple[MediaBlob, MediaKind]] = []
        self._results: deque[Result[MediaRef]] = deque()
        self._ref_seq = 0

    # -- seeding / scenario helpers --------------------------------------

    def queue_upload(self, *results: Result[MediaRef]) -> None:
        """Enqueue raw ``upload`` ``Result`` values, returned in order."""
        self._results.extend(results)

    def seed_ref(self, *refs: MediaRef) -> None:
        """Enqueue successful media references for upcoming uploads."""
        self._results.extend(Ok(ref) for ref in refs)

    def fail_upload(self, kind: ErrorKind, message: str, *, retryable: bool = True) -> None:
        """Force the next ``upload`` to fail (e.g. an interrupted upload)."""
        self._results.append(err(kind, message, retryable=retryable))

    # -- MediaUploadAdapter contract -------------------------------------

    def upload(self, media: MediaBlob, kind: MediaKind) -> Result[MediaRef]:
        self.uploads.append((media, kind))
        if self._results:
            return self._results.popleft()
        self._ref_seq += 1
        return Ok(
            MediaRef(
                url=f"{_CDN_HOST}/{self._ref_seq}",
                mime_type=media.mime_type,
            )
        )
