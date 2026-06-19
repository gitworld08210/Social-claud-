"""In-memory fake :class:`~twitter_clone.bil.adapters.AuthManager`.

A deterministic, test-only implementation of the auth/token contract. It holds
a settable current token, lets tests seed refresh outcomes, and lets tests fire
the registered ``on_unauthorized`` handlers to simulate a 401 from any adapter
(Requirement 11.2).

Controlling the fake from a test
--------------------------------
* **Current token** -- construct with ``FakeAuthManager(AuthToken("t"))`` or
  call :meth:`set_token` / :meth:`clear_token`. ``current_token`` returns it.
* **Refresh** -- ``seed_refresh(AuthToken(...))`` enqueues successful refreshes
  (and updates the current token on success); ``fail_refresh(...)`` forces a
  refresh failure so a test can assert routing to re-login. With an empty queue
  refresh mints a deterministic ``token-{n}`` and adopts it.
* **Unauthorized** -- :meth:`trigger_unauthorized` invokes every handler
  registered via ``on_unauthorized``.
* **Assertions** -- inspect ``refresh_calls`` and ``current_token_calls``.

TEST-ONLY: never imported by production code (Requirement 3).
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable

from tests.fakes.subscription import FakeSubscription
from twitter_clone.bil.adapters import AuthManager
from twitter_clone.bil.result import ErrorKind, Ok, Result, err
from twitter_clone.bil.types import AuthToken, Subscription


class FakeAuthManager(AuthManager):
    """Deterministic in-memory fake of :class:`AuthManager`."""

    def __init__(self, initial_token: AuthToken | None = None) -> None:
        self._token: AuthToken | None = initial_token
        #: Number of ``current_token`` calls (e.g. assert token attachment).
        self.current_token_calls: int = 0
        #: Number of ``refresh`` calls.
        self.refresh_calls: int = 0

        self._refresh: deque[Result[AuthToken]] = deque()
        self._handlers: list[Callable[[], None]] = []
        self._token_seq = 0

    # -- scenario helpers ------------------------------------------------

    def set_token(self, token: AuthToken) -> None:
        """Set the current token returned by ``current_token``."""
        self._token = token

    def clear_token(self) -> None:
        """Clear the current token (simulate an unauthenticated state)."""
        self._token = None

    def queue_refresh(self, *results: Result[AuthToken]) -> None:
        """Enqueue raw ``refresh`` ``Result`` values, returned in order."""
        self._refresh.extend(results)

    def seed_refresh(self, *tokens: AuthToken) -> None:
        """Enqueue successful refresh tokens for upcoming ``refresh`` calls."""
        self._refresh.extend(Ok(token) for token in tokens)

    def fail_refresh(self, kind: ErrorKind, message: str, *, retryable: bool = False) -> None:
        """Force the next ``refresh`` to fail (e.g. to route to re-login)."""
        self._refresh.append(err(kind, message, retryable=retryable))

    def trigger_unauthorized(self) -> None:
        """Invoke every handler registered via ``on_unauthorized``."""
        for handler in list(self._handlers):
            handler()

    @property
    def handler_count(self) -> int:
        """Number of currently attached unauthorized handlers."""
        return len(self._handlers)

    # -- AuthManager contract --------------------------------------------

    def current_token(self) -> AuthToken | None:
        self.current_token_calls += 1
        return self._token

    def refresh(self) -> Result[AuthToken]:
        self.refresh_calls += 1
        if self._refresh:
            result = self._refresh.popleft()
        else:
            self._token_seq += 1
            result = Ok(AuthToken(value=f"token-{self._token_seq}"))
        if isinstance(result, Ok):
            self._token = result.value
        return result

    def on_unauthorized(self, handler: Callable[[], None]) -> Subscription:
        self._handlers.append(handler)

        def _detach() -> None:
            if handler in self._handlers:
                self._handlers.remove(handler)

        return FakeSubscription(_detach)
