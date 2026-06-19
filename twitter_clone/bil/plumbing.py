"""Shared BIL outbound request plumbing.

This module is the request-plumbing layer that every *concrete* Backend
Integration Layer adapter (built later, against the real user-supplied API)
will sit on top of. It is pure standard library and binds no transport: the
real network client is injected as a plain callable, so this layer can be
written and reasoned about before the concrete API spec arrives.

It provides three cross-cutting concerns that the design assigns to the BIL
("attach auth, retry/backoff, and error normalization to every call"):

* **Auth attachment (Requirements 2.4, 11.1).** Every outbound request carries
  the current :class:`~twitter_clone.bil.types.AuthToken` supplied by an
  injected auth provider. Because the real transport is not bound yet, an
  "outbound request" is modelled as a small :class:`RequestContext` /
  ``Authorization`` header builder rather than a concrete HTTP call.

* **Error normalization (Requirement 2.5).** :meth:`RequestPlumbing.execute`
  wraps an arbitrary operation callable, catches transport-style failures and
  timeouts, and maps them onto the closed :class:`~twitter_clone.bil.result.ErrorKind`
  set -- returning a typed :data:`~twitter_clone.bil.result.Result` (``Ok`` or
  ``Err``) instead of letting exceptions escape.

* **Token redaction (Requirement 11.4).** :class:`TokenRedactingFilter` scrubs
  the live token value -- and any ``Bearer`` credential -- from every log
  record at *all* levels, including debug. The raw token value is never logged
  by this layer.

The unauthorized path is integrated as well: when a normalized
:attr:`ErrorKind.UNAUTHORIZED` error occurs, the plumbing invokes the auth
provider's ``handle_unauthorized`` (which refreshes the token and pauses
dependent operations until the refresh completes) and transparently retries the
operation once with the refreshed token.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Protocol, TypeVar, runtime_checkable

from twitter_clone.bil.result import (
    AdapterError,
    Err,
    ErrorKind,
    Ok,
    Result,
)
from twitter_clone.bil.types import AuthToken

T = TypeVar("T")

#: Placeholder marker substituted for any redacted credential in log output.
REDACTED = "***"

#: The header name used to carry the bearer credential on outbound requests.
AUTHORIZATION_HEADER = "Authorization"

#: The auth scheme prefix for the ``Authorization`` header value.
BEARER_SCHEME = "Bearer"

# Matches a ``Bearer <credential>`` sequence so the credential can be scrubbed
# from log output even when the live token value is unknown to the filter.
_BEARER_RE = re.compile(r"(?i)\b(bearer)\s+\S+")


# ---------------------------------------------------------------------------
# Auth provider seam
# ---------------------------------------------------------------------------


@runtime_checkable
class AuthProvider(Protocol):
    """The slice of the Auth Manager the request plumbing depends on.

    ``TokenAuthManager`` satisfies this structurally. Keeping the plumbing's
    dependency to this narrow protocol (rather than the full concrete manager)
    keeps the layer testable and decoupled.
    """

    def current_token(self) -> AuthToken | None:
        """Return the current token, or ``None`` if not authenticated."""
        ...

    def handle_unauthorized(self) -> object:
        """Recover from an unauthorized response (refresh + pause dependents)."""
        ...

    def wait_until_ready(self, timeout: float | None = None) -> bool:
        """Block while a token refresh is in flight; return readiness."""
        ...

    def is_ready(self) -> bool:
        """Return whether operations may proceed (no refresh in flight)."""
        ...


# ---------------------------------------------------------------------------
# Outbound request abstraction
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RequestContext:
    """A transport-agnostic description of a single outbound request.

    The concrete transport (HTTP client, SDK call, ...) is bound later; this
    abstraction lets the plumbing attach the auth credential and other headers
    uniformly without depending on a real client. ``headers`` always reflects
    the credential attached at build time (Requirement 2.4).
    """

    method: str
    path: str
    headers: Mapping[str, str] = field(default_factory=dict)
    body: Any = None

    def with_header(self, name: str, value: str) -> RequestContext:
        """Return a copy of this context with ``name: value`` added/overwritten."""
        merged = dict(self.headers)
        merged[name] = value
        return replace(self, headers=merged)


def attach_token(
    headers: Mapping[str, str] | None, token: AuthToken | None
) -> dict[str, str]:
    """Return a headers dict with the bearer credential attached.

    When ``token`` is ``None`` (not yet authenticated) the ``Authorization``
    header is omitted rather than carrying an empty credential. The returned
    dict is a fresh copy; the input mapping is never mutated.
    """
    result: dict[str, str] = dict(headers or {})
    if token is not None:
        result[AUTHORIZATION_HEADER] = f"{BEARER_SCHEME} {token.value}"
    return result


# ---------------------------------------------------------------------------
# Transport-style exceptions (raised by concrete adapters, normalized here)
# ---------------------------------------------------------------------------


class TransportError(Exception):
    """Base class for transport-style failures raised by concrete adapters.

    Concrete adapters translate their SDK/client exceptions into these (or let
    the plumbing map well-known builtins); the plumbing then normalizes them
    into a typed :class:`~twitter_clone.bil.result.AdapterError`.
    """


class TransportTimeoutError(TransportError):
    """A request exceeded its deadline (maps to :attr:`ErrorKind.TIMEOUT`)."""


class TransportConnectionError(TransportError):
    """A network-level failure (maps to :attr:`ErrorKind.NETWORK`)."""


class TransportStatusError(TransportError):
    """A backend response carrying a non-success status code.

    The ``status_code`` drives normalization onto the closed ``ErrorKind`` set.
    """

    def __init__(self, status_code: int, message: str | None = None) -> None:
        super().__init__(message or f"backend returned status {status_code}")
        self.status_code = status_code


# ---------------------------------------------------------------------------
# Error normalization (Requirement 2.5)
# ---------------------------------------------------------------------------

# Status codes the plumbing knows how to categorize precisely.
_STATUS_KIND: dict[int, ErrorKind] = {
    400: ErrorKind.VALIDATION,
    401: ErrorKind.UNAUTHORIZED,
    403: ErrorKind.FORBIDDEN,
    404: ErrorKind.NOT_FOUND,
    408: ErrorKind.TIMEOUT,
    409: ErrorKind.CONFLICT,
    422: ErrorKind.VALIDATION,
    429: ErrorKind.RATE_LIMITED,
}

# Kinds whose underlying condition is transient and safe to retry.
_RETRYABLE_KINDS: frozenset[ErrorKind] = frozenset(
    {ErrorKind.NETWORK, ErrorKind.TIMEOUT, ErrorKind.RATE_LIMITED, ErrorKind.SERVER}
)


def kind_for_status(status_code: int) -> ErrorKind:
    """Map a transport status code onto a normalized :class:`ErrorKind`."""
    if status_code in _STATUS_KIND:
        return _STATUS_KIND[status_code]
    if 500 <= status_code <= 599:
        return ErrorKind.SERVER
    return ErrorKind.UNKNOWN


def normalize_exception(exc: BaseException) -> AdapterError:
    """Normalize any transport-style exception into a typed :class:`AdapterError`.

    Recognizes this layer's :class:`TransportError` hierarchy as well as the
    standard-library exceptions a transport is most likely to surface
    (``TimeoutError``, ``ConnectionError``/``OSError``). Anything unrecognized
    becomes :attr:`ErrorKind.UNKNOWN`. The message is the exception's own text,
    which carries no credential.
    """
    status_code: int | None = None
    if isinstance(exc, TransportStatusError):
        status_code = exc.status_code
        kind = kind_for_status(exc.status_code)
    elif isinstance(exc, (TransportTimeoutError, TimeoutError)):
        kind = ErrorKind.TIMEOUT
    elif isinstance(exc, (TransportConnectionError, ConnectionError, OSError)):
        kind = ErrorKind.NETWORK
    elif isinstance(exc, TransportError):
        kind = ErrorKind.NETWORK
    else:
        kind = ErrorKind.UNKNOWN

    message = str(exc) or exc.__class__.__name__
    return AdapterError(
        kind=kind,
        message=message,
        status_code=status_code,
        retryable=kind in _RETRYABLE_KINDS,
    )


# ---------------------------------------------------------------------------
# Token redaction logging (Requirement 11.4)
# ---------------------------------------------------------------------------


def redact_token(text: str, token_value: str | None) -> str:
    """Scrub the token value and any ``Bearer`` credential from ``text``.

    Two passes run unconditionally so the token is removed even when the live
    value is unknown to the caller:

    1. Replace every literal occurrence of ``token_value`` (when provided).
    2. Replace any ``Bearer <credential>`` sequence with ``Bearer ***``.
    """
    scrubbed = text
    if token_value:
        scrubbed = scrubbed.replace(token_value, REDACTED)
    return _BEARER_RE.sub(rf"\1 {REDACTED}", scrubbed)


class TokenRedactingFilter(logging.Filter):
    """A logging filter that removes the auth token from every log record.

    Attached to a logger/handler, it rewrites each record's fully-rendered
    message so the live token value (obtained from an injected source) and any
    ``Bearer`` credential are scrubbed before the record is emitted -- at *all*
    levels, including debug (Requirement 11.4).
    """

    def __init__(self, token_source: Callable[[], str | None]) -> None:
        super().__init__()
        self._token_source = token_source

    def filter(self, record: logging.LogRecord) -> bool:
        token_value = self._token_source()
        # Render args into the message now, then scrub and clear args so no
        # raw credential survives in the record's unformatted fields either.
        message = record.getMessage()
        record.msg = redact_token(message, token_value)
        record.args = ()
        return True


def token_source_from_provider(auth: AuthProvider) -> Callable[[], str | None]:
    """Build a token-value source for :class:`TokenRedactingFilter` from a provider."""

    def _source() -> str | None:
        token = auth.current_token()
        return token.value if token is not None else None

    return _source


def install_token_redaction(logger: logging.Logger, auth: AuthProvider) -> TokenRedactingFilter:
    """Attach a :class:`TokenRedactingFilter` to ``logger`` and return it.

    Idempotent with respect to its own filter type: a logger is never given two
    redaction filters by repeated calls.
    """
    for existing in logger.filters:
        if isinstance(existing, TokenRedactingFilter):
            return existing
    redaction = TokenRedactingFilter(token_source_from_provider(auth))
    logger.addFilter(redaction)
    return redaction


# ---------------------------------------------------------------------------
# Request plumbing
# ---------------------------------------------------------------------------


class RequestPlumbing:
    """Shared base for concrete BIL adapters.

    Bundles the three cross-cutting concerns every adapter needs: attaching the
    current auth token to outbound requests (Requirement 2.4/11.1), normalizing
    backend failures into typed results (Requirement 2.5), and ensuring the
    token is never logged (Requirement 11.4). The unauthorized recovery path is
    integrated through the injected auth provider.

    Args:
        auth: The auth provider supplying the current token and the
            unauthorized-recovery flow.
        logger: Optional logger; one named ``twitter_clone.bil`` is used by
            default. A redaction filter is installed on whichever logger is used.
    """

    def __init__(self, auth: AuthProvider, *, logger: logging.Logger | None = None) -> None:
        self._auth = auth
        self._log = logger if logger is not None else logging.getLogger("twitter_clone.bil")
        # Guarantee no raw token can ever reach a handler from this logger.
        install_token_redaction(self._log, auth)

    # -- auth attachment ----------------------------------------------------

    def authorized_headers(self, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        """Return headers carrying the current bearer credential plus ``extra``.

        Reads the token from the auth provider at call time so the freshest
        credential is always attached (Requirements 2.4, 11.1).
        """
        return attach_token(extra, self._auth.current_token())

    def build_request(
        self,
        method: str,
        path: str,
        *,
        headers: Mapping[str, str] | None = None,
        body: Any = None,
    ) -> RequestContext:
        """Construct a :class:`RequestContext` with the auth token attached.

        Pauses while a token refresh is in flight so the request is built with
        a valid credential rather than a stale/absent one.
        """
        self._auth.wait_until_ready()
        return RequestContext(
            method=method,
            path=path,
            headers=self.authorized_headers(headers),
            body=body,
        )

    # -- error normalization + unauthorized recovery ------------------------

    def execute(self, operation: Callable[[], T]) -> Result[T]:
        """Run ``operation`` and return a normalized :data:`Result`.

        The operation is a closure that performs the real (later-bound)
        transport call and returns its success value. This method:

        1. Pauses while a token refresh is in flight (so dependent operations
           wait for refresh -- Requirement 11.2 integration).
        2. Invokes the operation, catching transport-style failures/timeouts and
           normalizing them onto :class:`ErrorKind` (Requirement 2.5).
        3. On a normalized ``UNAUTHORIZED`` result, triggers the auth provider's
           unauthorized recovery (refresh + pause-until-ready) and retries the
           operation exactly once with the refreshed credential.

        Exceptions never escape: callers always receive ``Ok`` or ``Err``.
        """
        # Pause if a refresh is already underway before issuing the request.
        self._auth.wait_until_ready()

        result = self._invoke(operation)
        if isinstance(result, Err) and result.error.kind is ErrorKind.UNAUTHORIZED:
            # Refresh the token and pause dependent operations until it
            # completes, then retry the operation once with the new credential.
            self._auth.handle_unauthorized()
            self._auth.wait_until_ready()
            result = self._invoke(operation)
        return result

    def _invoke(self, operation: Callable[[], T]) -> Result[T]:
        """Invoke ``operation`` once, normalizing any raised exception."""
        try:
            value = operation()
        except Exception as exc:  # noqa: BLE001 - normalized into a typed Err
            error = normalize_exception(exc)
            # Logs the normalized error (never the token); the redaction filter
            # is a second line of defense should a credential ever appear here.
            self._log.debug("BIL operation failed: %s (%s)", error.message, error.kind.value)
            return Err(error)
        return Ok(value)
