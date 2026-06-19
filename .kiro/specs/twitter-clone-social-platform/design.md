# Design Document: Twitter Clone Social Platform

## Overview

This document describes the technical design for a social platform that recreates the look and feel of the pre-rebrand Twitter UI while extending it with a richer feature set: an infinite-scrolling feed, short-form vertical video ("Reels"), direct messaging, live streaming, and one-to-one voice and video calls. The product is a client application (web SPA with responsive layout matching legacy Twitter's three-column shell) backed entirely by a **real backend** — there is no mock or fabricated data anywhere in the runtime path.

Because the backend API specification has not yet been provided, this design is organized around a well-defined **Backend Integration Layer (BIL)**. The BIL isolates every network interaction behind typed contracts ("API contract boundaries"). Each contract is expressed abstractly here as a request/response shape plus invariants; when the user supplies their concrete API spec (endpoints, payloads, auth scheme, transport details), only the BIL adapter implementations are filled in — the feature logic, state models, and UI bindings remain unchanged. This keeps the design implementable today and forward-compatible with the real API.

The system spans three distinct transport regimes that the architecture must accommodate simultaneously: (1) **request/response** over HTTP for feed pages, profiles, and message history; (2) **bidirectional streaming** over a persistent WebSocket for DM delivery, presence, typing indicators, and live-stream chat/signaling; and (3) **peer media transport** over WebRTC for voice/video calls and (optionally) low-latency live streaming ingest. The design treats these as separable channels coordinated through a shared session and a unified real-time event bus.

## Architecture

```mermaid
graph TD
    subgraph Client["Client Application (legacy-Twitter UI shell)"]
        UI[UI Layer / View Components]
        VM[View Models / Feature Controllers]
        STORE[Client State Store]
        RT[Realtime Event Bus]
        MEDIA[Media Engine - WebRTC / Players]
    end

    subgraph BIL["Backend Integration Layer (contract boundary)"]
        REST[REST Adapter]
        WS[WebSocket Adapter]
        SIG[Signaling Adapter]
        AUTH[Auth / Token Manager]
        UPLOAD[Media Upload Adapter]
    end

    subgraph Backend["REAL Backend (user-provided API)"]
        APIGW[API Gateway / HTTP]
        WSGW[WebSocket Gateway]
        SFU[Media Server / SFU / TURN]
        OBJ[Object / Media Storage + CDN]
    end

    UI --> VM --> STORE
    VM --> RT
    VM --> MEDIA
    STORE --> REST
    RT --> WS
    MEDIA --> SIG
    MEDIA --> UPLOAD
    REST --> AUTH
    WS --> AUTH
    SIG --> AUTH

    REST --> APIGW
    UPLOAD --> APIGW
    WS --> WSGW
    SIG --> WSGW
    MEDIA -. peer media .-> SFU
    UPLOAD --> OBJ
    APIGW --> OBJ
    OBJ --> CDN[CDN edge]
    CDN --> MEDIA
```

**Layering principles:**

- The **UI Layer** is presentation-only and mirrors legacy Twitter's structure (left nav, center timeline, right sidebar; mobile bottom-tab fallback).
- **View Models / Feature Controllers** own feature behavior and depend only on BIL *interfaces*, never concrete endpoints.
- The **Backend Integration Layer** is the single seam where the real API is wired in. Every contract below is a placeholder to be bound to the user's spec.
- **Realtime Event Bus** normalizes server-pushed events (new messages, presence, stream events, call signaling) into typed domain events consumed by controllers.
- **Media Engine** manages WebRTC peer connections, live-stream playback, and Reels/video playback.

## Sequence Diagrams

### Infinite Feed Pagination

```mermaid
sequenceDiagram
    participant U as User
    participant F as Feed Controller
    participant S as Client Store
    participant R as REST Adapter
    participant B as Backend API

    U->>F: scroll near bottom
    F->>S: requestNextPage(cursor)
    S->>R: getFeed(cursor, pageSize)
    R->>B: GET feed?cursor=..&limit=..
    B-->>R: { items, nextCursor }
    R-->>S: page
    S->>S: append(items), dedupe, update cursor
    S-->>F: render new items
```

### Direct Message Send + Realtime Delivery

```mermaid
sequenceDiagram
    participant A as Sender
    participant DM as DM Controller
    participant WS as WebSocket Adapter
    participant B as Backend WS Gateway
    participant R as Recipient Client

    A->>DM: send(text, conversationId)
    DM->>DM: create optimistic message (status=pending)
    DM->>WS: emit message.send
    WS->>B: frame message.send
    B-->>WS: message.ack(serverId, ts)
    WS-->>DM: reconcile(localId -> serverId, status=sent)
    B-->>R: message.new(payload)
    R-->>R: append + send delivery receipt
```

### Video Call Establishment (WebRTC)

```mermaid
sequenceDiagram
    participant A as Caller
    participant CA as Call Engine A
    participant SG as Signaling Adapter
    participant B as Backend Signaling
    participant CB as Call Engine B
    participant Bob as Callee

    A->>CA: startCall(peerId, kind=video)
    CA->>CA: getUserMedia, create offer (SDP)
    CA->>SG: signal.offer(callId, sdp)
    SG->>B: relay offer
    B->>CB: deliver offer
    CB->>Bob: ring (accept?)
    Bob->>CB: accept
    CB->>CB: create answer (SDP)
    CB->>B: signal.answer
    B->>CA: deliver answer
    CA-->>CB: ICE candidates exchanged (via signaling)
    CA-->>CB: peer media flows (P2P or via TURN/SFU)
```

## Components and Interfaces

### Component 1: Backend Integration Layer (BIL)

**Purpose**: Single boundary translating domain operations into real backend calls. All shapes below are placeholders to be bound to the user-supplied API spec.

**Interface** (abstract contracts):

```pascal
INTERFACE RestAdapter
  getFeed(cursor: Cursor?, limit: Int): Result<FeedPage>
  getThread(postId: Id): Result<Post[]>
  createPost(draft: PostDraft): Result<Post>
  getConversations(): Result<Conversation[]>
  getMessages(conversationId: Id, cursor: Cursor?): Result<MessagePage>
  getReels(cursor: Cursor?, limit: Int): Result<ReelPage>
  getLiveStreams(): Result<LiveStream[]>
END INTERFACE

INTERFACE RealtimeAdapter        // persistent WebSocket
  connect(token: AuthToken): Result<Connection>
  subscribe(channel: ChannelId): Result<Unit>
  send(event: OutboundEvent): Result<Ack>
  onEvent(handler: (InboundEvent) -> Unit): Subscription
END INTERFACE

INTERFACE SignalingAdapter       // WebRTC negotiation transport
  sendOffer(callId: Id, sdp: SDP): Result<Unit>
  sendAnswer(callId: Id, sdp: SDP): Result<Unit>
  sendIceCandidate(callId: Id, c: IceCandidate): Result<Unit>
  onSignal(handler: (SignalEvent) -> Unit): Subscription
END INTERFACE

INTERFACE MediaUploadAdapter
  upload(media: MediaBlob, kind: MediaKind): Result<MediaRef>   // returns CDN-backed ref
END INTERFACE

INTERFACE AuthManager
  currentToken(): AuthToken?
  refresh(): Result<AuthToken>
  onUnauthorized(handler: () -> Unit): Subscription
END INTERFACE
```

**Responsibilities**:
- Attach auth, retry/backoff, and error normalization to every call.
- Convert wire payloads to domain models and back.
- Be the **only** module changed when the concrete API spec arrives.

### Component 2: Feed Controller

**Purpose**: Drives the infinite-scrolling timeline with cursor pagination, deduplication, and prefetch.

**Responsibilities**: maintain ordered item list, request next page near scroll threshold, dedupe by id, recover from gaps, surface load/error states.

### Component 3: Reels Controller + Media Engine

**Purpose**: Vertical, snap-scrolling short-video viewer with preloading of the next clip and view-tracking.

**Responsibilities**: window of active/preloaded players, autoplay-on-focus, pause-off-focus, mute policy, impression reporting.

### Component 4: DM Controller

**Purpose**: Conversations, message history (paginated), optimistic send, realtime receive, typing/read receipts.

**Responsibilities**: reconcile optimistic and server messages, ordering, delivery/read state, presence.

### Component 5: Live Streaming Controller

**Purpose**: Broadcast (publish) and watch (subscribe) live video with live chat overlay.

**Responsibilities**: ingest via WebRTC/SFU or playback via HLS/LL-HLS, viewer count, live chat through Realtime bus.

### Component 6: Call Engine (Voice/Video)

**Purpose**: 1:1 WebRTC voice and video calls with full signaling lifecycle and reconnection.

**Responsibilities**: media capture, SDP offer/answer, ICE, mute/camera toggles, call state machine, TURN fallback.

## Data Models

### Core domain models

```pascal
STRUCTURE User
  id: Id
  handle: String           // "@name"
  displayName: String
  avatarRef: MediaRef?
  bio: String?
  verified: Bool
END STRUCTURE

STRUCTURE Post
  id: Id
  author: User
  text: String             // <= 280 chars (legacy-style limit, configurable)
  media: MediaRef[]
  createdAt: Timestamp
  replyToId: Id?
  metrics: { replies: Int, reposts: Int, likes: Int }
END STRUCTURE

STRUCTURE FeedPage
  items: Post[]
  nextCursor: Cursor?      // null => end of feed
END STRUCTURE

STRUCTURE Reel
  id: Id
  author: User
  videoRef: MediaRef
  durationMs: Int
  caption: String?
  metrics: { views: Int, likes: Int }
END STRUCTURE

STRUCTURE Conversation
  id: Id
  participants: User[]
  lastMessage: Message?
  unreadCount: Int
END STRUCTURE

STRUCTURE Message
  id: Id                   // server id once acked
  localId: Id              // client-generated for optimistic send
  conversationId: Id
  senderId: Id
  text: String?
  media: MediaRef[]
  createdAt: Timestamp
  status: enum { Pending, Sent, Delivered, Read, Failed }
END STRUCTURE

STRUCTURE LiveStream
  id: Id
  host: User
  title: String
  state: enum { Scheduled, Live, Ended }
  playbackRef: MediaRef?   // HLS/LL-HLS manifest or SFU room ref
  viewerCount: Int
END STRUCTURE

STRUCTURE Call
  id: Id
  peer: User
  kind: enum { Voice, Video }
  state: enum { Idle, Ringing, Connecting, Active, Ended, Failed }
  muted: Bool
  cameraOn: Bool
END STRUCTURE

STRUCTURE MediaRef          // backend/CDN-resolved handle, never a local blob
  url: Url
  mimeType: String
  width: Int?
  height: Int?
END STRUCTURE
```

**Validation Rules**:
- `Post.text` length within configured limit; a post must have non-empty `text` OR at least one `media` item.
- `Message.status` advances monotonically: `Pending -> Sent -> Delivered -> Read`, with `Failed` reachable only from `Pending`.
- `Cursor` is opaque and treated as backend-defined; client never synthesizes cursors.
- All renderable media is a `MediaRef` resolved from the backend/CDN — **no client-fabricated content**.

## Algorithmic Pseudocode

The following algorithms are expressed in Mathematical Pseudocode.

### Infinite Feed Pagination

```math
\begin{aligned}
&\textbf{algorithm } loadNextFeedPage \textbf{ is}\\
&\quad \textbf{input}: s \in FeedState,\; limit \in \mathbb{N}^{+}\\
&\quad \textbf{output}: s' \in FeedState\\
&\quad \textbf{precondition}: s.loading = \bot \;\wedge\; s.atEnd = \bot\\
&\quad \textbf{postcondition}: \text{(new items appended without duplicates)} \;\wedge\; \text{(cursor monotone)}\\
&\\
&\quad s.loading \gets \top\\
&\quad page \gets RestAdapter.getFeed(s.cursor, limit)\\
&\quad \textbf{if } page = Error(e) \textbf{ then}\\
&\quad\quad \textbf{return } s \text{ with } \{loading: \bot,\; error: e\}\\
&\quad fresh \gets \{\, p \in page.items \mid p.id \notin s.seenIds \,\}\\
&\quad s.items \gets s.items \mathbin{+\!+} fresh\\
&\quad s.seenIds \gets s.seenIds \cup \{\, p.id \mid p \in fresh \,\}\\
&\quad s.cursor \gets page.nextCursor\\
&\quad s.atEnd \gets (page.nextCursor = \varnothing)\\
&\quad s.loading \gets \bot\\
&\quad \textbf{return } s
\end{aligned}
```

**Preconditions:** no in-flight load; feed not already exhausted.
**Postconditions:** items grow by exactly the deduplicated new set; `atEnd` true iff backend returned null cursor; `loading` reset.
**Loop Invariants:** N/A (single page fetch; the scroll trigger calls this repeatedly).

### Optimistic Message Send with Reconciliation

```math
\begin{aligned}
&\textbf{algorithm } sendMessage \textbf{ is}\\
&\quad \textbf{input}: conv \in Id,\; body \in Draft\\
&\quad \textbf{output}: m \in Message\\
&\quad \textbf{precondition}: body.text \neq \varnothing \;\vee\; body.media \neq \varnothing\\
&\quad \textbf{postcondition}: \text{eventually } m.status \in \{Sent, Delivered, Read\} \;\vee\; m.status = Failed\\
&\\
&\quad m \gets \{\, localId: newId(),\; conversationId: conv,\; status: Pending,\; \dots body \,\}\\
&\quad store.append(conv, m)\\
&\quad ack \gets RealtimeAdapter.send(\textsf{message.send}(m))\\
&\quad \textbf{if } ack = Error(\_) \textbf{ then}\\
&\quad\quad store.update(m.localId, \{status: Failed\})\\
&\quad\quad \textbf{return } m\\
&\quad store.update(m.localId, \{id: ack.serverId,\; status: Sent,\; createdAt: ack.ts\})\\
&\quad \textbf{return } store.get(ack.serverId)
\end{aligned}
```

**Preconditions:** message has text or media.
**Postconditions:** the message reaches a terminal-or-progressing state; `localId` is reconciled to a server `id` on success.
**Loop Invariants:** N/A.

### Inbound Realtime Event Dispatch

```math
\begin{aligned}
&\textbf{algorithm } dispatchInbound \textbf{ is}\\
&\quad \textbf{input}: e \in InboundEvent\\
&\quad \textbf{output}: Unit\\
&\quad \textbf{precondition}: connection.state = Open\\
&\quad \textbf{postcondition}: \text{exactly one domain handler invoked for } e.type\\
&\\
&\quad \textbf{match } e.type \textbf{ with}\\
&\quad\quad \textsf{message.new} \rightarrow DM.receive(e.payload)\\
&\quad\quad \textsf{message.receipt} \rightarrow DM.updateStatus(e.payload)\\
&\quad\quad \textsf{presence} \rightarrow Presence.update(e.payload)\\
&\quad\quad \textsf{stream.event} \rightarrow Live.apply(e.payload)\\
&\quad\quad \textsf{call.signal} \rightarrow CallEngine.onSignal(e.payload)\\
&\quad\quad \_ \rightarrow Log.warn(\text{"unknown event"}, e)
\end{aligned}
```

### Call State Machine

```math
\begin{aligned}
&\textbf{algorithm } callTransition \textbf{ is}\\
&\quad \textbf{input}: c \in Call,\; ev \in CallEvent\\
&\quad \textbf{output}: c' \in Call\\
&\quad \textbf{postcondition}: c'.state \in \delta(c.state, ev) \;\text{(valid transition only)}\\
&\\
&\quad \delta:\;\; Idle \xrightarrow{\textsf{start}} Connecting,\quad Idle \xrightarrow{\textsf{incoming}} Ringing\\
&\quad\quad\;\; Ringing \xrightarrow{\textsf{accept}} Connecting,\quad Ringing \xrightarrow{\textsf{reject}} Ended\\
&\quad\quad\;\; Connecting \xrightarrow{\textsf{iceConnected}} Active,\quad Connecting \xrightarrow{\textsf{fail}} Failed\\
&\quad\quad\;\; Active \xrightarrow{\textsf{hangup}} Ended,\quad Active \xrightarrow{\textsf{disconnect}} Connecting\\
&\quad \textbf{if } ev \notin \mathrm{dom}(\delta(c.state, \cdot)) \textbf{ then } \textbf{return } c \;\text{(ignore invalid)}\\
&\quad \textbf{return } c \text{ with } \{state: \delta(c.state, ev)\}
\end{aligned}
```

### Reconnect with Exponential Backoff

```math
\begin{aligned}
&\textbf{algorithm } reconnect \textbf{ is}\\
&\quad \textbf{input}: base \in \mathbb{R}^{+},\; max \in \mathbb{R}^{+},\; attempt \in \mathbb{N}\\
&\quad \textbf{output}: conn \in Connection\\
&\quad \textbf{postcondition}: \text{returns Open connection} \;\vee\; \text{surfaces persistent failure}\\
&\\
&\quad \textbf{while } connection.state \neq Open \textbf{ do}\\
&\quad\quad \textbf{invariant}: delay = \min(max,\; base \cdot 2^{attempt}) \;\wedge\; attempt \geq 0\\
&\quad\quad wait(delay + jitter())\\
&\quad\quad token \gets AuthManager.currentToken()\\
&\quad\quad RealtimeAdapter.connect(token)\\
&\quad\quad attempt \gets attempt + 1\\
&\quad \textbf{return } connection
\end{aligned}
```

**Loop Invariants:** `delay` is bounded by `max`; `attempt` is non-negative and strictly increases each iteration (guaranteeing progress / termination on success or external cancel).

## Key Functions with Formal Specifications

```math
\begin{aligned}
&getFeed: (Cursor_\bot, \mathbb{N}^{+}) \rightarrow Result\langle FeedPage\rangle\\
&\quad \textbf{pre}: limit > 0\\
&\quad \textbf{post}: success \Rightarrow |items| \leq limit \;\wedge\; (nextCursor = \varnothing \Leftrightarrow \text{feed exhausted})\\[4pt]
&uploadMedia: (MediaBlob, MediaKind) \rightarrow Result\langle MediaRef\rangle\\
&\quad \textbf{pre}: blob.size > 0 \;\wedge\; kind \text{ allowed}\\
&\quad \textbf{post}: success \Rightarrow ref.url \text{ resolvable via CDN} \;\wedge\; \neg fabricated(ref)\\[4pt]
&negotiateCall: (Id, CallKind) \rightarrow Result\langle Call\rangle\\
&\quad \textbf{pre}: localMedia \text{ acquired for } kind\\
&\quad \textbf{post}: success \Rightarrow call.state = Active \;\wedge\; \exists\, mediaFlow(local, peer)
\end{aligned}
```

## Example Usage

```math
\begin{aligned}
&\textbf{// Infinite feed: load first + next page}\\
&s_0 \gets emptyFeedState()\\
&s_1 \gets loadNextFeedPage(s_0,\; 20)\\
&\textbf{on } scrollNearBottom:\; s_2 \gets loadNextFeedPage(s_1,\; 20)\\[6pt]
&\textbf{// Send a DM}\\
&m \gets sendMessage(conv_{42},\; \{text: \text{"hey"}\})\\
&\textbf{// later, inbound receipt}\\
&dispatchInbound(\{type: \textsf{message.receipt},\; payload: \{id: m.id, status: Read\}\})\\[6pt]
&\textbf{// Start a video call}\\
&c \gets negotiateCall(user_{bob},\; Video)\\
&\textbf{match } c \textbf{ with}\\
&\quad | Success(call) \rightarrow showCallUI(call)\\
&\quad | Error(e) \rightarrow showError(e)
\end{aligned}
```

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system — essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

The formal statements (preserved from the design) are followed by the requirements each property validates.

```math
\begin{aligned}
&\textbf{P1 (Feed dedup):}\;\; \forall\, p_i, p_j \in feed.items:\; i \neq j \Rightarrow p_i.id \neq p_j.id\\
&\textbf{P2 (Cursor termination):}\;\; atEnd = \top \Leftrightarrow lastPage.nextCursor = \varnothing\\
&\textbf{P3 (Message monotonicity):}\;\; \forall m:\; status \text{ never regresses except into } Failed \text{ from } Pending\\
&\textbf{P4 (Optimistic reconciliation):}\;\; \forall m \text{ acked}:\; \exists!\, \text{rendered message with } m.id \;(\text{no duplicate of } localId)\\
&\textbf{P5 (Call validity):}\;\; \forall \text{ transitions}:\; c'.state \in \delta(c.state, ev)\\
&\textbf{P6 (No fabricated data):}\;\; \forall \text{ rendered content } x:\; source(x) = Backend \;\vee\; source(x) = OptimisticLocal(\text{pending only})\\
&\textbf{P7 (Ordering):}\;\; \forall \text{ messages in a conversation}:\; \text{display order respects } createdAt \text{ (server ts on ack)}
\end{aligned}
```

### Property 1: Feed deduplication

*For any* sequence of feed pages (including pages with overlapping post identifiers), the loaded timeline contains no two posts with the same identifier.

**Validates: Requirements 4.2**

### Property 2: Cursor-driven termination

*For any* feed page processed, the active cursor becomes the page's next cursor, and the feed is marked exhausted if and only if that next cursor is null.

**Validates: Requirements 4.3, 4.4**

### Property 3: Pagination guard invariants

*For any* feed state that is marked exhausted or has a page request in flight, a scroll trigger does not start a new feed page request (no concurrent second request, no request past exhaustion).

**Validates: Requirements 4.5, 4.7**

### Property 4: Message status monotonicity

*For any* sequence of status events applied to a message, the realized status order respects Pending → Sent → Delivered → Read and never regresses, with Failed reachable only from Pending.

**Validates: Requirements 6.5, 6.6, 7.3**

### Property 5: Optimistic reconciliation

*For any* optimistic message that is acknowledged by the backend, after reconciliation exactly one rendered message exists for the server identifier with no surviving duplicate of the local identifier, and its status is Sent.

**Validates: Requirements 6.3, 6.4**

### Property 6: Valid send appends a pending message

*For any* draft whose text is non-empty or whose media set is non-empty, sending appends exactly one pending message bearing a fresh client-generated local identifier to the conversation.

**Validates: Requirements 6.1**

### Property 7: Empty send rejection

*For any* draft whose text is empty (including whitespace-only text) and whose media set is empty, the send is rejected and the conversation state is unchanged.

**Validates: Requirements 6.2**

### Property 8: Conversation ordering

*For any* set of messages in a conversation, the display order is sorted by creation timestamp, using the server timestamp once a message is acknowledged.

**Validates: Requirements 7.6**

### Property 9: Inbound event mapping

*For any* inbound new-message, presence, viewer-count, or stream event, the referenced conversation, participant, or live stream reflects exactly the applied event.

**Validates: Requirements 7.1, 7.4, 8.3, 8.4**

### Property 10: Single realtime dispatch

*For any* known inbound event received while the connection is open, exactly one domain handler corresponding to the event type is invoked.

**Validates: Requirements 10.1**

### Property 11: Call transition validity

*For any* sequence of call events, every realized transition is a member of the defined transition function for the current state and event, and an event undefined for the current state leaves the call state unchanged.

**Validates: Requirements 9.2, 9.4, 9.5**

### Property 12: No fabricated data

*For any* rendered content, its source is the backend or a locally created optimistic message in Pending status only; every rendered media reference resolves to a backend- or CDN-supplied location and is never client-fabricated; and an acknowledged optimistic message is replaced by backend-supplied content.

**Validates: Requirements 3.1, 3.2, 3.3, 13.1**

### Property 13: BIL payload round-trip

*For any* valid domain model, encoding it to the wire representation and decoding it back produces an equivalent domain model.

**Validates: Requirements 2.3**

### Property 14: Auth token attachment

*For any* outbound request constructed by a Backend Integration Layer adapter, the request carries the current authentication token supplied by the Auth Manager.

**Validates: Requirements 2.4, 11.1**

### Property 15: Error normalization

*For any* backend failure or timeout, the Backend Integration Layer returns a normalized typed error result.

**Validates: Requirements 2.5**

### Property 16: Reconnect backoff bound

*For any* reconnection attempt count n, the reconnect delay equals min(maxDelay, baseDelay × 2^n) and never exceeds the configured maximum delay.

**Validates: Requirements 12.1**

### Property 17: Reconnect re-subscribe and flush

*For any* set of prior channel subscriptions and queued outbound events, re-establishing the connection re-subscribes to exactly those channels and flushes all queued events.

**Validates: Requirements 12.2**

### Property 18: Disconnected queueing

*For any* outbound realtime events emitted while the connection is not open, all events are queued (none lost) and presence is marked degraded.

**Validates: Requirements 12.3**

### Property 19: Token never logged

*For any* logged event at any level, the serialized log output does not contain the authentication token.

**Validates: Requirements 11.4**

### Property 20: Responsive layout selection

*For any* viewport width, the selected layout matches the breakpoint rule (three-column at or above the breakpoint, mobile bottom-tab below it), and columns excluded from the selected layout are hidden.

**Validates: Requirements 1.3**

### Property 21: Reel autoplay respects manual pause

*For any* reel that becomes the focused clip, it autoplays if and only if the user has not manually paused it.

**Validates: Requirements 5.2**

### Property 22: Single active reel

*For any* change of focus in the Reels viewer, the previously focused reel is paused and at most one reel is playing.

**Validates: Requirements 5.3**

### Property 23: Reel repeat on completion

*For any* focused reel that has not been manually paused, reaching the end of its video restarts playback from the beginning.

**Validates: Requirements 5.4**

### Property 24: Reel window management

*For any* focus index, exactly the reels within the active window (focused clip and its immediate neighbors) retain live players, and all reels outside the window have their players released.

**Validates: Requirements 5.5**

## Error Handling

### Network / API failure
**Condition**: REST call returns error or times out.
**Response**: normalize to typed `Error`; surface non-blocking retry affordance; keep last good state.
**Recovery**: exponential backoff for idempotent reads; explicit user retry for writes.

### WebSocket disconnect
**Condition**: realtime connection drops.
**Response**: mark presence degraded; queue outbound events.
**Recovery**: `reconnect` with backoff + re-subscribe to channels; flush queued events after re-auth.

### Auth expiry
**Condition**: 401/unauthorized from any adapter.
**Response**: pause dependent operations.
**Recovery**: `AuthManager.refresh()`; on failure, route to re-login.

### Media / call failure
**Condition**: `getUserMedia` denied, ICE fails, or TURN unreachable.
**Response**: transition call to `Failed` with reason; release media tracks.
**Recovery**: offer retry; fall back to voice-only if video device unavailable; relay via TURN when P2P blocked.

### Upload failure
**Condition**: media upload interrupted.
**Response**: keep draft, mark attachment failed.
**Recovery**: resumable/chunked retry where backend supports it.

## Testing Strategy

### Unit Testing Approach
Test controllers against **fake BIL adapters used only in tests** (the production runtime always uses the real backend — fakes never ship). Cover pagination dedup, message reconciliation, call state machine transitions, and backoff bounds.

### Property-Based Testing Approach
Encode the Correctness Properties as generative tests with a minimum of 100 iterations each, tagged **Feature: twitter-clone-social-platform, Property {number}: {property text}**. Random sequences of feed pages (with overlaps) must preserve Properties 1–3; random message/receipt event streams must preserve Properties 4–8; random call-event sequences must preserve Property 11; and the formal originals P1–P7 remain the conceptual basis for these encodings.

**Property Test Library**: fast-check (JS/TS) or Hypothesis (Python) — final choice tracked with the implementation tech stack.

### Integration Testing Approach
Once the real API spec is provided, run contract tests against a backend sandbox: schema-validate every BIL response, verify WebSocket event round-trips, and run a scripted WebRTC loopback for call negotiation.

## Performance Considerations
- Feed: virtualized list rendering; prefetch next page one viewport early; cap retained DOM nodes.
- Reels: preload only N±1 clips; release decoders for off-window videos.
- Realtime: single multiplexed WebSocket for DM/presence/live-chat/signaling to limit connections.
- Media: prefer LL-HLS for live watch at scale; WebRTC/SFU for low-latency interactive paths.

## Security Considerations
- All transports authenticated via `AuthManager` tokens; tokens refreshed, never logged.
- WebRTC uses DTLS-SRTP; TURN credentials short-lived.
- Validate/escape all user content; treat backend responses as untrusted input at the BIL boundary.
- Enforce authorization server-side; client checks are UX-only.

## Dependencies
- **Backend API (user-provided, REAL)** — endpoints, payload schemas, auth scheme, and transport details to be supplied; bound into the BIL.
- WebSocket transport for realtime events.
- WebRTC stack (browser APIs) + STUN/TURN, and an SFU/media server for multi-party or live.
- CDN/object storage for media (`MediaRef` resolution).
- Property-based testing library (fast-check / Hypothesis).

> **Integration placeholders:** Every shape in *Components and Interfaces* and *Data Models* is a contract boundary. When the concrete API spec arrives, only BIL adapter implementations and payload mappings are filled in; feature logic and UI bindings stay unchanged.
