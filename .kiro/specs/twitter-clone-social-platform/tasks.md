# Implementation Plan: Twitter Clone Social Platform

## Overview

Convert the feature design into a series of incremental coding steps in **Python**, using **Hypothesis** for property-based tests. Each step builds on the previous and ends with wiring everything together — no orphaned code.

The application is a client backed by a **real, user-provided backend** whose concrete API spec has not yet been supplied. Therefore:

- All backend interaction goes through the **Backend Integration Layer (BIL)** contracts. Concrete adapter implementations are bound to the real API later.
- Feature logic, controllers, state models, the realtime event bus, and UI binding logic are built and tested **now** against **test-only fake adapters**. Fakes live in the test tree only — the production runtime always uses real adapters and never ships fakes or mock data (Requirement 3).
- The 24 correctness properties (conceptually grounded in P1–P7) are encoded as Hypothesis property-based tests, placed close to the code they validate.

## Tasks

- [x] 1. Set up project structure and core domain models
  - Create the package layout: `domain/`, `bil/` (contracts), `controllers/`, `realtime/`, `media/`, `ui/`, and a separate `tests/` tree (with `tests/fakes/` for test-only adapters)
  - Define domain models as typed dataclasses: `User`, `Post`, `FeedPage`, `Reel`, `Conversation`, `Message` (with `localId`/`id`, `Message_Status` enum), `LiveStream` (state enum), `Call` (kind + `Call_State` enum), `MediaRef`, `Cursor`
  - Encode validation rules: `Post.text` within configured limit and a Post must have non-empty text OR >=1 media; `Message.status` advancement order Pending→Sent→Delivered→Read with Failed only from Pending; `Cursor` treated as opaque/backend-defined
  - Set up the Hypothesis testing framework and shared strategies (generators) for the domain models
  - _Requirements: 2.1, 3.1_

  - [ ]* 1.1 Write unit tests for domain model validation rules
    - Test Post text-limit and "text or media required" rule; test the Message status-advancement guard (legal advances and rejected regressions)
    - _Requirements: 6.6_

- [ ] 2. Define BIL contracts, payload mapping, and test-only fake adapters
  - [x] 2.1 Define BIL interface contracts
    - Define abstract base classes for `RestAdapter`, `RealtimeAdapter`, `SignalingAdapter`, `MediaUploadAdapter`, `AuthManager` matching the design's interfaces (feed, thread, post create, conversations, messages, reels, live streams, realtime events, signaling, upload, auth)
    - Define the normalized typed `Result`/`Error` wrapper used by all adapters
    - _Requirements: 2.1, 2.2_

  - [ ] 2.2 Implement wire <-> domain payload encode/decode
    - Implement encoders/decoders that convert wire payloads into domain models and back for every BIL contract (placeholder wire shapes, to be bound to the real spec later)
    - _Requirements: 2.3_

  - [ ]* 2.3 Write property test for BIL payload round-trip
    - **Property 13: BIL payload round-trip** — encoding a valid domain model to wire and decoding back yields an equivalent domain model
    - **Validates: Requirements 2.3**

  - [ ] 2.4 Implement test-only fake BIL adapters
    - Implement in-memory fakes for all five contracts under `tests/fakes/`, with controllable responses, errors, timeouts, and inbound-event injection; document that fakes are test-only and never imported by production code
    - _Requirements: 2.2_

- [ ] 3. Implement Auth Manager and BIL request plumbing
  - [ ] 3.1 Implement Auth Manager
    - Implement `currentToken`, `refresh`, `onUnauthorized`; on unauthorized, request refresh and pause dependent operations until refresh completes; on refresh failure, route to re-login
    - _Requirements: 11.1, 11.2, 11.3_

  - [ ] 3.2 Implement BIL outbound request plumbing
    - Add a shared adapter base that attaches the current Auth_Token to every outbound request, normalizes backend errors/timeouts into typed error results, and redacts the token from all log output (including debug level)
    - _Requirements: 2.4, 2.5, 11.4_

  - [ ]* 3.3 Write property test for auth token attachment
    - **Property 14: Auth token attachment** — every outbound BIL request carries the current Auth_Token from the Auth_Manager
    - **Validates: Requirements 2.4, 11.1**

  - [ ]* 3.4 Write property test for error normalization
    - **Property 15: Error normalization** — any backend failure or timeout yields a normalized typed error result
    - **Validates: Requirements 2.5**

  - [ ]* 3.5 Write property test for token-never-logged
    - **Property 19: Token never logged** — for any logged event at any level, serialized log output does not contain the Auth_Token
    - **Validates: Requirements 11.4**

