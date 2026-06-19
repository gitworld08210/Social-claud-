# Requirements Document

## Introduction

This document specifies the requirements for a social platform that recreates the look and feel of the pre-rebrand ("legacy") Twitter user interface and extends it with an infinite-scrolling feed, short-form vertical video (Reels), direct messaging, live streaming, and one-to-one voice and video calls. The application is a responsive client backed entirely by a real, user-provided backend. All network interaction is mediated by a Backend Integration Layer (BIL) that isolates the concrete API behind typed contracts, so that feature behavior, state models, and UI bindings remain stable when the real API specification is supplied. There is no mock or fabricated data anywhere in the runtime path.

These requirements are derived from the approved design document and trace to its components (Backend Integration Layer, Feed Controller, Reels Controller, DM Controller, Live Streaming Controller, Call Engine, Realtime Event Bus, Auth Manager, Media Engine, UI Shell) and its correctness properties (P1–P7).

## Glossary

- **Client_Application**: The complete responsive client software comprising the UI Shell, feature controllers, client state store, realtime event bus, and media engine.
- **UI_Shell**: The presentation layer that renders the legacy Twitter three-column structure on wide viewports and a mobile bottom-tab layout on narrow viewports.
- **Backend_Integration_Layer**: The single module ("BIL") that translates domain operations into real backend calls; the only module bound to the concrete API specification.
- **Feed_Controller**: The component that drives the infinite-scrolling timeline using cursor pagination, deduplication, and prefetch.
- **Reels_Controller**: The component that drives the vertical, snap-scrolling short-video viewer, including preloading and view tracking.
- **DM_Controller**: The component that manages conversations, paginated message history, optimistic send, realtime receive, and message status.
- **Live_Streaming_Controller**: The component that manages broadcasting and watching live video with a live chat overlay and viewer count.
- **Call_Engine**: The component that manages one-to-one WebRTC voice and video calls, including signaling and the call state machine.
- **Realtime_Event_Bus**: The component that normalizes server-pushed events into typed domain events and dispatches them to the correct controller.
- **Auth_Manager**: The component that provides, refreshes, and revokes authentication tokens for all transports.
- **Media_Engine**: The component that manages WebRTC peer connections, live-stream playback, and Reels/video playback.
- **Media_Upload_Adapter**: The BIL component that uploads media blobs to the backend and returns a CDN-backed reference.
- **Post**: A timeline item authored by a user, containing text and/or media references and engagement metrics.
- **Reel**: A short-form vertical video item with an author, video reference, duration, and metrics.
- **Conversation**: A direct-message thread between participants, with a last message and unread count.
- **Message**: A direct-message item with a client-generated local identifier, a server identifier once acknowledged, and a status.
- **Live_Stream**: A broadcast with a host, title, lifecycle state, playback reference, and viewer count.
- **Call**: A one-to-one voice or video session with a peer, kind, state, and media toggles.
- **Cursor**: An opaque, backend-defined pagination token; the Client_Application never synthesizes a Cursor.
- **Media_Ref**: A backend- or CDN-resolved media handle; never a client-fabricated local blob in the runtime path.
- **Auth_Token**: A credential issued by the backend and attached to outbound requests.
- **Message_Status**: One of Pending, Sent, Delivered, Read, or Failed.
- **Call_State**: One of Idle, Ringing, Connecting, Active, Ended, or Failed.

## Requirements

### Requirement 1: Legacy Twitter UI Shell and Responsive Layout

**User Story:** As a user, I want the application to present the familiar legacy Twitter layout that adapts to my device, so that the experience feels familiar on both desktop and mobile.

#### Acceptance Criteria

