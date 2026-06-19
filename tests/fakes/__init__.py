"""Test-only fake Backend Integration Layer adapters.

In-memory fakes for the BIL contracts -- with controllable canned responses,
forced errors/timeouts, and inbound-event/signal injection -- so feature logic
can be built and tested now, before the concrete backend API spec is supplied.

Each fake subclasses its abstract BIL contract (so ``mypy --strict`` confirms
contract conformance) and is fully deterministic (no randomness, no real I/O):

* :class:`FakeRestAdapter` -- request/response endpoints (feed, thread, post,
  conversations, messages, reels, live streams).
* :class:`FakeRealtimeAdapter` -- connection state, subscriptions, outbound
  events, and inbound-event injection (drives ``on_event`` handlers).
* :class:`FakeSignalingAdapter` -- WebRTC offer/answer/ICE plus inbound-signal
  injection (drives ``on_signal`` handlers).
* :class:`FakeMediaUploadAdapter` -- uploads resolved to CDN-backed refs.
* :class:`FakeAuthManager` -- settable token, seedable refresh, and
  unauthorized-handler firing.
* :class:`FakeSubscription` -- the concrete, idempotent ``unsubscribe`` handle
  returned by the event-registration contracts.

IMPORTANT: These fakes are TEST-ONLY. The production runtime always uses real
adapters and never imports anything from this package (Requirement 3 -- no mock
or fabricated data in the runtime path).
"""

from __future__ import annotations

from tests.fakes.auth import FakeAuthManager
from tests.fakes.realtime import FakeRealtimeAdapter
from tests.fakes.rest import FakeRestAdapter
from tests.fakes.signaling import FakeSignalingAdapter
from tests.fakes.subscription import FakeSubscription
from tests.fakes.upload import FakeMediaUploadAdapter

__all__ = [
    "FakeAuthManager",
    "FakeMediaUploadAdapter",
    "FakeRealtimeAdapter",
    "FakeRestAdapter",
    "FakeSignalingAdapter",
    "FakeSubscription",
]