- [ ] 4. Implement Feed Controller (infinite scroll, cursor pagination, dedup)
  - [ ] 4.1 Implement Feed Controller and `loadNextFeedPage`
    - Maintain ordered items, `seenIds`, `cursor`, `atEnd`, `loading`, `error`; append only posts whose id is not already loaded; set cursor to page's next cursor; mark exhausted when next cursor is null; guard against requests while loading or exhausted; retain timeline and expose error state on failure; trigger next page within prefetch threshold
    - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.7_

  - [ ]* 4.2 Write property test for feed deduplication
    - **Property 1: Feed deduplication** — across sequences of pages with overlapping ids, the loaded timeline has no duplicate post ids
    - **Validates: Requirements 4.2**

  - [ ]* 4.3 Write property test for cursor-driven termination
    - **Property 2: Cursor-driven termination** — active cursor becomes the page's next cursor; exhausted iff next cursor is null
    - **Validates: Requirements 4.3, 4.4**

  - [ ]* 4.4 Write property test for pagination guard invariants
    - **Property 3: Pagination guard invariants** — when exhausted or a request is in flight, a scroll trigger starts no new request
    - **Validates: Requirements 4.5, 4.7**

  - [ ]* 4.5 Write unit tests for feed error handling
    - Verify the previously loaded timeline is retained and an error state is exposed on page-request failure
    - _Requirements: 4.6_

- [ ] 5. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [ ] 6. Implement Reels Controller + Media Engine playback
  - [ ] 6.1 Implement Reels loading, pagination, and impression reporting
    - Request a reels page through the BIL on open; request next page within prefetch threshold while not exhausted using the current cursor; report a view impression through the BIL when a reel has been viewed
    - _Requirements: 5.1, 5.6, 5.7_

  - [ ] 6.2 Implement playback focus and window management
    - On focus change: autoplay the focused reel only if the user has not manually paused it; pause the previously focused reel so at most one plays; **restart playback from the beginning when the focused reel reaches its end and was not manually paused (repeat-on-completion)**; preload immediate neighbors and release players for reels outside the active window
    - _Requirements: 5.2, 5.3, 5.4, 5.5_

  - [ ]* 6.3 Write property test for autoplay respecting manual pause
    - **Property 21: Reel autoplay respects manual pause** — a focused reel autoplays iff the user has not manually paused it
    - **Validates: Requirements 5.2**

  - [ ]* 6.4 Write property test for single active reel
    - **Property 22: Single active reel** — after any focus change the previous reel is paused and at most one reel plays
    - **Validates: Requirements 5.3**

  - [ ]* 6.5 Write property test for reel repeat-on-completion
    - **Property 23: Reel repeat on completion** — a focused, non-manually-paused reel restarts from the beginning upon reaching its end
    - **Validates: Requirements 5.4**

  - [ ]* 6.6 Write property test for reel window management
    - **Property 24: Reel window management** — exactly the reels within the active window retain live players; all others are released
    - **Validates: Requirements 5.5**

- [ ] 7. Implement DM Controller (optimistic send, reconciliation, ordering)
  - [ ] 7.1 Implement `sendMessage` and status lifecycle
    - Reject sends whose text is empty (incl. whitespace-only) and media set empty, leaving conversation state unchanged; otherwise append exactly one Pending message with a fresh client-generated localId; on ack set server id and advance to Sent retaining exactly one rendered message with no localId duplicate; on send error set Failed; advance status only along Pending→Sent→Delivered→Read with Failed only from Pending
    - _Requirements: 6.1, 6.2, 6.3, 6.4, 6.5, 6.6_

  - [ ] 7.2 Implement conversation message ordering and optimistic replacement
    - Order displayed messages by creation timestamp (server timestamp once acknowledged); replace acknowledged optimistic content with backend-supplied content, keeping optimistic content visible if replacement fails
    - _Requirements: 7.6, 3.3, 3.4_

  - [ ]* 7.3 Write property test for valid send appends pending
    - **Property 6: Valid send appends a pending message** — a non-empty draft appends exactly one Pending message with a fresh localId
    - **Validates: Requirements 6.1**

  - [ ]* 7.4 Write property test for empty send rejection
    - **Property 7: Empty send rejection** — an empty draft (whitespace-only text, no media) is rejected and conversation state is unchanged
    - **Validates: Requirements 6.2**

  - [ ]* 7.5 Write property test for message status monotonicity
    - **Property 4: Message status monotonicity** — applied status events respect Pending→Sent→Delivered→Read and never regress; Failed only from Pending
    - **Validates: Requirements 6.5, 6.6, 7.3**

  - [ ]* 7.6 Write property test for optimistic reconciliation
    - **Property 5: Optimistic reconciliation** — after ack, exactly one rendered message exists for the server id with no surviving localId duplicate, status Sent
    - **Validates: Requirements 6.3, 6.4**

  - [ ]* 7.7 Write property test for conversation ordering
    - **Property 8: Conversation ordering** — messages display sorted by creation timestamp, using server timestamp once acknowledged
    - **Validates: Requirements 7.6**

  - [ ]* 7.8 Write property test for no fabricated data
    - **Property 12: No fabricated data** — rendered content sources are backend or Pending-only optimistic; every rendered MediaRef resolves to a backend/CDN location; acknowledged optimistic messages are replaced by backend content
    - **Validates: Requirements 3.1, 3.2, 3.3, 13.1**