1. WHERE the viewport width is at or above the wide-layout breakpoint, THE UI_Shell SHALL render a three-column structure consisting of a left navigation column, a center content column, and a right sidebar column.
2. WHERE the viewport width is below the wide-layout breakpoint, THE UI_Shell SHALL render a single center content column with a bottom-tab navigation bar.
3. WHEN the viewport width crosses the wide-layout breakpoint, THE UI_Shell SHALL switch between the three-column structure and the mobile bottom-tab layout and SHALL enforce that columns excluded from the selected layout are hidden.
4. THE UI_Shell SHALL render only content that is supplied by feature controllers.

### Requirement 2: Backend Integration Layer Contract Boundary

**User Story:** As a developer, I want all network interaction isolated behind a Backend Integration Layer, so that the real API can be bound later without changing feature logic or UI bindings.

#### Acceptance Criteria

1. THE Backend_Integration_Layer SHALL expose typed request and response contracts for feed retrieval, thread retrieval, post creation, conversation retrieval, message retrieval, reel retrieval, live-stream retrieval, realtime events, signaling, media upload, and authentication.
2. WHEN a feature controller performs a backend operation, THE feature controller SHALL invoke the operation through a Backend_Integration_Layer contract rather than a concrete endpoint.
3. WHEN the Backend_Integration_Layer receives a wire payload, THE Backend_Integration_Layer SHALL convert the payload into a domain model before returning the payload to a controller.
4. WHEN the Backend_Integration_Layer issues an outbound request, THE Backend_Integration_Layer SHALL attach the current Auth_Token supplied by the Auth_Manager.
5. IF a backend operation returns an error or times out, THEN THE Backend_Integration_Layer SHALL return a normalized typed error result.

### Requirement 3: No Fabricated Data in the Runtime Path

**User Story:** As a user, I want every piece of content I see to originate from the real backend, so that the application never displays fake or fabricated data.

#### Acceptance Criteria

1. WHEN the Client_Application renders content, THE Client_Application SHALL render content whose source is the backend OR a locally created optimistic Message that is in Pending status.
2. WHEN a Media_Ref is rendered, THE Client_Application SHALL resolve the Media_Ref from a backend- or CDN-supplied location.
3. WHEN an optimistic Message in Pending status is acknowledged by the backend, THE DM_Controller SHALL replace the optimistic content with the backend-supplied content.
4. IF replacing optimistic content with backend-supplied content fails, THEN THE DM_Controller SHALL keep the optimistic content visible until the replacement succeeds.

### Requirement 4: Infinite-Scrolling Feed with Cursor Pagination

**User Story:** As a user, I want the timeline to load more posts as I scroll, so that I can browse content continuously without manual paging.

#### Acceptance Criteria

1. WHEN the user scrolls within the prefetch threshold of the end of the loaded timeline AND no feed page request is in flight AND the feed is not exhausted, THE Feed_Controller SHALL request the next feed page using the current Cursor.
2. WHEN a feed page is returned, THE Feed_Controller SHALL append only those Posts whose identifier is not already present in the loaded timeline.
3. WHEN a feed page is returned, THE Feed_Controller SHALL set the active Cursor to the page's next Cursor.
4. WHEN a feed page is returned with a null next Cursor, THE Feed_Controller SHALL mark the feed as exhausted.
5. WHILE the feed is marked as exhausted, THE Feed_Controller SHALL NOT request a further feed page.
6. IF a feed page request returns an error, THEN THE Feed_Controller SHALL retain the previously loaded timeline and expose an error state.
7. WHILE a feed page request is in flight, THE Feed_Controller SHALL expose a loading state and SHALL NOT start a second concurrent feed page request.

### Requirement 5: Reels Short-Form Vertical Video Viewer

**User Story:** As a user, I want to scroll through short vertical videos one at a time, so that I can quickly watch and move between clips.

#### Acceptance Criteria

