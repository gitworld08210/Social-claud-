"""Concrete subscription handle shared by the realtime, signaling, and auth fakes.

The BIL contracts (``RealtimeAdapter.on_event``, ``SignalingAdapter.on_signal``,
``AuthManager.on_unauthorized``) return a
:class:`~twitter_clone.bil.types.Subscription` -- a structural ``Protocol`` whose
sole requirement is an idempotent :meth:`unsubscribe`. :class:`FakeSubscription`
is the test-only concrete implementation: it invokes a detach callback exactly
once, no matter how many times :meth:`unsubscribe` is called.

TEST-ONLY: never imported by production code (Requirement 3).
"""

from __future__ import annotations

from collections.abc import Callable


class FakeSubscription:
    """A concrete, idempotent unsubscribe handle.

    Structurally satisfies :class:`twitter_clone.bil.types.Subscription`.

    Args:
        on_unsubscribe: Optional callback invoked the first time
            :meth:`unsubscribe` is called (e.g. to detach a handler from the
            fake's handler list). Subsequent calls are no-ops.
    """

    def __init__(self, on_unsubscribe: Callable[[], None] | None = None) -> None:
        self._on_unsubscribe = on_unsubscribe
        #: ``True`` until :meth:`unsubscribe` is first called; lets tests assert
        #: whether a handler is still attached.
        self.active = True

    def unsubscribe(self) -> None:
        """Detach the registered handler. Idempotent -- safe to call repeatedly."""
        if not self.active:
            return
        self.active = False
        if self._on_unsubscribe is not None:
            self._on_unsubscribe()
