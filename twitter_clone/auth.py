"""Concrete Auth Manager implementation.

This is the production client-side implementation of the
:class:`twitter_clone.bil.adapters.AuthManager` contract. It holds the current
authentication token, refreshes it through an **injected** token-refresh
strategy, and coordinates the unauthorized-recovery flow that every Backend
Integration Layer adapter relies on.

Design notes
------------

* **Dependency injection of the refresh.** The concrete token endpoint is part
  of the real, user-provided backend spec, which has not been supplied yet.
  Rather than hard-code or fabricate a token, this manager is constructed with
  a ``refresh_strategy`` callable returning a normalized
  :data:`~twitter_clone.bil.result.Result`. When the real API arrives, only the
  injected strategy changes -- this orchestration logic stays the same.

* **Pause-until-refresh (Requirement 11.2).** When an adapter observes an
  unauthorized response it calls :meth:`handle_unauthorized`. That method
  *closes a gate* (a :class:`threading.Event`) before starting the refresh and
  *reopens* it once the refresh completes. Dependent operations (e.g. the BIL
  outbound request plumbing built in task 3.2) check the gate via
  :meth:`wait_until_ready` / :meth:`is_ready` and pause until the refresh
  finishes. Concurrent unauthorized responses collapse into a single in-flight
  refresh (single-flight): late callers wait on the same gate and observe the
  shared outcome instead of triggering duplicate refreshes.

* **Re-login routing (Requirement 11.3).** If the refresh fails, the manager
  routes the user back to re-login by invoking the injected ``relogin_router``
  callback. The gate is always reopened afterwards so the application does not
  deadlock waiting on a refresh that will never succeed.

* **Token never logged (Requirement 11.4).** This module never logs the token
  value. :class:`~twitter_clone.bil.types.AuthToken` additionally redacts its
  ``__repr__``, so even incidental string interpolation cannot leak it.

The companion outbound request plumbing (task 3.2) consumes this manager
through :meth:`current_token` (to attach the token) and the unauthorized hook
(:meth:`handle_unauthorized` / :meth:`on_unauthorized`); the contract here is
deliberately shaped so that integration requires no changes to this module.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable

from twitter_clone.bil.adapters import AuthManager
from twitter_clone.bil.result import ErrorKind, Result, err, is_ok
from twitter_clone.bil.types import AuthToken, Subscription

#: Injected strategy that obtains a refreshed token from the (real) backend.
#: Returns a normalized ``Result`` so failures stay typed rather than raising.
TokenRefreshStrategy = Callable[[], Result[AuthToken]]

#: Callback that routes the user back to re-login when a refresh fails.
ReloginRouter = Callable[[], None]

#: Observer invoked whenever an unauthorized response is detected.
UnauthorizedHandler = Callable[[], None]


class _HandlerSubscription:
    """Idempotent unsubscribe handle satisfying the :class:`Subscription` protocol.

    Wraps an ``unregister`` callable and guarantees it runs at most once, so
    callers may invoke :meth:`unsubscribe` repeatedly without side effects.
    """

    def __init__(self, unregister: Callable[[], None]) -> None:
        self._unregister = unregister
        self._active = True

    def unsubscribe(self) -> None:
        """Detach the registered handler. Safe to call more than once."""
        if self._active:
            self._active = False
            self._unregister()


class TokenAuthManager(AuthManager):
    """Holds the auth token and orchestrates refresh + unauthorized recovery.

    Args:
        refresh_strategy: Injected callable that fetches a refreshed token from
            the backend and returns a normalized ``Result[AuthToken]``. The real
            token endpoint is bound here later; nothing is fabricated.
        initial_token: The token obtained at login, if already available.
        relogin_router: Callback invoked when a refresh fails, to route the user
            back to re-login (Requirement 11.3). Optional; if omitted, refresh
            failure still reopens the gate and notifies any other observers.
    """

    def __init__(
        self,
        refresh_strategy: TokenRefreshStrategy,
        *,
        initial_token: AuthToken | None = None,
        relogin_router: ReloginRouter | None = None,
    ) -> None:
        self._refresh_strategy = refresh_strategy
        self._relogin_router = relogin_router
        self._token: AuthToken | None = initial_token

        # Re-entrant lock guarding mutable state (_token, _refreshing,
        # _last_result, and the handler list).
        self._lock = threading.RLock()

        # The pause-until-refresh gate. SET == operations may proceed;
        # CLEARED == a refresh is in flight and dependent operations must wait.
        # It starts open (set) because no refresh is in progress at construction.
        self._gate = threading.Event()
        self._gate.set()

        # Single-flight bookkeeping for concurrent unauthorized responses.
        self._refreshing = False
        self._last_result: Result[AuthToken] | None = None

        # Observers notified the moment an unauthorized response is detected.
        self._unauthorized_handlers: list[UnauthorizedHandler] = []

    # ------------------------------------------------------------------
    # AuthManager contract
    # ------------------------------------------------------------------

    def current_token(self) -> AuthToken | None:
        """Return the currently held token, or ``None`` if not authenticated.

        Used by every BIL adapter to attach the token to outbound requests
        (Requirement 11.1).
        """
        with self._lock:
            return self._token

    def refresh(self) -> Result[AuthToken]:
        """Obtain a refreshed token via the injected strategy.

        On success the new token is stored and becomes the value returned by
        :meth:`current_token`; on failure the held token is left unchanged. The
        normalized ``Result`` is returned either way (the token is never
        fabricated).
        """
        result = self._refresh_strategy()
        if is_ok(result):
            with self._lock:
                self._token = result.value
        return result

    def on_unauthorized(self, handler: Callable[[], None]) -> Subscription:
        """Register a handler invoked when an unauthorized response is detected.

        Returns a :class:`Subscription` whose ``unsubscribe`` detaches the
        handler (idempotently).
        """
        with self._lock:
            self._unauthorized_handlers.append(handler)

        def _unregister() -> None:
            with self._lock:
                with contextlib.suppress(ValueError):
                    self._unauthorized_handlers.remove(handler)

        return _HandlerSubscription(_unregister)

    # ------------------------------------------------------------------
    # Unauthorized recovery flow (Requirements 11.2, 11.3)
    # ------------------------------------------------------------------

    def handle_unauthorized(self) -> Result[AuthToken]:
        """Recover from an unauthorized response.

        Requests a token refresh while *pausing dependent operations* until the
        refresh completes (Requirement 11.2). Concurrent calls collapse into a
        single in-flight refresh: the first caller performs the refresh while
        any others wait on the gate and receive the shared outcome. If the
        refresh fails, the user is routed to re-login (Requirement 11.3).

        Returns:
            The ``Result`` of the refresh attempt.
        """
        self._notify_unauthorized()

        with self._lock:
            owner = not self._refreshing
            if owner:
                # Claim the refresh and close the gate so dependent operations
                # pause until it completes.
                self._refreshing = True
                self._gate.clear()

        if not owner:
            # A refresh is already in flight; pause until it finishes and then
            # report its shared outcome instead of starting a second refresh.
            self._gate.wait()
            with self._lock:
                shared = self._last_result
            if shared is not None:
                return shared
            return err(ErrorKind.UNAUTHORIZED, "token refresh did not complete")

        # This caller owns the refresh.
        try:
            result = self.refresh()
            with self._lock:
                self._last_result = result
        finally:
            # Always reopen the gate so dependent operations are never left
            # paused indefinitely, even if the refresh raised.
            with self._lock:
                self._refreshing = False
            self._gate.set()

        if not is_ok(result):
            self._route_to_relogin()
        return result

    def wait_until_ready(self, timeout: float | None = None) -> bool:
        """Block until no refresh is in flight (the gate is open).

        Dependent operations (e.g. the BIL outbound request plumbing) call this
        before issuing a request so they pause while a refresh is underway.

        Args:
            timeout: Maximum seconds to wait, or ``None`` to wait indefinitely.

        Returns:
            ``True`` if the gate is open, ``False`` if the wait timed out.
        """
        return self._gate.wait(timeout)

    def is_ready(self) -> bool:
        """Return whether operations may proceed (no refresh in flight)."""
        return self._gate.is_set()

    @property
    def is_refreshing(self) -> bool:
        """Return whether a token refresh is currently in flight."""
        with self._lock:
            return self._refreshing

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _notify_unauthorized(self) -> None:
        """Invoke every registered unauthorized observer on a stable snapshot."""
        with self._lock:
            handlers = tuple(self._unauthorized_handlers)
        for handler in handlers:
            handler()

    def _route_to_relogin(self) -> None:
        """Route the user back to re-login after a failed refresh."""
        if self._relogin_router is not None:
            self._relogin_router()