1. WHEN the user opens the Reels viewer, THE Reels_Controller SHALL request a page of Reels through the Backend_Integration_Layer.
2. WHEN a Reel becomes the focused clip AND the user has not manually paused that Reel, THE Reels_Controller SHALL autoplay the focused Reel.
3. WHEN a Reel leaves the focused position, THE Reels_Controller SHALL pause the previously focused Reel.
4. WHEN the focused Reel reaches the end of its video AND the user has not manually paused that Reel, THE Reels_Controller SHALL restart playback of the focused Reel from its beginning.
5. WHEN a Reel becomes the focused clip, THE Reels_Controller SHALL preload the immediately adjacent Reels and SHALL release players for Reels outside the active window.
6. WHEN a Reel has been viewed, THE Reels_Controller SHALL report a view impression through the Backend_Integration_Layer.
7. WHEN the user scrolls within the prefetch threshold of the end of the loaded Reels AND the Reels list is not exhausted, THE Reels_Controller SHALL request the next page of Reels using the current Cursor.

### Requirement 6: Direct Message Optimistic Send and Reconciliation

**User Story:** As a user, I want my sent messages to appear immediately and then confirm delivery, so that messaging feels instant and reliable.

#### Acceptance Criteria

1. WHEN the user sends a Message whose text is non-empty OR whose media set is non-empty, THE DM_Controller SHALL append a Message with a client-generated local identifier in Pending status to the Conversation.
2. IF the user attempts to send a Message whose text is empty AND whose media set is empty, THEN THE DM_Controller SHALL reject the send and retain the current Conversation state.
3. WHEN the backend acknowledges a Pending Message, THE DM_Controller SHALL set the Message server identifier to the acknowledged identifier and advance the Message_Status to Sent.
4. WHEN the backend acknowledges a Pending Message, THE DM_Controller SHALL retain exactly one rendered Message for the acknowledged server identifier with no duplicate of the local identifier.
5. IF sending a Pending Message returns an error, THEN THE DM_Controller SHALL set the Message_Status to Failed.
6. WHEN advancing a Message_Status, THE DM_Controller SHALL advance status only along the order Pending then Sent then Delivered then Read, with Failed reachable only from Pending.

### Requirement 7: Direct Message Realtime Delivery, Receipts, and Presence

**User Story:** As a user, I want to receive messages, see delivery and read receipts, typing indicators, and presence in real time, so that I can have live conversations.

#### Acceptance Criteria

1. WHEN the Realtime_Event_Bus delivers a new-message event, THE DM_Controller SHALL append the received Message to its Conversation.
2. WHEN the DM_Controller receives a new Message, THE DM_Controller SHALL send a delivery receipt through the Backend_Integration_Layer.
3. WHEN the Realtime_Event_Bus delivers a message-receipt event, THE DM_Controller SHALL update the corresponding Message_Status.
4. WHEN the Realtime_Event_Bus delivers a presence event, THE DM_Controller SHALL update the presence indicator for the referenced participant.
5. WHEN the Realtime_Event_Bus delivers a typing event for a Conversation, THE DM_Controller SHALL display a typing indicator for the referenced participant in that Conversation.
6. THE DM_Controller SHALL order the Messages displayed within a Conversation by their creation timestamp, using the server timestamp once a Message is acknowledged.

### Requirement 8: Live Streaming Broadcast and Watch

**User Story:** As a user, I want to broadcast and watch live video with a live chat, so that I can host and join live sessions.

#### Acceptance Criteria

1. WHEN a host starts a broadcast, THE Live_Streaming_Controller SHALL publish the host media through the Media_Engine and SHALL set the Live_Stream state to Live.
2. WHEN a viewer opens a Live_Stream whose state is Live, THE Live_Streaming_Controller SHALL play the Live_Stream using its playback reference.
3. WHEN the Realtime_Event_Bus delivers a stream event, THE Live_Streaming_Controller SHALL apply the stream event to the corresponding Live_Stream.
4. WHEN the Realtime_Event_Bus delivers a viewer-count update for a Live_Stream, THE Live_Streaming_Controller SHALL update the displayed viewer count for that Live_Stream.
5. WHEN a viewer sends a live chat message, THE Live_Streaming_Controller SHALL transmit the chat message through the Realtime_Event_Bus.
6. WHEN a host ends a broadcast, THE Live_Streaming_Controller SHALL set the Live_Stream state to Ended and SHALL release the host media.

