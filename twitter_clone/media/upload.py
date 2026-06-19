"""Media upload coordinator and draft/attachment state (Requirement 13).

The Media Upload Adapter contract
(:class:`~twitter_clone.bil.adapters.MediaUploadAdapter`) is the single boundary
through which a local :class:`~twitter_clone.bil.types.MediaBlob` is turned into
a backend/CDN-resolved :class:`~twitter_clone.domain.models.MediaRef`. The real
transport (object storage + CDN) is *not bound yet*, so this module never talks
to the network and never fabricates a ``MediaRef`` out of thin air. Instead it
depends on an injected :data:`Uploader` *strategy* -- a callable the real
backend binds later -- so that on success the returned ``MediaRef`` always
originates from the (injected) backend uploader (Requirement 3.2: rendered media
is never a client-fabricated blob).

Two concerns are implemented here:

* **Upload a valid blob** (Requirement 13.1): a blob whose ``size`` is greater
  than zero and whose ``kind`` is allowed is uploaded via the injected strategy,
  and the strategy's CDN-backed ``MediaRef`` is returned. Invalid input is
  rejected with a normalized ``Err`` of kind
  :attr:`~twitter_clone.bil.result.ErrorKind.VALIDATION` and no upload attempt.

* **Interruption handling** (Requirement 13.2): if an in-flight upload is
  interrupted -- the strategy raises (e.g. :class:`UploadInterrupted` or any
  transport error) or returns an ``Err`` -- the coordinator retains the draft
  (the original :class:`MediaBlob` is kept on the :class:`Attachment`) and marks
  the attachment :attr:`AttachmentStatus.FAILED`, so the user can retry without
  re-composing the attachment.

The :class:`Attachment` is the draft state object: it carries the retained blob,
its kind, a lifecycle status (``PENDING`` -> ``UPLOADED`` / ``FAILED``), and the
resolved ``MediaRef`` once (and only once) the upload succeeds.

This module is pure standard library (``dataclasses``, ``enum``, ``typing``).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum, unique

from twitter_clone.bil.adapters import MediaUploadAdapter
from twitter_clone.bil.result import Err, ErrorKind, Ok, Result, err
from twitter_clone.bil.types import MediaBlob, MediaKind
from twitter_clone.domain.models import MediaRef

#: A backend upload strategy: given a local blob and its kind, resolve it to a
#: backend/CDN-backed :class:`MediaRef`. The real backend binds a concrete
#: implementation later; tests inject a fake. The strategy may signal an
#: interruption either by returning an ``Err`` or by raising
#: :class:`UploadInterrupted` (or any transport exception).
Uploader = Callable[[MediaBlob, MediaKind], Result[MediaRef]]

#: The media kinds accepted for upload by default (every defined ``MediaKind``).
DEFAULT_ALLOWED_KINDS: frozenset[MediaKind] = frozenset(MediaKind)


class UploadInterrupted(Exception):
    """Raised by an :data:`Uploader` strategy when an upload is interrupted.

    A coordinator treats this -- and any other exception raised by the strategy
    -- as an interruption: the draft is retained and the attachment is marked
    :attr:`AttachmentStatus.FAILED` (Requirement 13.2).
    """


@unique
class AttachmentStatus(Enum):
    """Lifecycle of a media :class:`Attachment`.

    ``PENDING`` -> the draft is composed and awaiting (or undergoing) upload.
    ``UPLOADED`` -> the upload succeeded and a CDN-backed ``MediaRef`` is bound.
    ``FAILED``   -> the upload was interrupted; the draft is retained for retry.
    """

    PENDING = "pending"
    UPLOADED = "uploaded"
    FAILED = "failed"


@dataclass
class Attachment:
    """A media attachment draft and its upload lifecycle state.

    The :attr:`blob` is the retained *draft*: it is never discarded on failure,
    so an interrupted upload (Requirement 13.2) can be retried from the same
    attachment. :attr:`media_ref` is populated only after a successful upload
    and is always sourced from the injected backend strategy (never fabricated).
    """

    blob: MediaBlob
    kind: MediaKind
    status: AttachmentStatus = AttachmentStatus.PENDING
    media_ref: MediaRef | None = field(default=None)

    @property
    def is_failed(self) -> bool:
        """Whether this attachment's last upload attempt was interrupted."""
        return self.status == AttachmentStatus.FAILED

    @property
    def is_uploaded(self) -> bool:
        """Whether this attachment resolved to a backend/CDN ``MediaRef``."""
        return self.status == AttachmentStatus.UPLOADED