- [ ] 8. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [ ] 9. Implement Realtime Event Bus and DM realtime handlers
  - [ ] 9.1 Implement realtime event dispatch
    - Implement `dispatchInbound`: while connection is open, route each known event type (message.new, message.receipt, presence, stream.event, call.signal, typing, viewer-count) to exactly one domain handler; log a warning and leave state unchanged for unknown event types
    - _Requirements: 10.1, 10.2_

  - [ ] 9.2 Implement DM realtime handlers
    - On new-message event: append the message and send a delivery receipt through the BIL; on message-receipt event: update the corresponding Message_Status; on presence event: update participant presence; on typing event: display a typing indicator for the referenced participant in that conversation
    - _Requirements: 7.1, 7.2, 7.3, 7.4, 7.5_

  - [ ]* 9.3 Write property test for single realtime dispatch
    - **Property 10: Single realtime dispatch** — each known inbound event received while open invokes exactly one domain handler
    - **Validates: Requirements 10.1**

  - [ ]* 9.4 Write property test for inbound event mapping
    - **Property 9: Inbound event mapping** — new-message, presence, viewer-count, and stream events make the referenced conversation/participant/stream reflect exactly the applied event
    - **Validates: Requirements 7.1, 7.4, 8.3, 8.4**

- [ ] 10. Implement realtime reconnection with exponential backoff
  - [ ] 10.1 Implement reconnect, re-subscribe/flush, and disconnected queueing
    - While connection is not open, reconnect after `min(maxDelay, baseDelay * 2^attempt)` (with jitter); on re-establish, re-subscribe to exactly the prior channels and flush all queued outbound events; while not open, queue all outbound realtime events (none lost) and mark presence degraded
    - _Requirements: 12.1, 12.2, 12.3_

  - [ ]* 10.2 Write property test for reconnect backoff bound
    - **Property 16: Reconnect backoff bound** — for attempt n, delay equals min(maxDelay, baseDelay × 2^n) and never exceeds maxDelay
    - **Validates: Requirements 12.1**

  - [ ]* 10.3 Write property test for reconnect re-subscribe and flush
    - **Property 17: Reconnect re-subscribe and flush** — re-establishing re-subscribes to exactly the prior channels and flushes all queued events
    - **Validates: Requirements 12.2**

  - [ ]* 10.4 Write property test for disconnected queueing
    - **Property 18: Disconnected queueing** — events emitted while not open are all queued (none lost) and presence is marked degraded
    - **Validates: Requirements 12.3**

- [ ] 11. Implement Live Streaming Controller
  - [ ] 11.1 Implement broadcast, watch, lifecycle, viewer count, and live chat
    - On host start: publish host media via the Media Engine and set state Live; on viewer open of a Live stream: play via its playback reference; apply stream events to the corresponding stream; update displayed viewer count on viewer-count events; transmit live chat messages through the Realtime Event Bus; on host end: set state Ended and release host media
    - _Requirements: 8.1, 8.2, 8.3, 8.4, 8.5, 8.6_

  - [ ]* 11.2 Write unit tests for live stream lifecycle and event application
    - Test Scheduled/Live/Ended transitions, viewer-count updates, and media release on end
    - _Requirements: 8.1, 8.3, 8.4, 8.6_