### Requirement 9: One-to-One Voice and Video Calls

**User Story:** As a user, I want to make one-to-one voice and video calls, so that I can talk to other users in real time.

#### Acceptance Criteria

1. WHEN the user starts a Call of a given kind AND the local media for that kind is acquired, THE Call_Engine SHALL create an SDP offer and send the offer through the signaling contract.
2. WHEN the Call_Engine receives an incoming Call offer, THE Call_Engine SHALL set the Call_State to Ringing.
3. WHEN the local user accepts a ringing Call, THE Call_Engine SHALL create an SDP answer and send the answer through the signaling contract.
4. WHEN a Call event is applied to a Call, THE Call_Engine SHALL transition to a target Call_State only if the transition is defined for the current Call_State and event.
5. IF a Call event is not defined for the current Call_State, THEN THE Call_Engine SHALL retain the current Call_State.
6. WHEN the user toggles the microphone or the camera during an active Call, THE Call_Engine SHALL update the corresponding media toggle and the transmitted media tracks.
7. IF local media access is denied OR ICE negotiation fails OR the relay server is unreachable, THEN THE Call_Engine SHALL set the Call_State to Failed and SHALL release the acquired media tracks.

### Requirement 10: Realtime Event Dispatch

**User Story:** As a developer, I want server-pushed events routed to exactly one handler, so that realtime features stay consistent and predictable.

#### Acceptance Criteria

1. WHILE the realtime connection state is open, WHEN the Realtime_Event_Bus receives an inbound event, THE Realtime_Event_Bus SHALL invoke exactly one domain handler corresponding to the event type.
2. IF the Realtime_Event_Bus receives an inbound event of an unknown type, THEN THE Realtime_Event_Bus SHALL record a warning and SHALL leave domain state unchanged.

### Requirement 11: Authentication and Token Management

**User Story:** As a user, I want my session to stay authenticated across transports, so that I can keep using the application without unexpected interruptions.

#### Acceptance Criteria

1. WHEN any Backend_Integration_Layer adapter issues an outbound request, THE Auth_Manager SHALL provide the current Auth_Token.
2. IF any adapter receives an unauthorized response, THEN THE Auth_Manager SHALL request a refreshed Auth_Token and SHALL pause dependent operations until the refresh completes.
3. IF an Auth_Token refresh fails, THEN THE Auth_Manager SHALL route the user to re-login.
4. THE Auth_Manager SHALL exclude the Auth_Token from all application logs, including debug-level logs.

### Requirement 12: Realtime Reconnection with Exponential Backoff

**User Story:** As a user, I want the realtime connection to recover automatically after a drop, so that messaging and live features resume without manual action.

#### Acceptance Criteria

1. WHILE the realtime connection state is not open, THE Realtime_Event_Bus SHALL attempt to reconnect after a delay equal to the minimum of the configured maximum delay and the base delay multiplied by two raised to the attempt count.
2. WHEN the realtime connection is re-established, THE Realtime_Event_Bus SHALL re-subscribe to its previously subscribed channels and SHALL flush queued outbound events.
3. WHILE the realtime connection state is not open, THE DM_Controller SHALL queue outbound realtime events and SHALL mark presence as degraded.

### Requirement 13: Media Upload

**User Story:** As a user, I want to attach media to my posts and messages, so that I can share images and videos.

#### Acceptance Criteria

1. WHEN the user uploads a media blob whose size is greater than zero AND whose kind is allowed, THE Media_Upload_Adapter SHALL upload the blob and return a CDN-backed Media_Ref.
2. IF a media upload is interrupted, THEN THE Media_Upload_Adapter SHALL retain the draft and SHALL mark the attachment as failed.