class UploadCoordinator:
    """Coordinates media uploads through an injected backend strategy.

    The coordinator owns the draft :class:`Attachment` objects and mediates
    every upload through the injected :data:`Uploader`. It implements the two
    media-upload concerns:

    * :meth:`upload` -- validate the blob, then (on a valid blob) perform the
      upload and return the strategy's CDN-backed ``MediaRef`` (Requirement
      13.1); reject invalid input with a normalized ``VALIDATION`` error.
    * Interruption handling -- on a raised or ``Err`` result from the strategy,
      retain the draft and mark the attachment ``FAILED`` (Requirement 13.2).

    Args:
        uploader: The backend upload strategy. Injected so the real adapter is
            bound in production and a fake is bound in tests.
        allowed_kinds: The set of accepted media kinds. Defaults to every
            defined :class:`MediaKind`.
    """

    def __init__(
        self,
        uploader: Uploader,
        *,
        allowed_kinds: frozenset[MediaKind] = DEFAULT_ALLOWED_KINDS,
    ) -> None:
        self._uploader: Uploader = uploader
        self._allowed_kinds: frozenset[MediaKind] = allowed_kinds
        #: Every attachment the coordinator has created, in order. Failed
        #: attachments remain here with their draft retained for retry.
        self.attachments: list[Attachment] = []

    # ------------------------------------------------------------------ #
    # Read-only views                                                    #
    # ------------------------------------------------------------------ #

    @property
    def failed_attachments(self) -> list[Attachment]:
        """Attachments whose upload was interrupted (draft retained, Req 13.2)."""
        return [a for a in self.attachments if a.is_failed]

    def is_allowed(self, kind: MediaKind) -> bool:
        """Whether ``kind`` is an accepted upload kind."""
        return kind in self._allowed_kinds

    # ------------------------------------------------------------------ #
    # Upload                                                             #
    # ------------------------------------------------------------------ #

    def upload(self, media: MediaBlob, kind: MediaKind) -> Result[MediaRef]:
        """Validate then upload ``media``, returning a CDN-backed ``MediaRef``.

        Behavior:

        * **Validation** (precondition of Requirement 13.1): if ``media.size``
          is not greater than zero, or ``kind`` is not allowed, no upload is
          attempted, no attachment is created, and a normalized
          :attr:`~twitter_clone.bil.result.ErrorKind.VALIDATION` ``Err`` is
          returned.
        * **Valid blob** (Requirement 13.1): a ``PENDING`` :class:`Attachment`
          is created (retaining the draft), the upload is performed via the
          injected strategy, and on success the attachment becomes ``UPLOADED``
          with the strategy's CDN-backed ``MediaRef``, which is returned.
        * **Interruption** (Requirement 13.2): if the strategy raises or returns
          an ``Err``, the draft is retained and the attachment is marked
          ``FAILED``; the normalized error is returned.

        Returns:
            ``Ok(MediaRef)`` from the backend strategy on success, otherwise a
            normalized ``Err``.
        """
        invalid = self._validate(media, kind)
        if invalid is not None:
            return invalid

        attachment = Attachment(blob=media, kind=kind, status=AttachmentStatus.PENDING)
        self.attachments.append(attachment)
        return self._run_upload(attachment)

    def retry(self, attachment: Attachment) -> Result[MediaRef]:
        """Re-attempt an upload for a previously failed attachment.

        The retained draft (:attr:`Attachment.blob`) is reused, so no
        re-composition is needed (Requirement 13.2). An already-uploaded
        attachment is returned as-is without re-uploading.

        Raises:
            ValueError: If ``attachment`` is not managed by this coordinator.
        """
        if attachment not in self.attachments:
            raise ValueError("attachment is not managed by this coordinator")
        if attachment.is_uploaded and attachment.media_ref is not None:
            return Ok(attachment.media_ref)
        attachment.status = AttachmentStatus.PENDING
        return self._run_upload(attachment)

    # ------------------------------------------------------------------ #
    # Internals                                                          #
    # ------------------------------------------------------------------ #

    def _validate(self, media: MediaBlob, kind: MediaKind) -> Err | None:
        """Return a normalized ``VALIDATION`` error, or ``None`` if valid.

        A blob is valid iff its ``size`` is greater than zero AND its ``kind``
        is allowed (the precondition of Requirement 13.1).
        """
        if media.size <= 0:
            return err(
                ErrorKind.VALIDATION,
                "media blob size must be greater than zero",
            )
        if not self.is_allowed(kind):
            return err(
                ErrorKind.VALIDATION,
                f"media kind {kind.value!r} is not allowed for upload",
            )
        return None

    def _run_upload(self, attachment: Attachment) -> Result[MediaRef]:
        """Drive the injected strategy and reconcile the attachment state.

        On success the attachment is marked ``UPLOADED`` and bound to the
        strategy's ``MediaRef``. On an interruption -- a raised exception or an
        ``Err`` result -- the draft is retained and the attachment is marked
        ``FAILED`` (Requirement 13.2).
        """
        try:
            result = self._uploader(attachment.blob, attachment.kind)
        except Exception as exc:  # noqa: BLE001 - any raise is an interruption
            # Interruption signaled by a raise: retain the draft, mark failed.
            attachment.status = AttachmentStatus.FAILED
            return err(
                ErrorKind.NETWORK,
                f"media upload interrupted: {exc}",
                retryable=True,
            )

        match result:
            case Ok(ref):
                # Req 13.1: success resolves to the backend/CDN-backed ref.
                attachment.status = AttachmentStatus.UPLOADED
                attachment.media_ref = ref
                return result
            case Err(_):
                # Req 13.2: interruption signaled by an Err result. The draft
                # (attachment.blob) is retained; mark the attachment failed.
                attachment.status = AttachmentStatus.FAILED
                return result


class StrategyMediaUploadAdapter(MediaUploadAdapter):
    """A thin concrete :class:`MediaUploadAdapter` over an injected strategy.

    Demonstrates that the BIL contract is satisfiable without any real network:
    it simply delegates to an :class:`UploadCoordinator` (and therefore to the
    injected :data:`Uploader`). The real adapter binds a concrete network-backed
    strategy later; this class fabricates nothing on its own.
    """

    def __init__(
        self,
        uploader: Uploader,
        *,
        allowed_kinds: frozenset[MediaKind] = DEFAULT_ALLOWED_KINDS,
    ) -> None:
        self._coordinator = UploadCoordinator(uploader, allowed_kinds=allowed_kinds)

    @property
    def coordinator(self) -> UploadCoordinator:
        """The underlying coordinator (exposes attachment/draft state)."""
        return self._coordinator

    def upload(self, media: MediaBlob, kind: MediaKind) -> Result[MediaRef]:
        return self._coordinator.upload(media, kind)
