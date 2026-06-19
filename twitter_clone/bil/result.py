"""Normalized typed ``Result`` / ``Error`` wrapper used by every BIL adapter.

Every Backend Integration Layer contract returns a ``Result[T]`` rather than
raising transport exceptions or returning ``None`` on failure. This gives
controllers a single, uniform, statically-typed way to branch on success vs.
failure (Requirement 2.5: *the BIL returns a normalized typed error result*).

The wrapper is a discriminated union of two frozen dataclasses:

* :class:`Ok` -- carries a success ``value`` of type ``T``.
* :class:`Err` -- carries a normalized :class:`AdapterError`.

``Result[T]`` is the public alias (``Ok[T] | Err``). Consumers branch with
structural pattern matching or with the :func:`is_ok` / :func:`is_err` type
guards::

    res = rest.get_feed(cursor, limit)
    match res:
        case Ok(page):
            render(page)
        case Err(error):
            show_error(error)

This module is pure standard library (``dataclasses``, ``enum``, ``typing``).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, unique
from typing import Generic, TypeGuard, TypeVar

T = TypeVar("T")


@unique
class ErrorKind(Enum):
    """Normalized category of a backend failure.

    The BIL maps transport- and backend-specific failures onto this closed set
    so controllers never depend on concrete HTTP status codes or SDK
    exception types.
    """

    NETWORK = "network"
    TIMEOUT = "timeout"
    UNAUTHORIZED = "unauthorized"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    VALIDATION = "validation"
    CONFLICT = "conflict"
    RATE_LIMITED = "rate_limited"
    SERVER = "server"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class AdapterError:
    """A normalized error returned by any BIL adapter.

    Attributes:
        kind: The normalized error category.
        message: A human-readable, non-sensitive description.
        status_code: The originating transport status code, if any (e.g. an
            HTTP status). ``None`` for non-HTTP transports.
        retryable: Whether the operation is safe to retry (drives the
            backoff / retry affordances described in the design).
    """

    kind: ErrorKind
    message: str
    status_code: int | None = None
    retryable: bool = False


@dataclass(frozen=True)
class Ok(Generic[T]):
    """A successful result carrying a value of type ``T``."""

    value: T


@dataclass(frozen=True)
class Err:
    """A failed result carrying a normalized :class:`AdapterError`."""

    error: AdapterError


# Public alias for the discriminated union returned by every adapter contract.
Result = Ok[T] | Err


def ok(value: T) -> Ok[T]:
    """Construct a successful :class:`Ok` result."""
    return Ok(value)


def err(
    kind: ErrorKind,
    message: str,
    *,
    status_code: int | None = None,
    retryable: bool = False,
) -> Err:
    """Construct a failed :class:`Err` result with a normalized error."""
    return Err(
        AdapterError(
            kind=kind,
            message=message,
            status_code=status_code,
            retryable=retryable,
        )
    )


def is_ok(result: Result[T]) -> TypeGuard[Ok[T]]:
    """Narrow a ``Result[T]`` to :class:`Ok` for the type checker."""
    return isinstance(result, Ok)


def is_err(result: Result[T]) -> TypeGuard[Err]:
    """Narrow a ``Result[T]`` to :class:`Err` for the type checker."""
    return isinstance(result, Err)