- [ ] 12. Implement Call Engine (1:1 voice/video)
  - [ ] 12.1 Implement the call state machine
    - Implement `callTransition` with the transition function δ; transition only when the event is defined for the current state, otherwise retain the current state
    - _Requirements: 9.2, 9.4, 9.5_

  - [ ] 12.2 Implement signaling lifecycle and media controls
    - On start with acquired local media: create an SDP offer and send via the signaling contract; on incoming offer: set Ringing; on accept: create and send an SDP answer; exchange ICE candidates; toggle mic/camera updating transmitted tracks during an active call; on media-denied/ICE-failure/relay-unreachable: set Failed and release media tracks
    - _Requirements: 9.1, 9.3, 9.6, 9.7_

  - [ ]* 12.3 Write property test for call transition validity
    - **Property 11: Call transition validity** — every realized transition is in δ for the current state/event; undefined events leave state unchanged
    - **Validates: Requirements 9.2, 9.4, 9.5**

  - [ ]* 12.4 Write unit tests for call failure handling
    - Test that media-denied, ICE failure, and relay-unreachable each set Failed and release acquired media tracks
    - _Requirements: 9.7_

- [ ] 13. Implement Media Upload Adapter
  - [ ] 13.1 Implement media upload and interruption handling
    - Upload a blob with size > 0 and allowed kind and return a CDN-backed MediaRef; on interruption, retain the draft and mark the attachment failed
    - _Requirements: 13.1, 13.2_

- [ ] 14. Implement UI Shell and responsive layout
  - [ ] 14.1 Implement legacy three-column and mobile bottom-tab layouts
    - Render three columns (left nav, center content, right sidebar) at/above the breakpoint and a single center column with bottom-tab nav below it; on crossing the breakpoint, switch layouts and hide columns excluded from the selected layout; render only content supplied by feature controllers
    - _Requirements: 1.1, 1.2, 1.3, 1.4_

  - [ ]* 14.2 Write property test for responsive layout selection
    - **Property 20: Responsive layout selection** — for any viewport width the selected layout matches the breakpoint rule and excluded columns are hidden
    - **Validates: Requirements 1.3**

- [ ] 15. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [ ] 16. Integration and wiring
  - [ ] 16.1 Wire the application composition root
    - Compose UI Shell, feature controllers, client store, Realtime Event Bus, Media Engine, Auth Manager, and BIL adapters; ensure every controller invokes the backend only through BIL contracts and inbound events route through the bus; provide the seam where real adapters are injected (fakes injected only in tests)
    - _Requirements: 2.2, 10.1_

  - [ ]* 16.2 Write integration tests against fake adapters
    - Exercise end-to-end flows with fakes: feed pagination, DM optimistic send + realtime receipt, reels focus/playback, reconnect flush, live stream events, and call negotiation
    - _Requirements: 2.2, 4.1, 6.1, 7.1, 9.1, 12.2_

- [ ] 17. Final checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

## Notes

- Tasks marked with `*` are optional (tests) and can be skipped for a faster MVP.
- Each task references specific requirements (granular clauses) for traceability; property-test tasks each reference one correctness property and the requirement clauses it validates.
- The 24 correctness properties are encoded as Hypothesis property tests (min. 100 iterations each), tagged `Feature: twitter-clone-social-platform, Property {number}`; they rest conceptually on the formal originals P1–P7.
- All feature logic is tested against test-only fake BIL adapters; the production runtime always uses real adapters — no fakes or fabricated data ship (Requirement 3).
- When the concrete API spec arrives, only BIL adapter implementations and payload mappings change; controllers, models, the event bus, and UI bindings stay unchanged.
- Checkpoints provide incremental validation points.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["2.1"] },
    { "id": 2, "tasks": ["2.2", "2.4", "3.1"] },
    { "id": 3, "tasks": ["2.3", "3.2", "4.1", "6.1", "7.1", "9.1", "10.1", "11.1", "12.1", "13.1", "14.1"] },
    { "id": 4, "tasks": ["3.3", "3.4", "3.5", "4.2", "4.3", "4.4", "4.5", "6.2", "7.2", "9.2", "10.2", "10.3", "10.4", "11.2", "12.2", "14.2"] },
    { "id": 5, "tasks": ["6.3", "6.4", "6.5", "6.6", "7.3", "7.4", "7.5", "7.6", "7.7", "7.8", "9.3", "9.4", "12.3", "12.4", "16.1"] },
    { "id": 6, "tasks": ["16.2"] }
  ]
}
```
