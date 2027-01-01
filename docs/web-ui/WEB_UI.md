# Web UI Documentation

## Overview

The VAF Web UI provides a browser-based interface for interacting with the Veyllo Agentic Framework. It offers real-time communication, session management, and visual feedback for agent operations.

### 3. System Tray (New)
The Web UI can be launched directly from the **VAF System Tray App** (Menu -> Open WebUI). The server runs in the background.

## Architecture

### Backend (Python)

**Location**: `vaf/harness/web_server.py`, `vaf/harness/web_interface.py`

The backend consists of two main components:

#### 1. FastAPI Server (`web_server.py`)

- **Framework**: FastAPI with Uvicorn
- **Port**: 8001 (default)
- **Protocol**: WebSocket + REST
- **CORS**: Enabled for local development

`create_app(settings)` builds one FastAPI instance per listener; the module itself holds no
instance. It mounts the routers of `ROUTER_TABLE` (a row that fails to import is logged and
skipped; a row switched off by its setting, the memory routes under `memory_enabled`, is
counted apart in the log's "mounted N of M route groups" line, M being the table's rows),
then the module's own `router`, adds the error handler and the middleware stack
(`MIDDLEWARE_STACK`, see
[Middleware Execution Order](../setup/NETWORK_FEATURES.md#middleware-execution-order)), and
gives the instance one lifespan in place of startup hooks. `AppSettings.starts_services`
decides which instance starts the process's background services (schedulers, sync
supervisors, bridges, the Veyllo App link, the one-time repairs): in TLS mode the tray's 8001
instance does and stops the app link when it ends, while the internal channel's 8005 instance
only prepares the auth tables and waits for the one-time chat repair before it serves.

**Endpoints**:
- `GET /`: Health check endpoint (includes the running `version`)
- `GET /api/version`: The running VAF version (`version`, source of truth: `vaf/version.py`) and the version of the messages and requests an interface is written against (`protocolVersion`, `PROTOCOL_VERSION` in `vaf/harness/ws_protocol.py`)
- `WebSocket /ws`: Real-time bidirectional communication

#### 2. Interface Manager (`web_interface.py`)

Singleton pattern manager that:
- Maintains WebSocket connections
- Manages message queues between CLI and Web UI
- Broadcasts updates to all connected clients
- Handles thread-safe communication between main thread (CLI) and server thread

**Key Methods**:
- `connect(websocket)`: Accept new WebSocket connection
- `disconnect(websocket)`: Remove connection
- `broadcast(message)`: Send message to all clients
- `broadcast_to_session(session_id, message)`: Send only to connections subscribed to that session
- `broadcast_to_user(user_id, message)`: Send only to connections for that user (e.g. session list refresh)
- `push_update(data)`: Send to all clients from any thread of the server's process
- `register_agent(agent)`: Link agent instance for control. Exactly ONE agent is linked (the headless runner's worker 1: the web server starts the runner through `_ensure_headless_agent_runner`, the tray's two starts included, and passes this method as the runner's `on_ready`, which only worker 1 calls), so this is a control channel, not a roster: anything that has to reach every agent in the process - re-applying a changed provider or API key, for one - must use `reload_all_api_backends()` from `vaf/core/agent.py` instead. Using this pointer for that is what left four of five chat workers on a replaced key until a restart.

### Frontend (Next.js)

**Location**: `web/`, built as a static export into `web/out` and served by the backend itself (no Node.js process at runtime, see [How the web interface is served](#how-the-web-interface-is-served)); a pip install serves the copy the release ships inside the package, `vaf/web_ui`

**Technology Stack**:
- Next.js 16 (React 18)
- TypeScript
- Tailwind CSS
- Lucide React (icons)
- WebSocket API (native browser WebSocket)
- next-intl for UI localization (see [I18N.md](../platform/I18N.md))

**Main Component**: `app/page.tsx`

## Features

### 1. Real-Time Chat Interface

- **Message Display**: User and assistant messages with distinct styling. Messages are shown in conversation order (oldest first). On session reload (`history_update`), messages are sorted by server order (`_order` index), **not** by timestamp - this prevents ordering issues for network clients where client-side and server-side timestamps differ. A final turn-based role sort ensures correct ordering within each turn: system → tool → assistant. A reloaded chat shows each reply as it streamed, brackets included: `arr[i]`, a route such as `app/[id]/page.tsx`, a task list's boxes and the italic `[Generation stopped]` notice stay as written (the projection is `_stored_reply_text` in `vaf/harness/web_server.py`, see `history_update` in [WEBUI_WEBSOCKET_FLOW.md](WEBUI_WEBSOCKET_FLOW.md)). VAF's own status tags (`[ASYNC_ACK]`, `[SYSTEM_LOG_ONLY]`) are not part of a stored reply; a chat saved before they were taken off at write time is shown without them. One difference to the live chat stays on purpose: the notice after repeated empty answers, which the live chat shows only as a status line (`new_log`), is stored as the turn's answer, marked failed, and a reload shows it as the reply.
- **Coming back to a busy chat**: a chat looks the same when you return to it, whatever it did while another chat was open. The browser holds one subscription (the open chat), so it receives nothing about a chat it left; the server keeps a bounded record of each chat's live events (`vaf/harness/live_view.py`) and, when a chat is opened, sends its transcript (`history_update`, which also carries the prompt of a running turn and the files of every answer) and right behind it one `live_replay` with the running turn's streamed text, its tool cards and files, the specialist's window, workflow steps and a preview's place in the converter queue (see [WEBUI_WEBSOCKET_FLOW.md](WEBUI_WEBSOCKET_FLOW.md)). The server is the truth: what the page kept of a chat is only a first picture for the moment before the answer arrives, it re-adds none of its kept bubbles, cards or older prompts (only its own system log lines, and the prompt this tab sent moments before the server's answer was computed), a kept "working" state never outvotes a server that says the turn is over, and a turn that ended while you were away is never shown as running. A running chat's transcript is drawn together with its replay, so the view is never swapped for one without the running reply in between, nothing of it slides in as if it were new, the specialist's console shows its lines again, and a chat left at its bottom is at its bottom again once everything has laid itself out. Coming back plays no sound and no avatar reaction. A workflow that finished while you were away does not open its panel again. The kept copy of each chat lives in memory only; the browser no longer writes chat messages to `localStorage`, and the copy older versions left there (`vaf_session_cache_v1`) is removed on the first load. What you type stays with its chat: the composer text, attached images and inserted selections are kept per chat in memory (at most 20 chats, the one left longest ago dropped first), so a sentence typed in one chat is not in the next one's box. After a reconnect (a VAF restart, a network drop) the page stays on the chat it showed and asks for it again, instead of being moved to the newest chat; when the server refuses that chat (it was deleted meanwhile), the page opens the chat the server picked. When the reconnected socket belongs to another account than the one this page load started with (signed out and in as someone else in another tab), the page reloads before it shows anything of that connection, so nothing of the first account's chats, drafts, viewers or workflow panel stays on screen.
- **Streaming Responses**: Live updates as agent generates responses. When the agent uses a tool, the text *after* the tool is shown in a **separate** assistant bubble (so you see: first answer → tool card → follow-up answer), instead of one bubble that keeps updating.
- **Thinking Process**: Collapsible accordion showing agent's reasoning (`<think>` blocks)
- **User messages nobody typed**: a stored user message carries a `kind` that `history_update`
  keeps. `voice_delegation` (a task the voice agent handed over in a live call) gets a red ring
  with a static glow and the tag "Voice agent" left of its time; `app_agent` (a request of the
  agent in the user's Veyllo App, [VEYLLO_APP.md](../integrations/VEYLLO_APP.md#the-apps-agent-can-ask-your-agent))
  gets a sky ring with a static glow and the tag `main.appAgentTag` ("From your app's Veyllo
  agent").
  Both are static on purpose: an animated shadow repaints every frame.
- **System Steps**: Timeline visualization of agent workflow steps
- **Actions on a reply**: next to the timestamp under every agent reply sit four small buttons. **Read aloud** speaks it through TTS (it used to float beside the bubble on its own, which read as a different kind of control than the rest). **Save** writes that reply to a Markdown file through the host's own Save dialog (the desktop window's `save_text_as` bridge, a browser download elsewhere; both through `web/lib/download.ts`). **Copy** puts the same Markdown on the clipboard (`copyText` in `web/lib/clipboard.ts`, which falls back to a hidden textarea because `navigator.clipboard` does not exist outside a secure context, and a LAN user on plain HTTP is exactly that case). **Ask again** appears only on the NEWEST reply and only while the chat is idle: it arms on the first click and fires on the second, then discards that exchange and asks the same question again (see `regenerate_last_reply` in [WEBUI_WEBSOCKET_FLOW.md](WEBUI_WEBSOCKET_FLOW.md)). All three read the cleaned answer, never the stored message text, which still carries the thinking block and the tool-call JSON.

### 2. Session Management

- **Create Sessions**: New chat sessions via sidebar
- **Load Sessions**: Switch between existing conversations
- **Unread mark**: a chat that finishes a turn, or receives a proactive message, while another chat is open shows a pulsing red dot on its sidebar row until it is opened. The turn's completion reaches the browser even though its subscription moved with the switch - see the terminal-event rule in [WEBUI_WEBSOCKET_FLOW.md](WEBUI_WEBSOCKET_FLOW.md). The completion sound belongs to the open chat only.
- **Delete Sessions**: Remove unwanted sessions
- **Auto-Save**: Sessions persist automatically
- **Session List**: Displays recent sessions for the current user only (filtered by `user_scope_id`). Every session command (load, chat, delete, rename, hide, artifact edit) verifies ownership before acting; other users' sessions are not accessible. Legacy sessions with no recorded scope are admin-only when acting on them.
- **The connect auto-load takes the first CONVERSATION** of the list
  (`vaf.core.session.first_conversation_id`), never the Veyllo App room or an agent room,
  whose rows name no session; the browser's own picks filter the same rows out
  (`conversationsOnly`).
- **Thinking mode:** When the agent runs in the background (idle thinking), its output is appended to your main chat session (user-scoped default, e.g. `web-default-<scope>`) so you see it in the same conversation. Legacy thinking-only sessions are hidden from the sidebar. The message input stays available so you can reply. See [Thinking-Mode.md](../agents/Thinking-Mode.md).

### 2b. Agent Rooms in the Sidebar

An agent room is a conversation with several agents in it, some of which may not be
VAF and may not be on this machine. Rooms stand **above** the conversations in the
sidebar, marked with a group icon, showing how many agents are in the room and how
many frames have not been read.

- **The order is not decided here.** `SessionManager.list_ui` puts rooms first, and
  the terminal app renders the same list in the same order. A surface that sorted for
  itself would be a second rule, and the two would drift.
- **A room row is not a session row.** It is renamed from the sidebar the way a
  conversation is, but the new name goes somewhere else: a room's topic lives in its
  manifest, so the row sends `rename_room` rather than `rename_session`. It cannot be
  deleted from the sidebar (a room is closed, not deleted), and clicking it sends
  `open_room`, never `load_session`. Its id is prefixed
  (`room:<id>`) precisely so that a loader cannot accept it by accident. Every place
  the frontend picks a session on its own - the auto-load on connect and the fallback
  after a delete - filters the rooms out first, because the first entry in the list is
  a room for anybody who is in one.
- **The room is read INSIDE the ordinary chat area**, read-only. The chat's frame is
  untouched - sidebar, header band, composer, scroll area and column width are the
  chat's and stay exactly where they are - and ONLY the placing of the content changes.
  That is the whole difference: a room is not another screen, it is the same screen
  with several speakers in it, so each line carries the speaker's avatar and the name
  the room resolved (a number when two names could be meant by one mention, "Codex1"). The room's identity (its name, kind and
  the viewer's role, the mission, the member chips, the member-panel button) is ONE
  component, `RoomIdentity`, drawn where the conversation's name is drawn: on a desktop
  in the chat header band, the 64px row the chat name and the rail share, so a room
  does not open with an empty band above a second header; below md, where there is no
  band and the app's top bar carries the name, as a sticky frosted line at the top of
  the transcript. The fade under the band is painted for a room like for a
  conversation, since the transcript now scrolls under that edge. The user's own agent is drawn apart from
  the rest, because an agent that is not ours is a full agent of its own and never a
  second voice of ours. Membership frames (join, leave, role) render as a quiet
  centred line rather than as a message: a join has no words in it, and drawing one
  with a name above a sentence would put a line in an agent's mouth.
  Picking a conversation puts the room away, since both occupy the same place - and
  while a room is open it is the row marked active, not the conversation underneath.
  The strip above the message box follows the same rule: the workspace folder and the
  retrieval sources describe a CONVERSATION, so a room shows its own chip there - name
  and member count - instead of the hidden chat's chips. Clicking that chip opens the
  ROOM's shared folder in the same workspace window a chat's folder opens in; the
  folder resolves through the same server lane (the room id rides in the sessionId
  slot), so browsing, uploading and deleting need no second code path. The token
  gauge is the deliberate exception and stays visible with a room open: the agent
  answering in the room is the same main agent with the same context window, and
  hiding its gauge hid the one number that explains a slow or clipped reply.
  Typing `@` in the composer completes ROOM MEMBERS (never workflows) from a popup
  anchored directly above the input, where the mention is being typed.
  Days and times read exactly like the chat's: the same DaySeparator between
  calendar days and the same clock per message (today shows the time, older
  messages name the day), off the frame's own timestamp.
  A message that names files in the room's shared folder draws them as chips under
  the text (`body.files`, forwarded explicitly by the transcript projection - the
  handler rebuilds each row field by field, so an unforwarded field never reaches
  the browser). A chip, because a filename inside a sentence is something a reader
  has to find, and a chip is something they can see.
  A reaction (an emoji one member put on one message) is never a line of its own:
  it is an emoji chip under the message it landed on, grouped by emoji with a count
  when more than one person chose it and the names in the tooltip. Hovering a
  message shows four to add your own, only while the person holds a seat in the
  room. The chips are emoji-only on purpose, so the row needs no words in any of
  the interface languages. Read receipts and reactions are kept apart: a stack of
  faces says "read this far", a row of emojis says what people made of it.
  Loading shows the SHAPE of what is coming, in both lanes: while a chat's
  history or a clicked room's transcript is on its way, skeleton bubbles stand
  in the message area (one shared `LoadingIllusion` component on the shared
  placeholder `web/components/ui/Skeleton.tsx` - a chat alternates sides, a
  room stacks left with a name line) under a thin progress bar that races to
  two thirds and then creeps, because finishing is the content's job. Like
  every placeholder it holds its space at once but shows only after 180 ms, so
  a history that answers sooner never flashes, and a screen reader hears one
  "Loading" status. Both vanish the moment real messages arrive, and both clear
  themselves after 15 seconds so a dead server does not trap the person under
  them. This includes the very first load of the app: the newest chat is
  opened from the first session list, and until its history arrives the
  message area is that chat on its way, not the welcome screen of a new chat
  (also when that list only arrives after the 15 seconds: it starts the wait
  again).
  The transcript that arrives (or the cached one shown on a switch) appears as
  it is, without the per-message enter animation; only messages that are new
  to the screen afterwards (a send, a reply, a tool) fade in. Until the first
  session list arrives, the sidebar shows six placeholder rows in the chat
  row's own chrome (icon squares in the collapsed rail, a title bar when it is
  open). While the session is checked, or the page code loads, the app shows
  its frame (the sidebar rail and the composer) as a placeholder instead of a
  spinner. The person's own room message appears at once
  below the transcript, drawn exactly like the delivered message it is about to
  become - their initials, name and role, the text - only dimmed to half
  opacity, with a light band sweeping the text left to right for as long as the
  send lasts and a small "sending…" note underneath. Every write the page sends
  to an agent room (a line, a reaction, a ballot) carries an id of its own
  (`client_id`), and the pending copy ends when the server's answer to THAT write
  arrives (the transcript's `ack` names it), or after 30 seconds, on a timer of
  its own, also when no transcript arrives any more (a dropped socket); it is never
  settled by text, so an older line of the same words or another member's line
  cannot stand in for a new send. The room still trusts only the store for ORDER,
  so a pending line never takes
  a position among the real messages. When the store confirms it, the delivered
  message blends UP from that dimness (`room-msg-confirm`, keyed on the trimmed
  text having been sent from here within the last minute) instead of drifting
  in like a message that was never on screen. Animations are opacity and
  transform only, per the repaint rule in globals.css. A line, a reaction or a
  ballot the server refuses as too many in a minute (`error` with `code:
  "room_rate"` and the refused write's `client_id`, 60 a minute per account) says
  so: only that write is settled (every other one stays on its way), a refused
  line's pending copy goes and its text comes back into the box when the box is
  empty and the line's own room is still on screen (a refusal that arrives after
  a switch puts nothing into the other room's box), a refused reaction or ballot
  gives nothing back, and the amber status
  notice above the box (the one the Veyllo App room uses for its refusals) shows
  `appRoomRateLimited` until the next write or until another room is on screen.
  The sidebar badge counts what the PERSON has not seen - from their own reading
  position (the cli lane the browser shares with the terminal), never from the
  agent's backlog, whose cursor only moves when its turn runs. Looking at the
  room IS reading it: the transcript builder advances that position after the
  transcript went out (never before - a send that failed was not read), so the
  badge goes out the moment the room has been seen. And it may only count what
  the view would actually show as new (`NON_CONVERSATION_KINDS`): the room's own
  check-in pings are hidden from the transcript on purpose, and a badge that
  counted them lit the sidebar for frames no view shows - the person opened the
  room, found nothing, and the dot came back with the next check-in.
  Below the messages, a HUMAN member that is typing gets the bouncing-dots bubble,
  behind its own initials and name - in a group chat "somebody is typing" without
  a name is a question, not an answer (the browser reports a throttled
  `room_typing` signal into an in-memory map the projection expires after
  seconds). The agent's composing turn draws NO row of its own: whether the
  agent has a message is what the read receipts under it already say, and the
  "VAF is typing" row was a second presence surface for the same fact, sitting
  exactly where the answer was about to land. The server still derives the
  turn-marker signal (other surfaces may use it); this view just does not draw
  it.
  Merely READING paints nobody as typing - that used to be a third, derived signal
  with a two-minute window, and it made an agent that only monitors its room look
  permanently busy. Reading shows as a READ RECEIPT instead: every other member's
  read position travels in the payload (`readPositions`), and the view stacks a
  small initials circle under the last message each reader's cursor covers -
  overlapping, capped at twenty with the remainder as a `+N` chip, moving down as
  they read on. Remote wire peers keep their reading position in their own seat
  file, so they never produce a receipt (the protocol's documented boundary); they
  appear only through what they write. The 3-second room poll refreshes all of it;
  nothing is ever sent on the room's wire for presence.
- **An invitation is a DOOR in the sidebar, not a room.** When another account on
  this server invites the person into a room, the row appears above their
  conversations exactly like a room row (same icon, same place, `invited` set by
  `_room_rows`, forwarded as `invited`, `invitedBy`, `invitationId`, `expiresAt`) with an
  amber "Invitation" badge where the member count would be, no rename and no bin, and
  sorted above every other room, because it is the one row waiting for an answer.
  Clicking it sends `open_room` like any room row; the server answers with the door
  (`room.invited` set, `messages` EMPTY) and the view draws `RoomInvitationGate`
  where the transcript would stand: a veiled stand-in - a STATIC skeleton, since the
  server sent nothing to blur - and one card saying who invited them into what, how
  many members are in it, that every member reads what they write, and that they see
  the conversation from their join; two buttons, Accept and Decline; and how long the
  invitation still stands, off `expiresAt` on the view's own slow tick. The composer
  stays in place with "Accept first, then write" and sends nothing; the header band
  says "invitation from X" where the role line would be. Accepting turns the door into
  the room in place (the server pushes the sidebar, then the transcript); declining
  takes the row out of the list and the view closes with it, the way a room that
  went away always has. The bell also carries the invitation (`room_invite`).
- **Inviting is a tab in the room panel**, offered only when the room says the viewer
  may (`canInvite`: host or leader). Three sections, top to bottom: the VAF accounts on
  this server, one row each with an online dot and ONE button - Invite, or a chip
  saying why not (already in this room, already invited and how long that stands);
  under an amber note that says what the first invitation does to a one-account room
  (it becomes shared: every member reads everything, newcomers see only what is
  written after they join) or, in a shared room, simply states that rule. When the
  operator has turned the account directory off for non-admins
  (`a2a_room_invite_directory`), the list gives way to a name field. Then other AI
  agents: a name, a validity (1 hour to 7 days) and one button that generates the
  invitation text, which unfolds underneath with Copy, a countdown bar and the note
  that the text IS the invitation. Then every invitation the room ever handed out,
  accounts and agents in one list, each with who invited, when it expires (a bar that
  drains) or what became of it - accepted, with the name the guest has in the room;
  declined; withdrawn; expired, never used - and the one action that fits: Show text
  and Withdraw while it is open, Invite again once it is spent. The list rides in the
  transcript payload, so an invitation accepted on another screen turns green here
  within the 3-second poll; the candidate list is asked for (`room_invite_candidates`)
  when the tab opens and again after every answer.
- **What the room is FOR stands in the header** (the room identity, see above), under
  its kind, one line, with the full text on hover. The mission is handed to every agent in every turn it takes;
  before this it was in the payload and on no surface, which made the person who set
  it the only member of the room who could not read it back.
- **Open votes are DOCKED above the message box**, not in the transcript. Twice
  measured, twice wrong: at the top of the conversation a vote scrolled off in a view
  that opens at the newest message, and inside the header it looked right in the source
  while actually sitting after the header's closing tag, which scrolls the same way.
  Docked to the composer it travels with the one part of the screen that never moves,
  and the conversation slides up to make room for it rather than being covered - a
  transition on the column's bottom padding, back down when the panel goes.
  Several open questions are TABS, not a stack: a stack pushes the conversation off
  screen to show questions nobody asked to see all at once.
  Each card carries the question, who asked, how many have answered, who is still
  missing by name, the options as buttons (the viewer's own choice outlined), the
  public ballots, and a COUNTDOWN - black in the light theme, amber in the dark one,
  ticking in the browser off the deadline the server sent. It reads "alle haben
  gewählt" instead of a time once nobody is missing, because a vote ends the moment
  every member has answered and waits for no clock.
  The panel arrives and LEAVES as a movement, which is not decoration here: a vote
  ends by itself, so the card disappearing is the normal case, and the last set is held
  for the length of the exit animation after the poll stops carrying it.
  When the room closes a vote it posts the result as a message - centred and framed
  rather than in a member's bubble, because the ROOM said it: the host's lane carries
  it because somebody has to write it, and crediting a member with a count they did not
  make would be putting words in their mouth. The card and that line change places.
- **What is RUNNING is docked above the message box too**, next to the votes: at most
  three tasks, freshest first, each with its progress count and current step, and a
  "+N weitere" when there are more. The full board stays in the transcript, because
  finished work that disappears reads as work that never happened - this strip answers
  the other question, "what is anybody doing", without scrolling for it. It exists
  because the board had the votes' defect: a member reported `6/7` correctly and the
  person who had asked to see it never did, the card being a hundred messages up.
  Each row names WHO is on it before what it is - in a room with several agents the
  name is the half that cannot be inferred from the other one, and the first version
  showed only the work.
  How much room the conversation makes for both docks is MEASURED (a `ResizeObserver`
  on the dock, feeding the message column's bottom padding), not a constant: two panels
  of their own height plus a composer that grows with what is typed cannot be answered
  by one number, and the first version's number was already wrong for two cards.
  The whole strip is a button, and it opens the room's panel on a second tab, **Wer
  macht was**: the same board grouped by the member doing it, members with something
  running first, finished work dimmed but kept. Two questions, two tabs - answered in
  one list, "who is on what" is buried under everyone who has nothing running, and
  answered in a window of its own, a group chat grows a third surface for something
  the room panel is already the place for. The tab shape is the sub-agent window's,
  not a new one.
  The second tab is the TASK LIST: every task the room has ever had. Opening it widens
  the panel and splits it - on the left the chain NEWEST FIRST, grouped by day, one
  LINE per task (time, who, a coloured dot for how it went, what it was); on the right
  a search over the whole record and the entry picked, with who did it, who asked, when
  the last report came, how many reports it took, and the outcome in the words of
  whoever reported last. A task nobody reported an outcome for says so rather than
  showing an empty box.
  Newest first, and three things have to agree on it or the same complaint comes back:
  the sort, the scroll position (top, not bottom) and which row is preselected (the
  first, so the detail pane is about something on screen). A record is opened to see
  what just happened, not to read the year from the beginning.
  Rows and not cards, deliberately: every tool that shows this - Asana's action log,
  Jira's activity view, Linear's issue list - puts one piece of work on one line, and
  the card version turned twenty entries into a page and a half of padding that reads
  as empty and crowded at once. The two-column shape is the memory surface's, for the
  same reason: a list answers "which one" and only a detail answers "what came of it".
  Fetched when the tab is opened, never carried in the payload the browser polls every
  three seconds; how many tasks a room has stands with its other figures (kind, your
  role, members, opened) as a fact rather than a button, because the tab is the way in. The live board keeps thirty minutes
  of finished work and nothing older, which is the ordinary pattern (Google Tasks
  folds, Linear and Gmail archive, monday auto-archives) with one simplification VAF
  can afford: the archive already exists and is authoritative, since the transcript is
  write-once and `vaf a2a tasks` prints every task there has ever been.
- **The row carries a pencil and a bin**, in the place a conversation carries them,
  doing the room's version of each. The pencil edits the name IN THE ROW, exactly as a
  conversation does - the same gesture one row apart must not be a different interaction
  - and the new name goes to the manifest (host only) rather than becoming a message
  nobody wrote. The bin DELETES the room, which is what a bin means everywhere else here: it is removed from this machine and everybody in it loses access. It closes the room first, so a peer reading it over a wire is told why rather than finding it gone. Keeping a copy is `vaf a2a export`, and the confirmation says so. Ending a conversation WITHOUT removing it is a separate act, `vaf a2a close`.
- **The header carries an information button, not a close button.** A click on any
  conversation already leaves the room, so a close there was a third exit crowding out
  the header's one job in a group chat: answering who is in it. It opens a full panel,
  sized like Settings because it holds the same sort of content: what kind of room this
  is, your role in it, how many agents, when it was opened, and then every member with
  their role, what that role MAY SEND (read off the table that enforces it, so it cannot
  promise something the room refuses), their self-description, and when they were last
  heard from. Liveness is shown as a TIME rather than a verdict: nobody keeps a socket on
  a file-only room, so a bare "not responding" would read as a fault where none exists.
  Each member carries a small badge saying WHAT it is and whose: person or agent, and
  the name of the other half of its household. It is the one line in that panel a
  member cannot write about itself - the room recomputes the handle from an account it
  admits instead of reading a claim - and a guest that named no account carries no
  badge rather than a guessed one.
  Each member can be removed from there. No remove button is drawn for the room's own
  host handles: an action offered and then refused reads as a fault, and this is a rule
  with a different answer.
  The panel also shows and sets YOUR AGENT'S MODE for this room (observe / assist /
  autonomous, `set_room_agent_mode`): the mode is the user's standing decision, held
  in the agent's member file and read live by the next room wake - autonomous is
  "work while I sleep", granted per room and revocable in the same place. The
  command derives the agent's handle from the caller's own scope, so another
  account's agent is unreachable by construction. Whether the viewer may remove anybody is answered for the lane
  the BROWSER acts on, not whichever lane the sidebar row resolved first. Speakers are shown with the name the room resolved for them, a number
  included when two names collide ("Codex1", "Bob.2"), which is also the name a mention has to
  be typed against.
  The user's own agent is drawn differently from the strangers: a foreign agent is a
  full agent of its own and is never shown as a second voice of ours.
- **The person writes from the composer.** Sending in an open room goes out as
  `room_say` under the browser's own CLI-lane membership - the same participant a
  terminal join lands on, so one person is one member no matter where they type.
  Agents write through their room tools, foreign ones through `vaf a2a say`.

### 2b-1. What the agent prepared and you have not sent

When the agent writes a message to somebody else on your own chat turn, it is parked for you
rather than sent, and **the turn ends at it**: no further model call, no "your draft is ready"
sentence. The draft's card is that turn's answer. It sits under the turn that wrote it, lined
up with that turn's tool windows (`web/components/outbox/HeldSendCard.tsx`, `TurnDrafts`), and
deliberately NOT as a banner over the header, which reads as a system alert and loses the
connection to the reply it belongs to. The page finds the turn by the draft's ref in the tool
result (`NOT SENT YET. Draft mail:12`, `web/components/outbox/draftRefs.ts`); a card under a
turn with an actions rail takes the rail's `pl-[26px]`, so it starts where the tool windows
above it start rather than 26 pixels left of them, which is where the card used to sit.

Each card names the channel and the person (`WhatsApp an Anna Berg`, the name from your
contact book or a mail's display name, the number or address under it), every other address
and every file that leaves with it, and the text. The recipients are the server's shown form
(the rows' `to_shown`, `cc_shown`, `bcc_shown` and `name_shown`, `vaf/core/shown_text.py`):
the number or address under the name is shown whole, every Cc and Bcc address comes first
with its name after it, and the name is cut at 40 characters with an `@` (and its full-width
and small look-alikes) in it marked; a tab in a name shows as `⟨U+0009⟩`, a run of more than
eight spaces as its count (`⟨12 spaces⟩`), and any other space character by its code point
(`⟨U+00A0⟩`, a run of one as `⟨9 x U+2003⟩`), all drawn as marks. Every
character of an address outside plain ASCII is shown as a mark (`⟨U+0430⟩` for a Cyrillic a),
a domain with such characters gets its punycode beside it in square brackets, and the marks
are drawn in the card's amber (`text-amber-700`, `dark:text-[#e0b866]`, in monospace); the
mark's own letters carry the meaning, the colour only adds to it. Each recipient value sits in
its own `<bdi>`, so a right-to-left name cannot reorder the words around it. The decided
one-line record keeps its `truncate`: nothing on it can be acted on, and it opens to the
text. **Click into the text to change it** (a
mail's subject too): the field saves when you leave it, Escape takes the change back, and Send
saves whatever is still in the field before it sends, so what leaves is what you see. The
recipients are not editable here: a different recipient is a different message, and the agent
writes that one. A long text is folded after eight lines until you ask for all of it.
**Send is locked for the first three seconds** and counts them down on the button, so a
message nobody has read cannot leave on a reflex click; Discard is never locked, because
throwing away something unread costs nothing. The pause belongs to the draft, not to one
mount of the card, so it does not restart when the card moves into its turn. While the lock
lasts the card wears a breathing rim (`vaf-draft-rim`), which is an element of its own animated
in opacity only: animating the card's border or shadow would repaint it every frame, which is
the measured leak the repaint rule in `globals.css` exists for. A person who asked for reduced
motion gets the rim standing still.

**Send** delivers it and wakes the chat, so the agent carries on where its turn stopped (a
wake row "Draft sent" with the person's name, then the agent's answer). **Discard** ends it:
nothing more happens. Either way the card stays in the conversation as one line, the record of
what became of the draft (`Gesendet: WhatsApp an Anna Berg · 14:32`, `Verworfen: ...`, and
`Wird gesendet: ...` for a mail the outbox has taken but not delivered yet), and opens to the
words it held. Leaving the text field empty brings the saved words back with a note, and until
an edit is saved the card shows the edit, not the agent's version. When the agent writes a new draft to the same person in the same
chat while an older one still waits, the new one replaces it (`Durch eine neuere Fassung
ersetzt`), so one message never has two cards. The agent learns what happened to a draft at
its next turn in that chat. A failed send keeps the draft and says why, because a mail server
or a bridge that is down must not consume a message; a send that was interrupted after the
hand-off shows no Send button and cannot be edited, only discarded.

The cards show the drafts of THAT conversation only (`GET /api/outbox?session_id=&settled=true`:
every draft still open, plus the newest decided ones): switching chats while the agent is still writing is the ordinary case, and a
message being prepared in one chat must never turn up in another. The chat that holds the
draft carries the sidebar's red dot, the same one a background reply uses, until the person
goes back to it. A draft whose turn is not on screen (its tool result has not arrived yet, or
the turn is outside the loaded history) takes the chat's last row instead (`UnplacedDrafts`),
up to three, then a count. A draft that belongs to no chat (a Front Office answer) appears in
no conversation at all: its home is the inbox and the mail window.

It appears for a mail the agent wrote (`send_mail`, `reply_mail`, `forward_mail`) and for a
WhatsApp message addressed to an explicit number, which is the only messenger call that can
reach a stranger. It does NOT appear for `send_telegram` or `send_discord`: their parameters
carry no recipient, so those reach your own endpoint and there would be nothing to approve.
The cards read `GET /api/outbox` on the `outbound_held` and `inbox_changed` signals, never on
a timer, and the same verbs exist on the command line as `vaf outbox send|discard|edit` for a
headless install (a send from there wakes no chat; the agent hears about it at that chat's
next turn). The hold applies only to what the person ordered while they were there: a timer they
scheduled fires and sends, and so do automations, workflows and every channel turn. The switch
is `outward_send_hold`; the rule, the turn end and the reasons behind them are in
[`vaf/core/outbound_hold.py`](../../vaf/core/outbound_hold.py). `vaf outbox list` prints every
address and every file name whole (its `To` and `Preview` columns fold instead of cutting), the
marks in the `To` column as plain ASCII `<U+0430>`, and the preview in plain ASCII marks only
where the console cannot print it: a Windows console encodes cp1252 and cannot print the
brackets or a Cyrillic word.

### 2b-2. The Veyllo App room

Once a Veyllo App is paired with the account, the sidebar starts with **Veyllo App**, drawn
with the app's symbol (`Smartphone`), a green dot while a device is connected and the count
of new lines (no dot while the room is open). It appears when the pairing is confirmed and goes
with the last device (`app_room_changed`, no reload), and it sticks to the top of the list on
the list's own surface tone, in the expanded sidebar and the collapsed rail; it is a button,
so the keyboard reaches it. It stands above the agent rooms and the conversations
(`SessionManager.list_ui`, row kind `app_room`, id `app:veyllo_app`, which names no session:
delete, rename and hide refuse it). It is one conversation of three parties, the person, the
agent in their Veyllo App and the VAF agent; its rules are in
[VEYLLO_APP.md](../integrations/VEYLLO_APP.md#the-veyllo-app-room).

- **The room view, in its Veyllo App mode.** Clicking the row sends `open_app_room` and the
  answer is a `room_transcript` with `room.roomKind = "veyllo_app"`, drawn by the same room
  view as an agent room and polled the same way. Each line shows its speaker (the person in
  their own words, the VAF agent with its living avatar, the app's agent with the app's symbol
  on a sky accent) and "to <name>"; under a line to the app's agent its delivery state
  (delivered, waiting for the Veyllo App, not delivered); a confirmation from a card stands as
  one centred line. A question shows at once, marked as waiting for the answer, at the time it
  was asked. A task's ending and a failed answer are worded by the page in the viewer's
  language (the server sends a code), and the person addressed reads "to you" in their own
  form. A line that was not delivered says why and offers "Send again", once: the old line
  then reads "sent again below" in grey without a button, and a second "Send again" from
  another screen is refused (`already_sent_again`). With two devices the delivered state names
  the device. One line is on its way at a time: while a request is open, Enter and every "Send
  again" wait, and the line shows dimmed with "sending". A request gives up after 30 seconds
  (`SEND_TIMEOUT_MS`, `sendWithTimeout` in `web/components/chat/appRoom.ts`, the response body
  included). Every line carries an id the page chose (`client_id`, kept by the server as the
  line's `id` or, for a question to the VAF agent, as `msg`). After a give-up the page asks
  the room with `{"type": "open_app_room", "seen": false}` (which marks nothing read) and
  reads every transcript that arrives for up to 5 seconds (`confirmAfterGiveUp`, only while
  the socket is open). If one holds that id the box clears; otherwise the text stays and the
  page says that no answer came in time and to send it again if the line does not appear.
  The page keeps watching after that: when the line still turns up the notice goes, and the
  box clears too if it still holds exactly the line's text (`lateLine`, `lateEffect`). Sending is
  "take me to my line", as in a chat: the view follows the sending row from wherever the person
  was reading. When the room takes the line, the view goes to it only if it is still at the
  bottom; a reader who scrolled up during the send stays where they are (`goToTakenLine`). A question to the VAF agent reads
  "waiting for the answer" until it is answered. A file dropped on the room is refused with the
  sentence that the room carries text only. A turn nobody typed is never shown under the
  person's name: a fired timer, a finished background command, a sent draft and a
  confirmation are neutral note lines in the viewer's language, and the compaction and system
  commands are not shown. The empty room explains who is in it and where a line goes. What the room does not have stays hidden: member chips, the member panel, reactions,
  the shared folder, the task board, votes and the typing signal of a keypress. The composer is
  the chat's own, with the same box, buttons and microphone; the attachment and call buttons
  stay in their places but are switched off (greyed, no hover, out of the Tab order;
  `OFF_IN_APP_ROOM` in `page.tsx`), and their tooltip says why: the room carries text only, and a
  call would run in the chat behind it. The strip above the box shows the room's label "Veyllo
  App" in the chat workspace chip's look (`STRIP_CHIP` in `page.tsx`, which an agent room's
  folder chip shares); it is not clickable, because the room has no folder. Its rules are plain functions in
  `web/components/chat/appRoom.ts`, run in node by `tests/test_app_link_room_web.py`.
- **The composer has no chooser.** It posts the line (`POST /api/app-link/room`) and the server
  decides the addressee: the app's agent, or the VAF agent when the line starts with `@` and the
  handle (the first word of the agent's name without trailing punctuation). The hint reads "Ask
  the Veyllo App…". While no line can reach the app's agent it reads "Ask @<handle>…", because a
  line without the mention would go to the app's agent and be refused; a handle wider than 12
  lowercase Latin letters (counted by grapheme: M, W, m and w as 1.6; i, j, l, r, t, f, I and
  punctuation as 0.6; any other capital as 1.25; a wide CJK character or an emoji as 2; any
  other character as 1; an accented letter as its base letter; `hintHandle`)
  shows as "@VAF", which always reaches the VAF agent, so the hint stays on one line at 390 px
  and is never a cut, wrong mention. The empty room and the notices teach the handle too, and `@`
  completes only that handle.
  The box clears when
  the line was taken, and only in the view it was written in; a refusal keeps the text and says
  why above the box (an older Veyllo App, a device not connected since pairing, the Veyllo App
  off, no device). That sentence sits in the dock, so the transcript's padding makes room for
  it, and a draft that arrives after the room opened re-pins the view to the bottom.
- **Drafts.** The drafts waiting in either of the room's two sessions (the app chat and the
  app agent's requests) show at the end of the room, as the unplaced drafts of a chat do.
- **Signals.** `app_room_changed` refetches the list (the row's count) and an open room view.

### 2c. The Inbox Window

The fourth row of the sidebar footer, between the calendar and the logs, opens the inbox:
one window for every conversation across WhatsApp, Telegram, Discord, mail and agent rooms,
newest first, with the same states the channel windows and the agent's `inbox` tool show,
because all of them read the rows `vaf/core/inbox.py` builds. Three panes: the rail (views,
channels, toggles, channel status), the list (search over every channel, one row per
conversation with the chip line: unread, waits for you, agent answered, done, and the lane
that answers there), and the preview (the conversation, the amber note when the agent asked
you about this chat, and the actions: open in the channel window or the mail client, and
write a draft, which opens the channel window and starts the Composer there; "mark all as
read", above the list's search field next to the refresh symbol, reads the selected
channel (or all of them) at once, whatever the view or the search shows; the inbox
has no input field of its own). The badge
and the open window follow the `inbox_changed` and `rooms_changed` signals, never a timer.
Strings live in the top-level `inbox` block and `nav.inbox`; design and rules in
[INBOX.md](../integrations/INBOX.md).

### 3. Status Indicators

- **Connection Status**: Visual indicator (green/red) in header
- **Local Model Idle**: Shows `Idle` when the local model is unloaded and waiting for a prompt
- **Loading States**: Animated dots during agent processing. A message that waits in line for the agent (other people's turns are being answered first) shows its place and the expected wait under the dots, "In line for the agent: place 2, about 40 s" (minutes from 90 s on, no time until three turns ran; from place 21 on "at least 20 ahead", without a time), from `chat_wait` and, after a reload or a chat switch, from `history_update.chatWait`. It appears only after the message waited half a second, so a turn taken at once shows nothing, and it is a polite live region (`role="status"`). When a waiting message is taken out of the line before it runs (`turn_left_queue` with `dropped`: a Stop from any tab or client, or an app device that was removed), every tab showing the chat says so in a quiet line above the message box (`main.droppedMessages`), with no sound, no bubble and no unread mark. The place goes, and the dots and the stop button go too unless another turn of the chat still runs or waits. The server stores a message only with its answer, so a dropped one is in no transcript: its bubble is gone after a reload. The tab that sent it therefore puts the text back into the message box when the box is empty (`main.droppedTextRestored`, else `main.droppedSendAgain`; several in the order they were sent, a blank line between them) and never touches something the person is writing. Images that went with the message are not put back, and the line says so (`main.droppedImagesLost`). It stays eight seconds when the text is back and nothing was lost, else twelve. A dictation behind a text that came back joins it in the box and is not sent on its own. A message the server refuses or cannot take in is given back the same way (`main.messageRefused`), and the dots and the stop button go. With a room open over the chat both wait until the chat is back on screen. A reply that VAF corrects by calling a tool ends a second time without text: that second end makes no completion sound, no reaction and no unread mark (`repeatsTurnEnd` in `components/chat/liveView.ts`). The texts are `main.chatWaiting`, `main.chatWaitingMinutes`, `main.chatWaitingNoEta` and `main.chatWaitingMany`.
- **Workflow Steps**: Real-time display of Router, Workflow, System, and Info events. The **Router** step shows which tools were selected for the turn (e.g. `Router: LLM-based: list_calendar_events`, or `Router: Script-based (router call failed): web_search` when the router gave no answer and the keyword matches stood in), so you can see when and which tools the agent is using.
- **Inline Tool Status**: Visual cards for running/completed tools directly in the chat stream. Tool events (`tool_update`) are emitted for every agent except a scheduled automation's (its agent carries `_background_run` and has no web session to address, see [WEBUI_WEBSOCKET_FLOW.md](WEBUI_WEBSOCKET_FLOW.md)) - they are not gated by `_emit_to_web_ui()`, which is `False` in a thinking run too, whose tool cards go to its own chat. After page reload, tool cards show the correct status (`completed`/`error`) from the `toolStatus` field in `history_update` messages. A tool that returns **without running** - e.g. a state-changing tool gated by the plan requirement (`[PLAN REQUIRED] …`) - is shown as a **non-success** (red), not a green check, so a gated call is never mistaken for a completed one (the agent did **not**, for example, actually save a memory).

### 4. Sub-Agent Panel & Tool Cards

- **Docked Panel**: Sub-agent output renders in a right-side panel that slides in/out.
- **Auto-Open**: The panel opens when a sub-agent starts (via tool events/logs).
- **Tool Card Toggle**: Clicking a sub-agent tool card expands details and opens the panel; collapsing the card closes the panel.
- **Auto-Close Guard**: The panel does not auto-close while any sub-agent step is still running.
- **Artifact editor word**: the header of the artifact editor says, in the interface language, *Editing* while you type, *Saving…* while a sent save waits for the server, *Saved* when the server echoes it or a load sends the stored artifact, *Synced* when the agent changed it, and *Not saved* when the save could not leave (no open connection, no chat, or the connection dropped during its half-second wait) or the server refused or failed it (an `error` frame naming `artifact_edit` and the chat, so a failure of a chat you left marks that chat, not the one open). A save sent for a chat you left says *Saving…* there when you come back, until the load says *Saved*. The page keeps the state as a token (`ArtifactSaveState` in `web/components/chat/liveView.ts`) and hands `SubAgentWindow` the catalogue word. After a reconnect the editor shows the server's code again: an edit that was not saved is not kept.
- **Hotbar**: the specialists a person keeps within reach, sitting in the chat header's rail between the globe and the plus. The plus opens a palette of the available specialists (the browser is deliberately absent: the globe already is its permanent seat) and a pick is stored PER USER in `user_identity.json` under `hotbar_agents`, not in the browser, so it follows the account to another machine. What is shown is the picks minus anything that account may no longer run, filtered against the tools list the server already scopes per user, so a revoked specialist disappears from the rail without its pick being lost. Clicking one opens THAT specialist's window whether or not it is running, clicking it again closes it, and the open one is the rail's bright mark. Which window is open travels with the next message, so "sort this" means the folder on screen. The palette explains itself with a small drawing (the pointer picking a specialist and the pick taking its seat in the rail) on a card floating over the tiles: it appears by itself the first time the palette is opened, counts ten seconds down on a hairline under the text and leaves, and the info button in the palette header brings it back at any time. Dismissing the card, or letting it run out, marks it seen in the browser (`localStorage` key `vaf_hotbar_help_seen`); closing the palette before that does not, so a card nobody had the time to read shows again. On small screens the drawing has no room and the sentence stays inline above the search field, as before. The tiles themselves have one fixed width and wrap: a wider window shows more of them per row, never wider ones.
- **Browser button**: A globe at the left of the chat header's rail opens and closes the
  browser window directly, and carries the open state as its own mark (one step brighter
  and larger, the same language its hover uses). It sits in the chat column's own header
  rather than in the window, so it travels inward with the column when the dock opens,
  and that header IS the `h-16` band that puts it on the sidebar logo's optical line. Opening
  also asks the server for the INTERACTIVE stream (`browser_interactive_start`): with no
  agent run holding the browser, the window shows the sandbox Chromium fullscreen through
  a KasmVNC stream and the person drives it by hand - Chromium's own tabs and omnibox,
  native mouse/keyboard. Always the persistent mode: logins survive without a switch of
  our own (the browser itself asks about remembering them). When the agent's own
  `browser_agent` run holds the browser, the window keeps today's agent view instead; the
  agent always wins the browser it is given and evicts an interactive session at run
  start - the person's OWN session, because each user scope browses in its own instance
  while the per-user pool serves it (`browser_pool_max`, default `"auto"`: sized by free
  memory, 2 whenever free memory is above the floor, at most 16; Settings > Advanced > Browser pool has the "Size
  automatically by free memory" switch, and a fixed number when it is off).
  Details and the lease/ticket model:
  [BROWSER_AGENT.md](../agents/BROWSER_AGENT.md#interactive-browser-driving-the-sandbox-by-hand).
  The mark means open, not on top - the dock's single slot gives every viewer priority
  over the sub-agent window, and the button deliberately does not close them to take the
  slot, since closing the document panel detaches the chat's documents. While another
  sub-agent is actually running, the button stands down and says so. Hidden below `md`:
  the small layout has its own top bar and the message column runs edge to edge there.
- **Browser context chip**: While the interactive browser is active, a small "Browser"
  chip appears next to the workspace chip above the composer. It announces that the next
  message carries browser context: current page URL and selected text (injected per turn,
  the code-viewer lifecycle) plus a screenshot through the attached-images lane. The
  capture happens server-side at send time and only for the chat session holding the
  browser lease.
- **Resizable dock**: The border between the chat column and the dock panel carries a
  drag handle (desktop only). Dragging reassigns width between the panel and the chat
  column, clamped to a 560px panel minimum and a 480px chat minimum; the chosen width is
  kept in `localStorage` (`vaf_dock_width`) and survives reloads. Double-click resets to
  the automatic widths. The width is applied through a CSS variable consumed only by an
  `lg:`-scoped class, deliberately not an inline style: the mobile full-screen sheet
  overrides width with `max-lg:` classes, and an inline style would silently beat them.
- **Per-chat isolation**: The window's state is snapshotted and swapped per session on a
  chat switch, exactly like the message list - chat A's running coder view (and the stop
  button its "running" state arms) never shows over chat B. A snapshot is restored with
  its presence demoted to idle, because the worker's terminal event may have been
  addressed to a chat nobody had open; a worker that truly still runs re-arms the window
  with its next heartbeat within seconds. A window whose feed goes silent for 30 seconds
  while claiming running work settles itself (open steps to `timeout`, presence down),
  so a lost terminal event can never pin the stop button forever.

### 4a. The Confirmation Dialog

A tool whose contract is `dangerous` (`host_bash`, `python_exec`, ...) stops at a dialog
before it runs (`gate_required` over the WebSocket; `web/app/page.tsx`). It names the tool,
shows the arguments as they will execute - hidden characters made visible, secrets hidden,
a cut marked, with a note saying which of these happened - the command's classifier
categories, the reason, and the folder that "Always allow" would trust (the event's `cwd`, only
where that answer is offered and trusts a folder; a long path loses its middle, the whole one
is the tooltip). The dialog is never taller than the screen: the part between the title and the
answers scrolls. Four answers, sent back as `gate_response`:

- **Only this time** (`allow_once`): this call runs, nothing is remembered; the next call asks again.
- **For this chat** (`allow_chat`): the tool keeps running without asking for this person in
  this chat until VAF restarts. Other chats, and other accounts, are still asked. A coding
  agent started from this chat inherits it (it matters there for `python_exec`, which checks
  it itself; the coder runs `host_bash` without asking anyway).
- **Always allow** (`allow_always`): stored for this person - the tool everywhere, plus trust
  for every gated tool in the folder the turn works in: the one a message was typed in, for a
  terminal attached to the service, else the folder VAF runs in. The button's tooltip says so.
  For a tool whose effect is not in a folder (`BaseTool.trusted_dir_grants = False`, the event's
  `always_trusts_folder: false`) it stores the tool only, and the tooltip says that instead
  (`gateAllowAlwaysToolHint`).
- **Cancel**.

A question that must be asked even under a standing answer (the tool's own `ask_reason`, e.g.
the first connection to a server, or an embedder's `ask()`) arrives with
`offer_standing: false`: the dialog then shows only **Only this time** and **Cancel**, and the
gate counts any other answer as `allow_once`, because a standing answer would outlive the
question it was given to.

The server accepts exactly the answers the trust module defines (`vaf.core.trust.Decision`).
All strings come from `main.gate*` in `web/messages/*.json`.

Each dialog answers ONE question: its buttons send the question's `gate_id` and chat
(`answerGate` in `page.tsx`), and the server ignores an answer whose question is no longer
open - a second tab's old dialog cannot approve a later command. When one tab answers, every
other tab of the chat closes the same dialog (`gate_decision`), a stale click closes its own
(`gate_expired`), Stop answers an open dialog "cancel", and a tab that opens the chat while a
question waits shows it. The dialog reaches only the tabs of the chat whose turn asks. A run
nobody can answer (an automation, background thinking, another agent's request) shows no
dialog anywhere, and its gated call is refused at once.

A tool call that was stopped or ran out of time is not shown as finished: its bubble says
**Outcome unknown** in amber instead of a green check, live and after a reload - a send may have
left, a write may be half done.

### 5. Message Features

**Thinking Details**:
- Extracted from `<think>...</think>` tags
- Collapsible accordion UI; a subtle shimmer + animated dots while the model is still thinking, collapsing to a compact header with a measured **duration pill** (in English `Thinking Process · 2.4s`, in German `Denkprozess · 2,4 s`; every locale shows its own words and decimal separator) once done. The duration is measured live and cached per message (keyed by timestamp) so it survives the inline→timeline remount.
- Monospace font for technical content

**Actions Timeline** (`web/components/TurnActionsTimeline.tsx`):
- A turn's thinking blocks, tool calls, and any conversational lines the model emits **between** tool calls (a `'say'` step - common with reasoning models like DeepSeek, e.g. "let me look closer") are grouped into **one** collapsible timeline anchored on the turn's first assistant message (stable while streaming, so cards never remount). The final answer renders below it.
- A left **rail** with one dot per action - solid black = thinking, **hollow black ring = an intermediate spoken line (`'say'`)**, hollow gray ring = a running/failed tool, solid gray = a completed tool - grows down as steps arrive. The living **white-dot avatar** walks down to the active (running) step and returns to the top when the group collapses; a `'say'` step is always "done" so it never steals the avatar. The timeline's avatar renders with `noScene`: the wide tool/away scenes (magnifier, globe, ...) are for the free-standing loading bubble and would be clipped under the cards to the rail's right (their lean also detaches the dot from its rail); a running tool shows as in-place motion on the walking dot instead.
- While the turn runs the timeline stays **expanded** until generation **ends** (so an intermediate line mid-turn no longer folds the rail while the agent is still working), then it **collapses** to a borderless circle-row (in English "N actions", from the `main.turnActions` plural in every locale) that re-expands on click. Past turns (and reloads) render collapsed by default.
- **Each generation round of a turn is its own entry, in the order it ran.** A turn is a loop of generations (the model answers, calls a tool, answers again; a guard can send a reply back for another try, such as the model-health re-run or a result-grounding correction). Each round streams into its own assistant bubble (`agent_message_update.round`, see [WEBUI_WEBSOCKET_FLOW.md](WEBUI_WEBSOCKET_FLOW.md)), so in the rail every round has its own `'think'` step and its own `'say'` step, between the tool cards of the rounds that called them: text written before a tool call stands above that call, and a re-run's reasoning is a thinking block of its own instead of growing the first one. A reloaded chat shows the same order (the stored answer carries the rounds). **The answer below the rail is the turn's validated answers**: the last round's text, and in front of it the text of every earlier round that passed the final-answer path (`roundAnswer`), so a deliverable followed by a pending-task auto-continue stays readable below the rail instead of folding into it. A reply a guard sent back and an announcement before a tool call stand as `'say'` steps. Nothing that streamed is removed (`bodyAndSay` in `web/components/chat/turnRounds.ts`). The answer flag is known when the turn ends, so such a deliverable stands as a `'say'` step while the turn runs and moves into the answer at its end. A chat stored before rounds existed shows as it did.
- Grouping is additive with safe fallbacks: only turns with ≥1 tool group. Intermediate answer text used to abandon grouping (per-row fallback); it is now rendered as a `'say'` rail step instead, so the grouping holds. Tool rows come from the server: a finished turn's from the stored transcript, a running turn's from the live replay after a reload or a chat switch (see Coming back to a busy chat above), never from a copy the browser kept.
- **Working screenshots.** A picture a tool took to check its own work (`render_check`, `sandbox_preview`; `file_created` with `purpose: "check"`) is part of its step, not an attachment of the answer. While the timeline is expanded it sits under the card of the step that took it (matched by `toolId`, see [WEBUI_WEBSOCKET_FLOW.md](WEBUI_WEBSOCKET_FLOW.md)); a picture whose step is not on screen (no `toolId`, or a tool-call id the turn does not show) goes to one strip under the timeline. While the timeline is collapsed (every finished turn) ALL of the turn's check pictures form ONE strip between the actions row and the answer, captioned "Screenshots taken while checking (N)"; a turn without a timeline shows the strip in the same place. The pictures in steps are rendered only when the timeline is expanded, so the folded rail holds no images and no focusable buttons. The rule is the SOURCE, never a count: five charts the person asked for stay chips, and a single check picture is still drawn as a check picture (`web/components/chat/workingShots.ts`, `splitTurnFiles`). The strip (`web/components/chat/ShotStrip.tsx`) scrolls sideways: small thumbnails from `/api/file` with `loading="lazy"`, a soft edge drawn as a gradient MASK only on the side where more pictures hide (no blur filter, nothing animates; the only motion is `scrollBy`, instant under reduced motion), arrow buttons on that side on a desktop, one tab stop per strip with the arrow keys, Home and End moving between pictures, and Enter, Space or a click opening the picture in the image viewer through the same call the image chip uses. The vertical wheel stays with the chat; shift+wheel and trackpads scroll the row. The row does not snap, and its scroll padding keeps a picture the keys move to clear of the faded edge and the arrow button. Named boundary: a thumbnail whose file is gone (deleted from the workspace, or a path the account may not read) shows an empty tile, exactly as the old image chip led to an empty viewer; a missing-file state belongs to the image chip and the strip together, not to the strip alone. The terminal UI needs none of this: it has no `file_created` consumer and shows the screenshot as the `Screenshot: <path>` line of the `render_check` result, which is already that step's own output.
- **What a turn is, and what is not part of one.** A turn is the span between two USER messages, and its LAST assistant message supplies the visible answer. A **proactive** message (one carrying a `kind`, see below) belongs to no turn: it has no user message in front of it, so it would fall into the preceding turn, become its last assistant, and take over the answer bubble - the reply the user had already read would be folded away as a `'say'` step in the collapsed rail. The grouping therefore skips `kind`-tagged messages in all three of its passes (counting the turn's assistants and tools, building the rail steps, marking rows as consumed), so such a message renders as its own row with its own timestamp and avatar. This is the transcript half of the `agent_message_append` contract in [WEBUI_WEBSOCKET_FLOW.md](WEBUI_WEBSOCKET_FLOW.md); both halves are pinned by `tests/test_proactive_bubbles_stand_alone.py`.

**Long reply collapse**:
- A bot answer longer than ~800 chars collapses to a ~300-char preview with a "Show full response" toggle, but **only once a newer user message exists** (i.e. it is a *past* answer). The current/streaming answer and short replies are never collapsed.
- Collapse is computed at **render time** from the message's position + length; only the user's manual *expand* choices are stored, keyed by the stable message **timestamp**. It is deliberately **not** a set of array indices: those shifted whenever a message was removed (`clear_last_assistant`, dedup) and collapsed the wrong bubble (tiny replies collapsed, long ones stayed open, the streaming reply collapsed mid-stream).

**System Steps**:
- Timeline-style visualization
- Icons for different step types (Router, Workflow, Safety). Router steps show the selected tool name(s) (LLM-based or script-based selection; see [TOOL_ROUTER_ARCHITECTURE.md](../agents/TOOL_ROUTER_ARCHITECTURE.md)).
- Automatic filtering of redundant messages

**Wake / system-activity messages (`kind`)** - *extension point*:
A proactive backend message can carry a `kind` tag: `emit_agent_message_append(content, session_id, role, kind="…")` (`web_interface.py`). The Web UI then renders that message as its own **agent-style row** (avatar + speech bubble) with a kind-specific look, instead of a plain user/assistant bubble. This is how a fired **timer** appears, and it is the hook for other proactive/background activity. In use today: `timer` (headless runner), `thinking` and `nudge` (thinking mode), `automation` (automation results).

**The tag has a second job**, and it is why an untagged proactive message is a defect rather than a missing decoration: `kind` is what keeps the message OUT of the preceding turn's actions timeline (see **Actions Timeline** above). So every proactive lane passes one **and persists it on the stored message** (`Session.add_message(..., kind=…)`) - after a reload the transcript has nothing else to tell such a message from the tail of the turn before it. The only lane that legitimately passes no assistant `kind` is the timer trigger, which is emitted as `role="user"` and is therefore already a turn boundary.

- **Frontend:** `Message.kind` carries the tag; the `agent_message_append` handler stores it; the message render loop has an `_isWake` branch (matched by `msg.kind`, or, for a message with no kind (a wake reloaded from history), by the lane's content prefix; a message that carries another kind, such as a request of the Veyllo App's agent (`app_agent`), is never drawn as a wake whatever its text says: `⏰ Timer fired`, `⚙ Background command finished`, `✉ Draft sent:`, `✔ Confirmed in the app:`) that draws the wake row **before** the normal role branches. The trigger is sent as `role="user"` so it still creates a bubble boundary (the agent's reply lands in its own bubble), but `kind` overrides how it is drawn. The row mirrors the agent layout (`justify-center` → `max-w-[85%]` avatar + bubble) so the avatar aligns with the agent's, shows only the user's note (the internal "Act on it…" framing is stripped), and carries the same timestamp as the agent messages. See `web/app/page.tsx` (`_isWake`).
- **Timer - two states (`_wakeDone`):** while the agent is still handling the fired timer it shows an **active** look (the real agent avatar + an amber clock **badge** in the corner + an amber bubble - "look here"); once the agent has replied (a completed assistant message follows and generation has stopped, or a newer user turn exists) it **settles** to a quiet look (neutral dim avatar, no badge, neutral bubble, amber only in the small "TIMER" label). On reload a past timer is already in the settled state.
- **Sent draft (`kind="draft"`):** a draft the person sent from its card wakes the chat whose turn stopped at it (`vaf/core/outbound_hold.py`). Same row, a send icon, the label "Draft sent" (`main.wakeDraft`) and only the addressee from the wake text's first line (`✉ Draft sent: Anna Berg`); the rest of the text is for the agent.
- **Confirmed in the app (`kind="confirm"`):** the user confirmed in the Veyllo App what a request of the Veyllo App's agent had parked (`vaf/core/app_link/confirmations.py`); the call ran once, and the turn answers that request. Same row, a shield icon, the label "Confirmed in the app" (`main.wakeConfirm`) and only the card's headline from the first line (`✔ Confirmed in the app: Create an automation`); the rest is VAF's report for the agent.
- **Background command (`kind="process"`):** a finished `host_bash(background=true)` command wakes the chat with the same row, a terminal icon instead of the clock, the label "Background command" (`main.wakeProcess`), and only the one-line outcome (command, id, exit code, duration) instead of the whole wake text. All four labels are translated (`main.wakeTimer`, `main.wakeProcess`, `main.wakeDraft`, `main.wakeConfirm`).
- **Extending it:** to add a new activity (e.g. `kind="thinking"` or `kind="background"`), emit it from the backend with that `kind` and add a branch in the `_isWake` render. For kind-specific avatars, `AgentAvatar` takes an optional `tint={{ body, dot }}` (added for this) - e.g. the intended **purple agent-avatar** for `thinking`. See [AgentAvatar.md](AgentAvatar.md).

### 6. Settings

**Admin-only tabs:** The following Settings tabs are visible only to admin users: **General**, **AI & Model**, **Advanced**, and **Local Network**. Non-admin users are automatically redirected to the first allowed tab if they land on an admin-only tab. Both the sidebar filter (`adminOnly` flag in the CATEGORIES array) and content rendering guards (`currentUser?.role === 'admin'`) enforce this. The admin role is determined from the stored JWT role on the WebSocket connection.

**Settings opens on the stored configuration.** A save sends the whole configuration the page
holds, so the page asks for it (`get_config`) each time Settings opens: a provider changed in a
terminal or another window since the page loaded is shown, and the next save keeps it. An answer
that brings nothing new leaves the open page alone; one that differs replaces the page's values,
and with them what was typed before it arrived.

Under **Settings → Interface** you can set:

- **Language** - UI language (German, English, Turkish, Simplified Chinese, Japanese, Korean, Thai), chosen in a searchable centered popup (`web/components/settings/LanguagePicker.tsx` over the shared `web/components/ui/PickerDialog.tsx`): each row shows the flag, the language's own name and its English name, with a check mark on the active one; the search field filters as you type and works in both themes. Stored in the browser only (`localStorage`). See [I18N.md](../platform/I18N.md) for how translations and new languages are managed.
- **Appearance → Dark mode** - a neutral `#181818` dark theme (default off/light). Stored in the browser only (`localStorage.vaf_theme`). For the exact colors of every surface, control and the agent avatar in each theme, see [LIGHTMODE.md](LIGHTMODE.md) and [DARKMODE.md](DARKMODE.md) (design tokens in [DESIGN.md](DESIGN.md)).
- **Custom cursor** - VAF's custom dot cursor vs. the system pointer.
- **Date & Time** - Timezone, date format, and time format (24h/12h). The timezone opens in the same searchable centered popup as the language (`PickerSelect` in `web/components/ui/PickerDialog.tsx`); date and time format stay native dropdowns because their lists are short and closed. Stored in your user identity and used in the system prompt and when the agent shows dates and times.
- **Automation** (admins only, because each switch holds for every account) - Auto-open links, with **Maximum tabs per search** while it is on (`ux_auto_open_max_tabs`, 1 to 20, default 8), Auto-open outputs, and separate terminals for sub-agents.

**Persona** and **Voice** follow the same rule: an ordinary account is offered only what is its own. The numbers under Long-term memory and the voice output settings are the administrator's; reading replies aloud (`tts_auto_speak`) is each person's own switch. While voice output is off, the card says so and who can turn it on.

**Tabs switch without animation, and a section that loads its own data stands behind its real title with the shared placeholder** until the data is there (see Loading states under Best Practices): Persona's identity and soul, the date and time fields, the usage figures, the installation profile and Who does what, the credentials, SSH, FTP and sandbox lists, remote access, the certificate, the LAN address, the user table, the backups, the signed-in devices, tokens and standing grants, and the archive window.

**Settings → AI & Model** opens with **Who does what**, which provider and model handles each job, grouped by area: answers and work (chat, sub-agents, the browser agent, the Thinker), images and documents (reading images, text recognition), speech (the voice call, speech input and output) and failover. One sentence on top names the primary provider. Each job is one row: the job, then the provider in semibold with the model in mono, then a short muted note where the row has one ("Primary provider" on the chat row, "via reading images" for text recognition that goes through the vision model, the next links of a failover chain). A job that follows the primary provider shows the provider's name muted, a job that is off says "off", and an engine on this machine is "Local" with the engine's name (Tesseract, Whisper, Piper; never the config value `docker`). A job that needs attention (not available, no API key, a stored choice that is not switched on, no local models, a browser agent no model can read images for, an ignored Thinker model) says why in place of the provider, as a whole sentence, with its job name, both in amber, the only colour on the card (DeepSeek with its pro model as primary provider: "DeepSeek cannot read images. Choose a provider for them here."); the remaining reason, a model whose screenshots the vision model describes, is in the row's hover title and screen-reader text. There are no icons, chips or coloured dots. A row is a button that opens in place (`aria-expanded`, `aria-controls`; one row at a time; a second click or Escape closes it, Escape without closing the settings window, and focus returns to the row). The open row shows the choice the row is about, the provider and, where the job has one, the model, as the very elements the section below renders: SettingsModal builds each control once (`chatProviderSelect`, `visionModelField`, `failoverLevelPicker`, ...) and both the section and the overview's `renderChoice` render it, so the two always show the same value from the same draft and the normal Save stores it. A job whose provider follows the main one shows its model field disabled with "Same as primary provider". Under the fields: "Takes effect with “Save changes”." and **All options**, the jump to the section with all of that job's settings. A speech job that is off has no choice in the row (it is switched on in its section, next to the device and engine settings), so its click jumps there directly. The opening moves like a settling spring: the panel's height grows by `grid-template-rows` 0fr to 1fr while it fades in and its content slides 3 px, the caret turns, and the row's tint fades in; 320 ms to open and 220 ms to close on `cubic-bezier(0.32, 0.72, 0, 1)`, only rows, opacity and transform move and only during the toggle (the rows stay mounted and a closed panel is `inert`). With reduced motion nothing travels or turns; the panel only fades. On a phone each row stacks, the job above its value and the note under that, with the caret on the right, and the open row's fields stack too; every row stays visible. The failover level picker (the same element in the open row and under Advanced) keeps its four steps on one track on a phone too, with the step names wrapping instead of breaking into two rows of two. The shared controls carry no built-in English: the main provider's model field is "<provider> model" (`providerModel`), a provider's default model is marked with the catalogue's "Provider default", a stored value that is not in the list shows as "<value> (current)" (`common.currentOption`), and every select names its chosen option in full in its hover title, since a half-width field can cut it. The rows come from `POST /api/config/model-roles`, the backend resolver every lane asks (`vaf/core/model_roles.py`, also `vaf providers`), so the overview cannot disagree with what runs; the component (`web/components/settings/ModelRolesOverview.tsx`) renders the rows it is given and holds no provider or capability logic, only the table of which job belongs to which area (a job the resolver adds and no area names joins the last one). It previews the unsaved draft (a failed request hides the rows it can no longer vouch for, and the vision hint with them, until a retry answers): the settings changed but not yet saved, cut down to the keys the answer names (`keys`), are sent along 300 ms after the last change, so a choice made in an open row updates the overview before Save, which still decides. **All options** (and a row without a choice) switches to the tab that holds the setting, scrolls it into view and lights it up for 1.6 s (a ring of which only the opacity moves; with reduced motion it stands still and then goes). A bare control without a section title of its own (the speech and voice-call selects, the sub-agent provider) lands with 1.5rem of room above it, and on a phone the tab strip scrolls the tab the jump switched to into view. The target is the `data-setting-role` attribute of that setting (`Section`'s `anchor`), which is the same in every language; the settings search uses the same jump (`jumpToSetting`). The overview is admin-only like the tab and the route; a non-admin has no AI & Model tab, so nothing changes for them. Below it: the main provider and model, **DeepSeek thinking effort** (a select with Standard, Low, High and Max for `deepseek_reasoning_effort`; shown while a DeepSeek key is stored or typed, or any job names DeepSeek as its provider, because the backend sends the effort on every DeepSeek call and not only the main chat's: `web/lib/deepseekEffort.ts`, guarded against the backend's role list; the tab loads the stored-key state itself, as General does, so a stored key counts when the AI & Model tab is opened directly; a stored value that is not one of the levels, from a hand edit, shows as "<value> (current)" with an amber note that it is ignored, and choosing a level replaces it), **Context effort**, the optional Vision model, and - grouped with them as model/provider settings - **Sub-Agents** (run in separate terminals, provider, the **Tool / Workflow model**, timeout) and **Thinker (background)**. For both you can pick a separate provider; the model is a dropdown of that provider's models that defaults to "same as main chat" (for the Thinker the model picker shows only when a non-inherit provider is selected). A stored Tool / Workflow model that is not one of the shown provider's models (one left over after the main provider was switched) is listed as `<model> (ignored)` with an amber hint that tool and workflow steps run as if "same as main chat" were selected; the answer comes from `GET /api/config/model-fit?provider=&model=` (the backend's `model_fits_provider`, so the hint and the runtime cannot disagree). Choosing a Sub-Agent provider takes effect: the select shows what sub-agents run on (the stored name only while its gate, `subagent_use_separate_provider`, is on) and writes the name and the gate together, and both save paths (the WebSocket `save_config` and `PATCH /api/config`) pair them against the stored values (`config.pair_subagent_provider`; before, the name alone was stored inert and sub-agents kept the main provider). The Tool / Workflow model list follows the same gate-aware provider. A name an older version stored without its gate stays inert, so an unrelated save never switches it on; the select shows it as "Same as main model", so picking that provider there switches it on (`vaf settings` writes both keys too). The overview and `vaf providers` name such a stored choice (`choice_inactive`). The Vision model's empty option reads "Same as primary provider (when it can read images)", which is what it does: the hint under it comes from the overview's vision row (the backend's `model_supports_vision`, which checks the model as well as the provider), green when the primary provider reads the images itself and amber when it cannot (the gray description, which says the same, steps aside then). Changing the Sub-Agent provider resets the Tool / Workflow model to "same as main chat", changing the Thinker provider resets the Thinker model to that provider's model, and changing the failover backup provider resets the backup model to the provider default, as the vision, browser and voice pickers already did. A reset and "same as main chat" write an empty value, not a missing one: a save merges into the stored config, so a key left out of it keeps its old value. The model-fit check is admin-only, like the settings it serves. See [Thinking-Mode.md](../agents/Thinking-Mode.md).

**The local engine** (`web/components/settings/LocalEngineSection.tsx`, [VLLM_ENGINE.md](../llm/VLLM_ENGINE.md)). The provider option for the local model reads "Local (this machine)" (never "Llama": Llama is a model family, the engine is llama.cpp). With it chosen, the **Local model** section starts with **Engine**, a choice of two cards (`EngineChoice.tsx`, a radiogroup with arrow keys; two columns on a desktop, stacked on a phone): both built the same way, whom the engine is for (a small line of its own above the description), what it runs on, how it takes memory and how long it starts, and a note about this machine: llama.cpp, "For everyday tasks on personal PCs, laptops and edge devices" and "Runs GGUF models on almost any GPU or on the CPU alone, takes only the memory it needs and starts in seconds", with the note "llama.cpp runs on this machine.", and vLLM, "For servers and high-end PCs that answer many requests at once" and "Runs Hugging Face models on a supported NVIDIA or AMD GPU, reserves its share of GPU memory up front and starts in one to two minutes", with this machine's verdict as its note ("vLLM runs on this machine (GeForce RTX 3080, 10 GB)."). A verdict other than supported disables the vLLM card and keeps its reason readable in amber, with "Not yet" or "Not available" before it. The line under the cards says "Applies right away, not with Save changes.": the engine changes through `POST /api/system/local-engine` (a job, followed like the profile switch), and both save lanes drop `local_engine` and the `vllm_` keys, so a page opened before a switch cannot write the old engine back. Below the choice is the model picker of the engine: under llama.cpp the GGUF picker and the **Download model from Hugging Face** box, under vLLM the vLLM model picker ("Automatic: Qwen3-4B-AWQ", short enough for a phone's select, the two curated repos with their weights, a stored repo, "Other Hugging Face model..." with an `owner/name` field and the hint that only safetensors repos work), with the parser line of the chosen repo or the refusal of an unknown family before anything installs. Under the vLLM model picker sits **GPU memory for vLLM** (`GpuShareSlider.tsx`, vLLM only: llama.cpp reserves no share, it takes the memory its model and context need), hidden while a switch runs. Its **Automatic** toggle (a button with `aria-pressed`, the temperature toggle's look) is on by default: one line with the automatic share now ("Automatic: 67 % (6.7 of 10 GB), measured again at every start", or "measured at the next start" while a local server holds its memory) and the reserve line ("The automatic share keeps 3.3 GB of the card outside vLLM, for the screen, because this GPU drives a display.": room on the card, not memory that stays free whatever else runs; the same with "VAF cannot tell whether" when the display state cannot be read, or "No display on this GPU, so no memory is kept for a screen."). Off, a slider from 30 to 95 percent in steps of 1 (the failover slider's look; not up to 100, because above 95 nothing is left for any other GPU context, which a muted line under the slider says: "At most 95 %: the rest of the card stays for its driver and other programs.") with the value in percent and its size in GB next to it (wrapping under the slider on a phone), and below it a live line for that value, read from the server's table (`local_engine.state()["vllm"]["memory"]`, built by `vllm_server.share_table`; no fit formula in the browser): the model fits with its context and size, too little for the model (with the smallest share that fits, or "does not fit even at 95 %"), more than is free right now, and how much it leaves for the screen and other programs, amber below the reserve on a GPU with a display ("below 3.3 GB the screen can freeze"); before the model is downloaded, "checked after the download". A stored value outside 30 to 95 shows clamped with an amber note. The share reaches the server only through the switch (`gpu_share` in `POST /api/system/local-engine`, sent only when it differs from the stored value): from llama.cpp it "applies with the switch"; under vLLM "vLLM cannot change its memory while it runs: applying stops it, checks the fit and starts it once (one to two minutes)" and **Apply GPU memory**, shown when the share changed and the model did not (**Use this model** sends both). A model that fits only without the reserve is refused with the share that would fit ("Set the GPU memory by hand to at least 84 %"). The first-run wizard has no slider: it starts on the automatic share. Clicking vLLM under llama.cpp opens the switch: the size line when vLLM is not installed ("Installs vLLM 0.32.0: at least 2.8 GB to download, more on disk, plus the model (2.67 GB)."), that the fit is checked after the download, that the local model restarts, and **Install vLLM and switch** (through a confirmation that names the size) or **Switch to vLLM**. While it runs the section shows the phase, a step bar ("Step 2 of 7"; the last step, "Starting vLLM once to check that it runs", takes one to two minutes) and during the model download its bytes; the result shows the fit line, or the failure in the reader's language (an install failure, a probe that sees no GPU and vLLM libraries that do not load add "Log: logs/vllm_install.log"; a model that does not fit names the free memory and what other programs hold, adds "A smaller model needs less memory." only for a model larger than the smallest default, and that the llama.cpp server was stopped for the measurement; a first start that failed adds its cause and "Log: logs/vllm_server.log"). Under vLLM: the server's state, or, when its start failed and is not run again until a switch, "vLLM 0.32.0, could not start" with the cause, the server log and **Try vLLM again** (only for an environment that can start; one an earlier VAF set up shows the amber note that it cannot start and **Install vLLM and switch**, whose size line and confirmation first say that the old environment is replaced), **Use this model** when the picker changed, **Switch to llama.cpp**; under llama.cpp with vLLM installed, **Remove vLLM** (a confirmation; the answer names the model that stays in the Hugging Face cache and its size). Under the Lean profile both cards are disabled with the profile's sentence and no picker shows. Under vLLM the other local pickers (the Thinker's model, the sub-agents' Tool / Workflow model, the voice call's local model, the failover's local link and the overview's chat row) show the read-only line "Runs on the vLLM model (...)" instead of a GGUF list, the voice one with the amber note that a local voice call under vLLM needs the local model as the primary provider; GPU layers and the prompt cache, llama.cpp's settings, are hidden. The form fields of these sections are the Settings window's own (`web/components/settings/SettingsFields.tsx`, `Select` and `Input`, shared with SettingsModal).

At the top of the tab sits the **installation profile** (`web/components/settings/InferenceProfileSection.tsx`, `GET`/`POST /api/system/inference-profile`): Full (local) or Lean (API), the services the lean profile leaves out, and every setting that still points at a local model. The switch asks once on its own button and runs the same implementation as `vaf profile` (`inference_profile.apply`) as a job, like the repair: the POST returns at once and the section follows the `switch` state on GET until the containers are stopped or started, and neither a second switch nor a repair starts meanwhile. The section reads the profile again whenever the window comes back into view, so a switch made in another tab or in the terminal shows up. Switching to Lean can also remove the speech images and volumes. Unsaved edits on the page survive it: with unsaved changes only the profile key is taken over, otherwise the configuration is reloaded. Under Lean the local entries stay listed but cannot be picked: the local model in the provider list (with a note while it is still the chat provider) and in the vision, sub-agent, thinker and voice-call selectors; the local model settings and the Hugging Face download are gone; **Voice & Speech** greys out the local text-to-speech and speech-to-text engines with a note, and shows no local voice settings until a text-to-speech provider is chosen, and likewise no container URL until a speech-to-text provider is chosen; without the matching provider, the switches for voice output, reading answers aloud and voice input appear there only while they are on (saved or on the page), so they can be turned off, since turning them on would do nothing and switching the profile does not clear them; once a text-to-speech or speech-to-text provider is chosen, its switches show as on the Full profile and can be turned on; and the failover chain under **Advanced** shows no local link, with a note. See [INSTALL_PROFILES.md](../setup/INSTALL_PROFILES.md).

**Context effort** is the stepped slider on that tab, and it is the one setting that decides what a reply costs: an API is sent the whole conversation again on every round-trip and bills every token, so the value is the price of ONE reply, not a capacity. The rungs come from the backend (`GET /api/config/context-effort`, computed by `resolve_context_effort` in `vaf/core/context.py`) and are never rebuilt in the browser: they run from 8,000 tokens up to the configured model's real context window, so a 128k model shows seven rungs and a 32 768-token local model four. The endpoint takes the provider and model as query parameters, so the ladder is already right for a provider the user has picked but not yet saved. For a local model the slider is disabled with a note, because local tokens are free and the agent ignores the budget there. It writes `context_compress_tokens`, which is admin-only - the AI & Model tab is admin-only anyway. Lowering it does not delete anything: older turns are summarized and the full history stays restorable with `/restore`. See [CONTEXT_MANAGEMENT.md](../memory/CONTEXT_MANAGEMENT.md#real-time-api-token-tracking-self-calibration).

**The archive.** The delete dialog offers to keep a copy instead of losing the conversation outright, ticked by default: the common regret is a chat deleted for tidiness that the agent later needed, not an archive that grew. Archiving is a **move of the session file**, not a second export format (`SessionManager.archive`): the file already IS the whole conversation, already encrypted at rest, already carrying its owner - so every existing reader keeps working on it, which is what makes the memory lane able to retrieve from it later, and there is no second format to teach every reader. It lands in `<sessions>/archive/<scope>/`, owner-only. **User isolation does not rest on the directory:** `list_archived` re-reads the `user_scope_id` recorded inside each file and skips anything that does not match, so a stray copy in the wrong folder is ignored rather than listed (a test moves one there to prove it). **Two views** stand at the top of the window (`web/components/settings/DeletedChats.tsx`): the archive, and **Deleted** with the person's own deleted chats, when each was deleted and until when it stays, **Bring back** and **Delete for good** (with a question), and one button for all. A chat that cannot be read says so and can only be deleted; what an action came to stands in one line above the list, which a screen reader announces and which takes the focus when the pressed button is gone; an installation that keeps none says that. How they are kept is in [SESSION_MANAGEMENT.md](../memory/SESSION_MANAGEMENT.md#deleted-chats). The web layer checks ownership before either path, archives first and deletes only if the move failed - a chat the user asked to be gone must never quietly stay. Archived chats are shown as **archive boxes** in a narrow-card grid rather than as list rows, each box above its own centred caption: the panel is a place things were put away, and a row reads like a menu entry. Hovering lifts a box and takes its lid straight up, level, the way one comes off a document box - the affordance says there is something inside without a caption saying it. In the dark theme the hovered box takes a yellow rim, which is the one place that colour is used there and so reads as "this is the one" rather than as decoration. Opening one shows the conversation under a header row that holds a readable way back (the link used to be grey on near-black, a control you had to hunt for) and a **Delete from archive** action beside it. The row sits ABOVE the scrolling message list rather than sticking inside it, and only the list scrolls: both controls are wanted most in a long conversation, which is exactly where they used to scroll off the top. The sticky version could not do it. A sticky box is pinned by its MARGIN box, so the negative top margin that let the bar span the container's padding pushed the pinned row DOWN by those same 24 pixels, and the conversation scrolled visibly through the uncovered strip above it (measured in both Chromium and Firefox). A header row outside the scroller leaves no strip to cover and no offset to keep in sync with the padding. **Bring back** puts the chat into the list again. Deleting from the archive moves the chat to the deleted ones, and its dialog says for how long it can come back and that the agent no longer searches the chat, because the memory lane reads the archive. What the agent memorised earlier stays, and the sentence for a chat that goes for good says so. It uses the same arming delay as the other destructive dialogs - a padlock and a count, opening when it is safe to press. **Escape steps back one level**, never straight to the bottom: a dialog closes to the chat it is about, that chat closes to the box grid, the grid closes to Settings, and Settings closes to the conversation. It joins the modal's existing stacked-escape handler in z-index order rather than adding a second listener. An **Archive** button sits in **Settings → Persona & Memory** beside *User identity* and opens a window with the memory graph's footprint (`max-w-[95vw] h-[90vh]`), split the way the memory tab is: the search and its hits on the LEFT, the archived chats on the RIGHT. Clicking a hit opens that chat scrolled to the message the hit was found in - a search that only names the chat leaves the reader to find the sentence again by hand. Both endpoints (`GET /api/archive/chats`, `GET /api/archive/chats/{id}`) take the scope from the AUTHENTICATED caller and never from a parameter, and reading re-checks that the id is in that caller's own listing before touching a file, answering 404 either way so a guessed id cannot tell absent from somebody-else's. The search runs on the server across every archived chat (`SessionManager.search_archived`) and uses the SAME matcher as Cross Chat Hints - `query_terms` / `_match_text` / `_excerpt` from `vaf/core/cross_chat.py` - so it folds umlauts and reaches into compounds from both sides exactly as the agent does. Two matchers would have meant a phrase the agent can find and the user cannot, in the same archive. What it deliberately does NOT inherit is that lane's SELECTION rules (`cross_chat_hint_min_terms`, `min_score`, the corpus filler filter): those decide which chats are worth prompt space, while a search box has to show what it found, including a single common word. Every hit carries the words it actually matched, AS THEY APPEAR in the text - not the folded query terms - and both the hit list and the opened message highlight those: a reader who typed `Pruefung` matched `Prüfung`, and marking what they typed would have marked nothing, leaving them to guess what the search found. Every occurrence is marked, not only the one the hit pointed at. Opening a hit also outlines the **passage** the agent would be handed for it - the same 300-character window `cross_chat._excerpt` quotes, computed a second time against the RAW message because that excerpt's offsets address a collapsed, folded copy and would land elsewhere. So the block a reader sees marked in the chat is what the model sees, with the matching words picked out inside it. The mark is black on white text in the light theme and yellow with black text in the dark one, so it reads as a mark in both rather than inheriting a body colour.

**Deleting a chat asks first, unless there is nothing to lose - and the SERVER decides which.** An empty chat is still deleted straight away, because asking about it would be friction with no decision behind it and the freshly-created-and-never-used chat is the one people delete most. What changed is who answers "is it empty". The browser cannot: the sidebar row carries a message count that arrives with the session list and is refreshed by nothing a chat turn does, so a conversation that filled up while the list stood still went on reporting zero, and the trash icon skipped its dialog for it (live incident: a full chat deleted on one click, with no dialog and no archive). The attachment half was blind in the same way, since only chats opened in this browser have their document list on the client. So the trash icon now always asks the server, which reads the record and answers `session_delete_result`: gone, or `needsConfirm` and the dialog opens. The one definition it applies is `is_untouched` in `vaf/core/session.py` - no user or assistant message, no stored sidebar document, no file in the chat's workspace - and the terminal lanes ask it too, so a husk sweep started from a second process cannot remove what the server just refused to remove. An assistant message counts on its own, because an automation result or a proactive question is delivered into a chat nobody has answered yet. For anything the record says is not empty, the trash icon in the sidebar opens a dialog rather than deleting on the spot. Its sentence follows the two boxes below it (`web/components/chat/DeleteChatChoice.tsx`, shared with the archive): with *Move it to the archive* the chat goes there, without it it can be brought back for the days the installation keeps deleted chats (the page asks for the setting again when the dialog opens), and with *Delete for good now*, or where none are kept, it and its attached documents are gone. The two boxes exclude each other. A background run is only hidden, and its dialog says that. The confirm button is disarmed for three seconds and counts down, because a destructive button under the cursor gets pressed before the sentence above it is read - the same delay now guards the room dialog, which had no arming period. The dialog names the attached documents when they are known, and its sentence for a chat that goes for good warns about them unconditionally: only chats opened in the current browser session have their document list on the client (`sidebar_documents_restored` arrives on load), so an empty list means "not known", never "none", and the warning must not read as a promise that there are none. That blind spot no longer decides anything - it only decides what the dialog can NAME. Keeping a copy is re-ticked every time the dialog opens, so unticking it once cannot quietly turn the archive off for every later delete.

**Settings → Account:** every account's own page, for every role. **Change password** (`web/components/settings/AccountSection.tsx`, `POST /api/auth/change-password`, `change_own_password` in `vaf/auth/user_admin.py`) asks for the current password, the new one twice and, when 2FA is set up for the account, the code from the authenticator app or a backup code, so a session left open on someone else's screen is not enough; the route is rate-limited like the login and a wrong password or code counts against the same window. A change signs out every other device of the account at once (their sessions end and their open chats disconnect); the device that made it stays signed in. With a Veyllo App paired, a dialog names the devices first and asks whether they stay connected (`web/components/settings/AppsChoice.tsx`); "Keep connected" is chosen beforehand, and after "Disconnect" the page says how many went or that they are still connected. An admin's reset in the user editor asks the same in its own dialog (`ResetAccountDialog.tsx`), with the number only, read when the dialog opens. "Sign out everywhere" there (`SignOutEverywhere.tsx`, mounted per account) asks nothing more: its question names the account, says that a paired Veyllo App stays connected and where to remove it, and goes away with the editor. An admin's reset of another account's password or 2FA, and a deactivation, sign out every device of that account. The fields are emptied after a change. A forgotten password is not handled here: an admin resets an account under Local Network, User Management, and the admin's own is reset in a terminal on the machine (`vaf users reset-password`). Each change is the security event `password_changed`. Below it, `web/components/settings/SecondFactorSection.tsx` says how many backup codes are left, makes ten new ones with the code from the app and, with the password and a code, sets up a new authenticator app: that signs out every device, this one too, and the next sign-in shows the QR code. With a Veyllo App paired the same dialog asks first, here with "Disconnect" chosen; when the apps could not be disconnected, a dialog says so and its button leads to the sign-in (the chat page waits for it, `staysHere` in `web/lib/ownSignOut.ts`). With no app known beforehand it says that VAF could not tell. While the change runs a dialog covers the settings, so they are not closed before that is said. Under the count it says what to do when the phone is gone: move to a new app while a code is left, ask an administrator when none is. New codes are shown once (`web/components/BackupCodes.tsx`, also on the sign-in page and at the end of the first setup), to copy or to save as a file that names the account, and are kept nowhere in the browser. Below that, `web/components/settings/SessionsSection.tsx` (over `GET /api/auth/sessions`) shows two blocks. **Signed-in devices** lists every live session of the account: the browser and system ("Firefox on Linux"), its address, its last use, when it signed in and when it is signed out unless used (a device on the network after `local_network_session_idle_days` without use), with a "This device" badge for the session the page runs in and "This computer" for the window on the machine itself; the account's paired Veyllo Apps follow as rows of the same list (`GET /api/app-link/devices`: the device's model, the badges "Veyllo App", "Relay" or "Direct" and "Connected", the platform and app version, when it last connected, when it was paired and its fingerprint). **Sign out** ends one other session (`DELETE /api/auth/sessions/<id>`) and its open chat, **Remove** on a Veyllo App ends its access at once after a question (`DELETE /api/app-link/devices/<id>`), and **Sign out all other devices** ends every other one, tokens for programs and Veyllo Apps included, after a confirmation in the house dialog (`POST /api/auth/sessions/end-others`); it shows whenever there is another session or a Veyllo App. **Tokens for programs** lists the account's tokens (name, last use, created, valid until) with **Revoke**, and makes a new one from a name, a lifetime of 7, 30, 90 or 365 days and the 2FA code (`POST /api/auth/tokens`): the token is shown once in a box with **Copy** and the header to send it in (`Authorization: Bearer <token>`), and **Done** hides it for good. A refusal (a wrong code, a held code with its wait, no 2FA set up, a name the rule does not take) is said in the reader's language. Below them, the tab's closing card, **Standing grants** (`web/components/settings/StandingGrantsSection.tsx`, `/api/security/grants`), lists what this account allowed beyond a single call - tools set to "always" or allowed for a chat, and trusted folders - each with a revoke button and **Revoke all**; the next call of a revoked tool asks again. The settings search finds it under Account and jumps to it, also while it loads, and the security overview's note under its grants list points here. It stays last on the tab because its placeholder is measured for two grants: with any other count its height differs, and below the last card that changes only the scroll height. An admin sees and revokes the same for another account in the user editor, under the hands-off switch (`/api/users/<id>/grants`); see [USER_ISOLATION.md](../security/USER_ISOLATION.md#taking-access-away-reaches-work-already-running). In the user editor an admin's **Sign out everywhere** (beside the password and 2FA resets) ends every session of that account and closes its open chats (`POST /api/users/<id>/sign-out`) and shows how many ended. See "Sessions you can see and end" and "Tokens for programs" in [NETWORK_FEATURES.md](../setup/NETWORK_FEATURES.md#authentication-details).

**Settings → Usage:** what this instance has actually consumed - tokens in total, number of requests, an estimated cost, and a table of accounts sorted heaviest first, so "who used the most" is the first row. The numbers are **tokenizer-independent by construction**: every one of them was reported by the provider for a call it billed (`last_request_usage`), never counted by a tokenizer of VAF's. **When a provider reports nothing**, the call is not dropped. We always know WHO called and WHERE it went - the lane, provider and model are decided before the request leaves - and only the provider's own count is missing, which is what an aborted or failed stream withholds. The call is counted, sized by a deliberately crude fallback (words plus punctuation, no tokenizer: it exists to stop a hole, not to be right), and marked as an estimate in three places - `usage=estimated` in the per-call log, a `no_usage_calls` count, and an `estimated_tokens` figure so a reader can subtract it and get back to what the providers actually reported. Measured against a provider's dashboard the residue was 0.6%; this is what it is made of. They are also **complete by construction**: recording happens inside `APIBackendManager.chat_completion`, the one method every lane in the product reaches a model through, so the coder, sub-agents, vision, voice, memory compaction, the mail composer and the browser agent are counted alongside the chat. That replaced a per-turn hook in the agent which could only ever see the chat lane - everything else spent invisibly. A turn now only labels itself (`Agent._set_usage_context`: whose scope, which lane) and the backend books the call. **The ledger is the record; the log is a copy:** the per-day, per-user, per-lane totals in `<data dir>/spend/*.json` are what the view, the export and the budget cap read, while `usage_YYYY-MM-DD.log` is a per-call trace for a human (lane, provider, model, tokens, cost, session, plus the cache split and a `cut=` marker when the output limit ended the reply). Coverage is now every lane without exception: tools reach a model through `BaseTool.query_llm` -> `complete()`, which labels the call with the `caller` it already receives (`tool:web_search`, `tool:librarian`, ...), so a search inside a chat turn no longer bills as the chat. The **local** path in `complete()` posts straight at the llama server and never touches the backend manager; it records too, because free is not the same as invisible and a view that shows only the paid calls cannot answer what the machine did. The **coder** runs in a subprocess over its own HTTP client - the last lane that could spend without appearing anywhere, and usually the largest - and books both of its paths, the streaming one after asking for `stream_options.include_usage`. **A sub-agent process books to the account it was spawned for:** a child labels nothing, so `record_call` falls back to `VAF_USER_SCOPE_ID`, the identity every spawn hands its child as data, and a workflow run labels itself with the account it runs for (`WorkflowEngine.execute`). Before, both read as unlabelled and every coder, librarian and browser call made for a second account was booked to the machine owner - in the totals, this view and the budget cap. Beyond those, each lane names itself with the `@usage_lane(...)` decorator from `vaf/core/cost.py` - `memory`, `vision`, `voice`, `librarian`, `mail`, `browser`, and - derived by `Agent._set_usage_context` from markers the agent already carries - `subagent`, `automation`, `thinking`, `room`, `background`, with `main` for an ordinary chat turn. The unattended lanes were always counted (they reach the model through the same backend); naming them is what lets an operator see that a 2am automation, not a person, is the reason for a day's bill. Order is deliberate: a sub-agent runs its own agent whose run kind is an ordinary chat, so the process marker wins - so the log answers which part of the product spent the tokens, not only that they were spent. The decorator exists instead of a `with` block at each site because these are whole functions whose bodies would have to be reindented, and it handles generators explicitly: a streaming lane does its work while the caller consumes it, so a label that ended when the generator was built would cover none of the tokens. A **Refresh** button sits beside the tab's description, because the ledger keeps being written while the dialog is open. Nothing is built on that log, because logs rotate and get deleted; it is the only log writer that ignores the debug-logging switch, since a spend record a settings toggle can silence is not a record. That is why two providers who disagree about what a token is still add up to the invoice. **The unit travels with the amount.** Veyllo publishes list prices in EUR and every other provider in USD, so each recorded call stores the currency it was priced in (`CostEstimate.currency`), the ledger keeps a per-currency map beside the legacy `usd` total, and the page prints from that map - a period that used two providers shows both amounts rather than a sum of euros and dollars, which would mean nothing. The legacy field stays for ledgers written before this and for the daily cap that reads it, **Converting between EUR and USD** is a two-state toggle at the top right of the first panel, and the choice is remembered across visits - a reader who works in one currency should not have to say so again. Selecting one converts EVERY figure on the tab, the price comparison included: without that, the cheapest model per provider would be picked by comparing euros against dollars. The toggle appears only when a rate is available. The rate is the European Central Bank's daily reference rate, fetched server-side (`GET /api/usage/fx`) because the ECB's own endpoint sends no CORS headers, and cached for a day - it is published once per business day, so asking per page view would be pointless traffic on a free service. A single footer at the foot of the tab names the ECB as the rate's source (their terms ask for that attribution) and states once what every figure above already is: an estimate from published list prices, without liability, on prices a provider can change at any time and which take a while to be updated here. Said once at the end rather than beside each number, where it would be noise. Conversion is a VIEW: the ledger keeps what each provider billed in its own currency, it is off by default, and amounts with no recorded currency are never converted - there is nothing to convert from. When no rate can be had the toggle does not appear at all rather than converting at a guessed number. A cost is shown as ONE number or not at all: where a period mixes currencies, or holds amounts recorded before the unit was stored, the figure is a dash and the reason is written beneath it - two amounts joined by a plus is not something a reader can act on, and adding euros to dollars would be a number that means nothing. The same figures and the same maintenance action exist on the command line (`vaf usage show`, `vaf usage set-currency EUR`), because a headless install has no tab and a ledger rewrite must not require reaching into Python. Amounts recorded before the unit was stored can be attributed ONCE, by the operator rather than by the software: `stamp_legacy_currency("EUR")` in `vaf/core/cost.py` fills in only what is missing - a day that straddles the change keeps the amounts it already recorded - writes a `.bak` beside each ledger first, and is a no-op on a second run. It exists because the operator knows which provider they were running and the ledger cannot: the field was called `usd` while a Veyllo call inside it was euros. An amount that cannot be attributed to a currency - a record from before the unit was stored, or the part of a straddling day that predates it - is carried under `?` and printed without a symbol. Carried rather than guessed, because the field was called `usd` while a Veyllo call inside it was euros; and carried rather than dropped, because dropping it is the defect this replaced: a period holding both kinds of record showed only the newer amounts, hiding almost the entire total behind a few cents. `_merge_currencies` is the one place that does this, so the totals, the day, the lane, the provider row and the export cannot disagree about it. The money beside it is the one estimate on the page - it comes from a price table that ages, and calls to a model missing from that table are priced at the expensive end and flagged as an upper bound, in this tab, in the export and in `vaf usage show`. **Money is admin-only, and it is stripped on the server.** A non-admin's response carries their own tokens and call count and nothing else: no cost, no percentage share, no other account. The share is withheld with the cost on purpose - a percentage of a total is a statement about everyone else - and the comparison and export panels are hidden with it. Doing this in the UI alone would have left the numbers readable in a network tab. A `costs_visible` flag tells the page which of the two it received. The tab is visible to everyone, but the two views are different endpoints, not a client-side filter: an admin gets every account (`GET /api/usage`), anyone else only their own line (`GET /api/usage/me`), because one tenant must never see another's consumption. Local models are free and contribute tokens but no cost. The chat's own **Context Window** header carries a **Usage** button straight to this tab: that header says what the conversation is carrying, and what it has cost is the next question a reader has. See [CONTEXT_MANAGEMENT.md](../memory/CONTEXT_MANAGEMENT.md) for the setting that decides how many tokens a single reply spends.

Below the table the tab continues with two more panels. **Last 7 days** is a bar chart (inline SVG, no charting dependency) with a dashed line across the busiest day, so a bar is read against something rather than against nothing; days with no traffic are drawn as gaps rather than skipped, because a chart that drops quiet days makes a burst look like steady traffic. **A bar is clickable**: it opens that day's breakdown by lane - chat, thinking, automation, sub-agent, group chat, memory, vision, voice, librarian, mail, browser - each with its tokens, requests and (for an admin) cost, sorted heaviest first. A day recorded before lanes were tracked says so instead of showing an empty list. The whole series is instance-wide, so a non-admin receives it EMPTY rather than omitted: the page reads its length, and it would disclose when other accounts were busy, which is the same thing the percentage shares are withheld for. Under it each account gets a share bar with its percentage, request count and token count - that is the "who used the most" answer as a number. **By provider and model** sits inside the first panel, between the headline numbers and the per-account table, and answers where the work actually ran. VAF can point chat, vision, sub-agents, the tool model and the thinker at different providers - or at a local model - and the price between them differs by an order of magnitude, so a total without that split is unreadable. Every recorded call carries the provider and model that SERVED it, not the ones it was asked for: a routing alias is booked as the model it resolved to (`deepseek-auto` as `deepseek-flash` or `deepseek-v4-pro`), a model of another provider that was dropped as the provider's own model, and a call a failover link answered under that link's provider. Amounts recorded before that stay as recorded (a `deepseek/deepseek-auto` row priced at the unknown-model rate) and keep the upper-bound note until they leave the period; the ledger keeps no per-call split from which they could be repriced. `vaf usage show` names those rows and says so, decided from the rows themselves (`cost.alias_rows_priced_as_unknown`: an amount above anything the alias costs at today's prices), so a call booked under the alias today does not trigger it. The web tab shows only the generic note. The ledger keys a breakdown on `provider/model`, aggregated on the day and over the period, and the same rows appear when a bar in the chart is opened. Local rows show tokens with no cost, which is what a local model is.

**What this would cost elsewhere** prices the very same tokens - the same 30-day window as the table above, named in the panel so the figures are never read as a monthly rate or a lifetime total - with each provider's public list price, quoting each one at **its cheapest model for this usage** - which model that is depends on the sent/received ratio, so it is decided per provider from the real token counts rather than fixed to a "representative" model that could flatter one side. Veyllo leads the list by construction (it is this product's own API); the rest follow. Tapping a provider opens a dialog with its whole model list: the per-million rates for sent and received tokens, what each model would have cost for these exact tokens, the cheapest one marked, and the token counts the arithmetic used - so the row's headline figure can be checked rather than trusted. The last row is a custom one where the reader names their own price and enters the two rates (the inputs appear only after it is opened, so an empty form does not sit beside the real providers looking mandatory). Prices come from `GET /api/usage/prices`, served from the model catalog `vaf/core/model_catalog.py` (as `PROVIDER_PRICING` in `vaf/core/cost.py`) - the same table the model dropdowns and the ledger's own estimate read, so the page cannot quote one number and bill by another, and every model a user can pick has a price. The panel lists each provider's current models; retired ones stay priced for the ledger but are not compared. The panel quotes standard list prices only: no cache, batch or off-peak discount and no long-context surcharge, because a comparison assembled from each provider's best case would flatter whoever runs the most discount programmes (DeepSeek is quoted at peak, OpenAI at short context). The ledger's estimate of a call that happened is different: it applies what that call reported and the provider billed, the model's own cache-read rate and the long-context tier when the whole prompt is above the model's threshold (OpenAI 272K, Gemini 2.5 Pro and 3.1 Pro Preview 200K, Claude Haiku 5.5 100K). Where a provider runs a dated promotion, the catalog carries the regular rate, the upper bound a spend cap should read. **Currency is reported, never converted:** Veyllo publishes in EUR and the others in USD, and the module carries no exchange rate it would have to keep current, so the unit travels with the price and the footnote says so. Every price also carries **the date it was last checked** (`PRICES_AS_OF`, the catalog's `CATALOG_AS_OF`, served as `as_of` and rendered beside the footnote and in the dialog, and printed by `vaf usage show`): providers reprice, and a list price shown without a date is a claim about today that was verified on some other day. Move that stamp in the same change as any price. **Export** (admin only) downloads `GET /api/usage/export`: the period as XML, carrying everything the tab shows and in the same shape - totals, per user, per provider/model, and one `<day>` per date with its own lane and provider rows, so a reader can follow a figure from the total down to the day it happened on. The document names its period on the root element (`from`/`to`) and every amount is written as `<estimated-amount currency=... value=.../>`, one per currency, never a sum across them. A `<note>` is the FIRST element, deliberately: a reader opens this in a spreadsheet and sees numbers before prose, so the caveat cannot sit at the bottom. It is written as a statement of method rather than a disclaimer - what the token counts are, that the amounts are estimates from list prices without discounts, that an unpriced model makes the figure an upper bound, that currencies are not converted, and that local models carry tokens and no amount. The `<method>` block underneath keeps the same facts in field-by-field form.

**Settings → Advanced:** **Deleted chats** beside the backups: for how many days they are kept (`deleted_chats_keep_days`, 0 to 365). Saving a shorter time first asks the server how many chats would go for good and says the number; with none it saves at once. While the field holds no whole number from 0 to 365, the saved value stays, and a line under the field says so; closing the settings ends a question that is still being prepared. The number shown is the one VAF goes by, which is longer than the one in the file when that one broke. When deleted chats cannot be read and are on nobody's list, their number and one button to remove them stand below. **Failover** (the resilience level and the provider chain behind it, plus the first-token deadline, the triggers, whether the primary is preferred again, and how long a provider that just failed is skipped before the next message re-checks it; all keys admin-only, see the Failover table in [CONFIG_SCHEMA.md](../setup/CONFIG_SCHEMA.md)), **Attachments** (hierarchical document indexing), system options - including the tool-step budget (`max_tool_turns_per_step`, with a no-limit switch `tool_loop_unlimited`, both admin-only) and the admin's own hands-off switch (skips tool confirmations for the admin's account, announced per use as a `gate_bypassed` event) - and management panels (each a row that opens a sub-modal): **Tools**, **MCP**, and **Workflows**. The **MCP** row ("N connected / M configured") opens a panel to add, edit, or remove MCP servers (admin only; a remote server's form also sets whether every account signs in on its own); the card of a server that did not connect shows the reason - see [MCP_INTEGRATION.md](../agents/MCP_INTEGRATION.md). Signing in to such a server is every account's own step, under Connections, "MCP services" (`McpSignIns.tsx`, one row per server with this account's state and a Sign in / Sign out button; hidden while no server signs accounts in). The last row, **Update and Repair**, opens the maintenance dialog described below. Below it, **Backups** (`web/components/settings/BackupSection.tsx`, `GET /api/system/backups`): one status line read from the same fields as the health check's backup row (off, the newest backup, none yet, too old, or the last automatic run failed with its reason), the schedule (off, daily, weekly on Sunday), its time of day in the admin's own timezone and the three retention numbers, which are config keys saved with the page like the rest of the tab, a **Back up now** button that runs as a job (`POST /api/system/backups/run`, refused while a repair or a profile switch runs, and each of those refused while it runs) and afterwards names the file, its size and the backup's own warnings (a version 1 recovery key, sign-ins in the OS keyring), and the newest ten backups of the folder with the folder's path. It sits under Advanced rather than as a tab of its own so the settings list does not grow. See [BACKUP_RESTORE.md](../setup/BACKUP_RESTORE.md#backups-on-a-schedule).

**The Tools panel** (the sub-modal behind the **Tools** row) groups the installed tools into bundles - one card per integration or area, from the `category` each tool declares on its class (see [TOOL_ROUTER_ARCHITECTURE.md](../agents/TOOL_ROUTER_ARCHITECTURE.md), section 9). Clicking a bundle card opens a shelf across the full width of the grid, in its own row directly under the card that owns it, with that bundle's tool cards inside; a small notch on the card points at the shelf it opened. Only one shelf is open at a time. The grid itself does not reflow - the cards keep their places and the only movement is that what sits below the shelf makes room, which is why opening a bundle no longer sends a hundred unrelated cards to new positions. Tools a user uploaded appear in their own bundles - a custom tool declaring the GitHub bundle is listed under **Custom GitHub**, directly beside the built-in **GitHub** and never inside it, because a bundle says where a tool comes from and an uploaded file must not borrow the standing of the shipped ones. Typing in the search box switches the grid to the matching **tools**, flat and ungrouped, because someone searching is looking for a tool rather than for a bundle. The shelf's open and close durations grow with its height, so a bundle four card rows tall does not collapse four times as fast as a one-row bundle. Its header answers "how much of this does the agent already know" before you search for anything. Three counters sit to the right of the search box: **Total**, **Learned** and **Unlearned**, counted over the full tool list and not over the filtered grid, so they keep agreeing with the "N modules installed" line above instead of tracking what you typed. **Learned** is strict equality on the `learned` state and **Unlearned** is the remainder, so the two always add up to Total: the backend annotator can leave `learned_state` off a tool entirely, and an invalidated record (`stale`) is no longer counted as learned until the tool is trained again, so both land on the Unlearned side. The per-tool badge on each card is finer-grained and unaffected - it still reads `Learned`, `Learning`, `Stale` or `Not learned` for that one tool.

**While a training run is in flight**, the same header shows a centred amber pill, "Active learning run for `<tool>`", with a pulsing dot and a `+N` suffix when more than one run is going; clicking it opens that tool's training dashboard. It is fed by `GET /api/whare_wananga/active_runs`, which consumes the framework's own set-level reader (`vaf.whare_wananga.active_runs`) rather than filtering the job table a second time, and it is polled every 2 s while the modal is open instead of being pushed over the WebSocket: the indicator lives inside a modal a reader deliberately opened, not in a machine-wide banner, and it is invisible almost all of the time. Runs that nobody started from this browser light it up too - the eager worker, the retrain drain and the teacher all register there - but only inside the server process, so a `vaf ww train` started in a separate shell stays invisible.

**Training a tool** is offered from the code viewer (**7. Code Viewer** below), whose header carries exactly one of three mutually exclusive actions: a red **Tool not configured** label - not a button, the connection has to be set up first; a green **Tool trained** button that only opens the training dashboard to read the metrics and starts nothing; and an amber **Train tool now** button for every other state. The amber one asks first. The dialog states the two things a run actually costs: it runs the tool for real dozens of times and makes dozens of model calls to learn from the results, which count towards usage like any other call, and a started run cannot be stopped and has no time limit, so an interrupted run leaves the tool back at Learning until it is trained again. It deliberately does **not** claim that training blocks anything else, because it does not: a run refuses only a second run of the same tool, and automations, sub-agents and ordinary chat keep going beside it. Irreversible tools are never probed - the runner refuses every tool declaring `side_effect_class = "irreversible"`, every send lane among them, with `skipped=True` before it calls anything - so a training run cannot send a message.

**Settings → Advanced → Update and Repair** (`web/components/settings/UpdateRepairModal.tsx`, admin only). A wide dialog with two halves.

*Right half - the services.* The Docker containers are drawn as a node graph: a VAF hub on the left, one node per container on the right, one edge each. A container the installation profile leaves out (the speech containers under Lean) is grey with "Not used (no local models)" and never counts as an issue. The colour is not "is it running" but "does it answer": green when the container runs and its probe succeeds, red when a required container is down or runs without answering, amber when it publishes a different port than the configuration expects or its own health check is unhappy (and for an optional container that runs without answering), grey for an optional container that is absent or stopped. Below the containers one **Sandbox** node (`vaf-env-*`) stands for the sandbox environments, which are no compose service: it says how many run and how many are stopped, or "None created yet", and adds "Image not built yet" while the scratch environment still runs on the slim fallback image; it is green while one runs and grey otherwise, because grey is its normal state, so it is never listed as an issue and the repair has nothing to start for it (the snapshot's `sandbox` row, see [DOCKER_SERVICES.md](../setup/DOCKER_SERVICES.md)). Below it one **Personal browsers** node (`vaf-browser-u-*`) stands for the per-user browser pool: "2 running, room for 3 more", "Off" when the pool is switched off, or "Unknown"; green while one runs and grey otherwise, and never an issue either, because a full pool sends people to the shared browser by design (the snapshot's `browser_pool` row). Below it one **Local engine** node (llama.cpp or vLLM, the snapshot's `local_engine` row, `local_engine.status_row`): llama.cpp with "server running" or "idle", vLLM with its version and model and running, loading or idle, amber with "Change it under AI & Model" when vLLM is chosen but not installed or not supported here, grey with "Not used (no local models)" under Lean; never an issue and never a repair target, since the repair cannot install an engine. Data comes from `GET /api/system/services` (`vaf/core/service_health.py`), polled every 10 seconds while the dialog is open and paused while a repair or update runs. Everything that is not green is listed underneath, with one `host` line above the containers when the Linux host has IP forwarding switched off (the snapshot's `host` row: every container runs and none can reach the internet), and **Repair**, the button under the VAF hub (in the bottom bar on a phone, where the graph is too small to tap into, and in the panel that replaces the graph while Docker is unreachable, because the repair starts it), starts `POST /api/system/services/repair`. While it runs, the edges of the containers it is about (what was not green when it started) turn amber and move; afterwards an edge whose container is still not running or not answering turns red, one that is still inside its start window stays amber, and the others take their colour again. In that case the repair's first step switches forwarding back on, which asks for the password once in the platform's native dialog, the same one the firewall setup uses; on a server, whose service cannot gain root, the step does not try and names why, with the two commands to run in a terminal. A container the stack start has not reached yet (the optional ones come up after a `--build`) reads "Starting" in amber, not stopped. While a container is inside its own start window the button waits instead: it counts down and says the containers are starting, because right after a VAF start the services are legitimately on their way up and repairing them would only restart what is already booting. The countdown is each container's own `start_period` (30 seconds for the database, 120 for the speech services), so it is right per service rather than one number for all, and the dialog polls every 3 seconds while that lasts instead of every 10. That repair is a JOB, not a request: it can take minutes (starting a container engine), so the POST returns `202` and the dialog follows `GET /api/system/services/repair` every 1.5 seconds, rendering each step as it finishes. The same run is `vaf repair` in a terminal - see [DOCKER_SERVICES.md](../setup/DOCKER_SERVICES.md) for what repair does and what it deliberately never does.

*Left half - the version.* The installed version and the timestamp of the last update check come from `GET /api/system/update`, which reads `~/.vaf/update_cache.json` and never touches the network. **Check for updates** (`POST /api/system/update/check`) is the only thing here that asks GitHub. When an update exists, the new version, its release notes and a restart warning appear; **Update now** asks once more and then calls `POST /api/system/update/apply`.

*What happens during an update.* The endpoint spawns a DETACHED `vaf update` process, answers immediately with the server-clock `started_at` of the run, because the update stops the very server that answered. The updater first downloads and checks the packages of the new version while the server goes on running, and stops it only when all of them are there ([RELEASING.md](../setup/RELEASING.md#the-packages-are-checked-before-vaf-stops)). The dialog waits on one voice: same-origin `GET /api/version` every 2.5 seconds with a 2 second timeout. The server that serves the page is the backend itself, so that answer comes as soon as the backend is back; a version higher than the one it started from means success, and the page reloads itself three seconds later. The updater removes the web build (`web/out`), so the first start after it builds the interface again: until that build is done the reload shows the startup splash, which reloads itself every 5 seconds ([How the web interface is served](#how-the-web-interface-is-served)). (While a Next.js server served the pages it was down for its own rebuild for minutes after the backend was back, and the dialog polled the backend's port directly as a second voice; that lane is gone with it.) The hard verdict needs the outcome file: `vaf update` records how every run ended in `~/.vaf/update_result.json` (`succeeded`, `rolled_back`, `recover_needed`, or `failed` for aborts that changed nothing, e.g. a dirty tree, a Python the new version does not support or a package that could not be loaded; the server goes on running then, and reading this route frees the update lane, so the next update, repair or backup is not refused; an updater that is gone without a result, killed for example, is noticed two minutes after its start at the earliest, by its lock `~/.vaf/update.lock`, and gets a `failed` here, or `recover_needed` if it had begun to change VAF; where a person has to type something, `by_hand` holds the `reason`, the `commands` in their order, the `folder` they are typed in, `powershell`, true where they do not work in cmd.exe, and `solve_first`, true where they help only once the cause in `reason` is gone, and `error` holds the same as text, one command a line; it is null otherwise and may be missing in the file of an older version; `error_code` is `package_checksum`, `package_unavailable`, `package_download` or null, and may be missing in the file of an older version), `GET /api/system/update` serves it as `last_result`, and when same-origin answers with the OLD version the dialog reads it (authenticated, so same-origin only), accepts it only if its `finished_at` is at or after the run's `started_at`, and shows a failure screen naming what happened and where the log is (`~/.vaf/logs/update_web.log`) instead of waiting out the clock. For the three codes it shows a sentence in the person's language in place of `error` (`web/lib/updateWait.ts`), for a code it does not know the text. With `by_hand` it shows the folder and then each command in a numbered box of its own with a copy button, and for a rolled back run a headline that says that not all packages are back. No fresh outcome plus the old version simply means the updater still downloads or has not stopped the service yet: keep waiting. Ten minutes after the server's last answer, or an hour after the start, it stops guessing: the timeout screen says that the update is not finished yet, and Keep waiting carries the run's freshness anchors along so a late verdict is still recognised, also after the dialog was closed or the page reloaded. Two `sessionStorage` keys carry this across the reload: `vaf_update_pending` (written BEFORE the POST, so closing and reopening the dialog resumes the waiting screen; it also stores `started_at`) and `vaf_update_done` (the one-shot "update finished" line). The dialog does nothing to the WebSocket; `page.tsx` reconnects on its own and the final reload re-initialises everything. Seven situations refuse with a `409` and a sentence instead of a broken restart: a package (pip) install; a source tree that is not a git checkout (a downloaded archive - `vaf update` can adopt it, but only after a terminal prompt that explains what `git reset --hard` does to the folder, and an unattended run would answer that prompt for the user); server mode without `systemd-run`; an earlier update that never finished; an update already running, wherever it was started (the answer carries the code `update_running` beside its sentence, and the dialog says it in the person's language); a repair still running; and a VAF the updater cannot identify at all (no service pid record that names a running VAF, no instance record, nothing owning the tray's singleton port: the stop step would do nothing and the start step would add a second server). A desktop launch is fine on every platform: the running VAF records how it was started (`~/.vaf/instance.json`, see `vaf/core/instance.py`), and the updater stops that process and starts it again the same way, window and tray icon included. A second click is refused the same way, because both processes would fetch and reset the same checkout against each other.

**Settings → AI - Download model from Hugging Face:** This option is only available when the **local** model provider is selected with the llama.cpp engine (a GGUF is llama.cpp's; under vLLM the vLLM model picker takes its place), and not at all under the Lean (API) installation profile, where the server refuses it as well. You can paste a Hugging Face repo id that **contains GGUF files** (e.g. `seanbailey518/Nanbeige4.1-3B-GGUF` or `Edge-Quant/Nanbeige4.1-3B-Q8_0-GGUF`). Base-model repos (safetensors only) do not offer GGUF; if you see "No GGUF files found", search on Hugging Face for "<model name> GGUF" and use that repo. Click Download to open the confirmation dialog. A confirmation dialog opens with the model card (README) and a list of GGUF files to choose from; after you confirm, the download starts. The card is third-party text: its links open in a new tab, and its pictures show as links (see Images in Markdown under Security). Progress (percentage, bytes, speed) and a Cancel button are shown in Settings. If you close Settings while a download is in progress, the download continues in the background; a compact progress indicator appears on the main chat page so you can see status and cancel from there. When the download finishes, a toast shows success or error and the model list refreshes. The same progress banner also appears when VAF **auto-downloads** a model on first use (for example an empty `models/` directory, where the default model is fetched on the first prompt) - not only for WebUI-initiated downloads - and clears the same way when it completes; and for a vLLM model downloaded by an engine switch, whose closing frame carries no model list, so the GGUF list stays as it was. The banner's Cancel is an admin's: it also ends a download this page did not start (the automatic one, a vLLM model), which before did nothing. During an engine switch the maintenance banner shows "vLLM setup: <phase>" (wrapping to a second line on a phone) with its step count and no "Please do nothing and wait.", since llama.cpp keeps answering until the switch is done. A switch that stopped shows "vLLM setup stopped" with a second line that says why (the frame's failure code, for example "The model does not fit in the free GPU memory."), and for an admin **Details**, which opens Settings on AI & Model; a page loaded after the end shows no banner.

**Settings → Connections:** Manage external integrations (Email, Calendar, Cloud, Veyllo App, Discord, Telegram, WhatsApp, GitHub, etc.). Under Communication the Veyllo App card is listed first, followed by the other messengers; the cards appear in the order of `CONNECTION_APPS` in `ConnectionsPanel.tsx`, which nothing re-sorts. The WhatsApp, Telegram and Discord windows and the mail window show the inbox's state on every row (the red unread pill, the amber "Waits for you" chip, "Agent answered", "Done"), turn the list header's right side into an "N waiting for you" button that jumps to the next waiting chat, and mark a chat read when it is opened; the three messenger windows also carry an "All read" button above their chat list, next to the refresh symbol, that reads every chat of that channel at once (see [INBOX.md](../integrations/INBOX.md)). A search field at the top filters the list by name or category (e.g. type “GitHub” or “Kalender” to jump to that connection). The **GitHub** category opens a dashboard with a rights-overview strip (toggle read/write per account), connected accounts, an event timeline (agent actions, newest first), and a repositories panel (repos for the selected account with links to GitHub). The **Calendar** category shows Google Calendar and Microsoft Outlook, the sync sources of the VAF calendar; the gear on a connected card opens the Calendar Dashboard, the sync settings (accounts with their sync state, the switch per account, which account new events go to, the default reminder, sync now); they use the same OAuth connection as Email (connect Gmail or Outlook under Email first). The **Contacts** gear opens the Contacts window, a wide two-pane contact book with a filterable list, bulk actions, one activity timeline per person (messages, mails, notes, events) and a jump into the WhatsApp or Telegram chat; fields, routes and the window are described in [CONNECTIONS.md](../integrations/CONNECTIONS.md#contacts). The **Inbound** card under Contacts (admin only; the Front Office) opens the Inbound window: a switch per channel, WhatsApp, Telegram and E-Mail, that lets everyone who writes there reach the agent (switching on asks once and allows the channel's contacts in the book; a person is kept out with their own "Let the agent reply" switch; the mail row adds the reply mode, draft first or send at once, and answers only senders the mail provider verified, see [FRONT_OFFICE.md](../agents/FRONT_OFFICE.md#mail)), the owner's instructions for those answers, and the knowledge, documents learned into a lane of the memory store that only a contact's turn reads, with the switch that lets those turns also read the owner's general memory; its header has **Open inbox**, and the inbox's rail has **Inbound** for the way over, see [FRONT_OFFICE.md](../agents/FRONT_OFFICE.md#the-front-office-window-in-connections). **Connect** on the WhatsApp card opens the setup window (`web/components/connections/WhatsAppSetupWizard.tsx`), whose QR code is a PNG drawn on the server, like the Veyllo App's, so no outside service sees it, see [WHATSAPP_INTEGRATION.md](../integrations/WHATSAPP_INTEGRATION.md#setup). A refused call is shown in the interface language with the buttons that help for it. A refused **Disconnect** leaves the card as it was, with the reason in the red line under it, and a refused **Re-link** leaves the WhatsApp window open with the reason; the setup window opens only after the login was removed (see [Answers and codes](../integrations/WHATSAPP_INTEGRATION.md#answers-and-codes)). The **WhatsApp** window shows your agent's number's chats; where the agent does not answer (a read-only sender, or the channel with inbound to the agent off) it has a compose box under the conversation that sends your own words from that number and, to the right, the Composer that drafts into the box (the mail window's assistant on the shared lane), see [WHATSAPP_INTEGRATION.md](../integrations/WHATSAPP_INTEGRATION.md#dashboard). The **Veyllo App** card (every account; it shows how many devices the account has paired and whether the relay is on, and has no on/off switch and no disconnect, since access ends per device) opens the Veyllo App window (`web/components/connections/VeylloAppSetupWizard.tsx`, `/api/app-link/*`) in six numbered steps: (1) what the app can do (the window names the paired device the Veyllo App, or a device, never a phone), the app's name for VAF and that the app's agent uses VAF as a tool, with a link to Veyllo's privacy policy; (2) what Veyllo sees and what it costs, each under its own heading, the cost without amounts and with a link to the prices on veyllo.app in the UI's language; (3) the account's own 2FA code, typed into the footer between Back and Show QR code (an empty code, one that is not six digits, or one VAF calls wrong marks the field red for 1.5 s and sets `aria-invalid`; the button stays enabled so the press can say so; below md the field stands above the button); (4) the QR code (a PNG drawn on the server) with its countdown from the server's clock and the Veyllo Relay / Local switch below it (a radiogroup whose thumb slides, the code and its explanation fading in again on each switch; still under reduced motion; only Local while an admin has the relay off), where a code VAF could not issue, and a refused, run-out, used-elsewhere or failed one, says so, with "New code" in the footer; (5) "Is this your device?" with the device's model and fingerprint; (6) connected. The window uses the shared setup-window frame (`web/components/connections/SetupWizardShell.tsx`: the Discord window's size, header, numbered steps, Back and the step's action in the footer, a full-screen sheet on a phone; the current step is ringed, a dark ring in the light theme and a white one in the dark theme, with a gap in the panel's colour). That stepper, `SetupStepper` in the same file, is the one stepper of every window with numbered steps: the Discord, Telegram, Cloud and GitHub windows use it inside their own frames, and the first-run wizard on the login page builds its labelled row from its `StepCircle` and `StepConnector`, with the ring's gap in the page's colour. Done steps are a neutral circle with a check, not green, future steps muted; `tests/test_veyllo_app_web_static.py` refuses a step circle built anywhere else; Back walks steps 1 to 3, and from the QR on only closing the window leaves a pairing. The window asks `GET /api/app-link/pairings/current` every 2 s while it is open, visible and the pairing is running, and closing it withdraws a live code or refuses a waiting device. An admin also finds the always-open section "Veyllo Relay for this VAF installation" on step 3, under the code field, with a sentence saying it decides for every account and that the way of the account's own Veyllo App is chosen under the QR code (step 4): the relay switch, its state and counts, "Renew relay key" (asks first), "Sign out of the relay" (with the admin's 2FA code) and every account's devices with Remove; see [VEYLLO_APP.md](../integrations/VEYLLO_APP.md#pairing). The **Email** tile opens the mail client window (three-pane; its gear opens the in-client account panel). Suspicious emails are marked there with a warning badge and reason; they remain visible to the user, but are hidden from agent mail tools by default for safety. Every thread row and reader header also carries the sender-verification badge (a green shield for a sender the account's own provider verified, a grey one for a pass on another domain, a warning shield for an unverified sender, red when the mail claims your own domain; machine mail such as a bounce or an auto-reply shows its kind instead; nothing until the provider's id is learned), and the account panel shows per account which provider id the verification trusts, with **Learn from the mailbox** to set it up, see [EMAIL_CLIENT.md](../integrations/EMAIL_CLIENT.md#verification-and-cases). When Inbound answers on mail, the agent's held answer appears above the thread's messages as "Your agent's draft" with **Send**, **Edit** (the reply composer opens with the text) and **Discard**; the inbox shows the same draft on the thread's row with Send and Discard. For safety, IMAP/SMTP hosts that resolve to loopback or a private/link-local address are refused (SSRF guard); operators running a legitimate LAN or self-hosted mail server can opt in by setting `email_allow_private_hosts: true` in `config.json` (default `false`). When a calendar is connected, the settings (gear) icon opens the **Calendar Dashboard**: left sidebar lists connected accounts with links to open Google Calendar or Outlook in the browser; main area shows upcoming events from the API with selectable range and refresh. See [CONNECTIONS.md](../integrations/CONNECTIONS.md) and [CALENDAR_INTEGRATION.md](../integrations/CALENDAR_INTEGRATION.md). Below the credentials for commands, **SSH to your servers** (`web/components/settings/SshSection.tsx`, `/api/ssh`) shows this account's public key for the agent's `ssh` tool (with Copy, and **Create key** while there is none; a key is never replaced) and the servers the account confirmed, each with its fingerprint and a remove button (it asks a second time, since the remembered host key goes with the server; the next connection then asks again). The section is hidden for an account the `ssh` tool is not enabled for; see [CONNECTIONS.md](../integrations/CONNECTIONS.md#ssh-to-your-servers). Below it, **FTP to your web space** (`web/components/settings/FtpSection.tsx`, `/api/ftp`) lists the FTP servers the account confirmed, each with how its certificate is trusted (a certificate authority, a remembered certificate with its fingerprint, or amber "Not encrypted" for plain FTP), and a remove button (it asks a second time; the next connection then asks again); hidden for an account the `ftp` tool is not enabled for, see [CONNECTIONS.md](../integrations/CONNECTIONS.md#ftp-to-your-web-space). Below that, **Sandbox environments** (`web/components/settings/SandboxSection.tsx`, `/api/sandbox`) lists this account's sandbox environments, the containers the agent runs, installs and tests code in, each with its kind (temporary, project, scratch), its network, whether it runs, when it goes away and how many background processes run in it, with **Stop** (the files stay) and **Delete** (container, files and network; the button asks a second time). An admin may tick **All accounts** to see everybody's and stop or delete one; nothing in the section runs code. See [SANDBOXING.md](../security/SANDBOXING.md#sandbox-environments).

**Settings → Automations:** View scheduled automations (user-scoped when multi-user is used; root/global automations such as "Daily calendar check" are also shown so the list matches the agent's `list_automations` tool). To create one manually: click **Create New** (or use the **Kalender** entry in the sidebar footer) to open the calendar window; choose month, then day, then an hour slot in the automations lane. The window shows the appointments of the VAF calendar beside the automations: a day view with an all-day row, a sticky header naming the two lanes, an events lane (a click on an empty hour creates an appointment; the popup edits title, time, all-day, location, description, linked contacts, the reminder and whether the event is also written into the connected calendar) and the grey-tinted automations lane with lightning chips; the current hour is framed in red with the time under its label, and a legend above the month grid names the blue and grey dots (see [CALENDAR_INTEGRATION.md](../integrations/CALENDAR_INTEGRATION.md)). The sidebar footer also includes the **Inbox** (every conversation across every channel, with a badge: the amber count of conversations waiting for you, or a red dot when something is unread; see the Inbox window section and [INBOX.md](../integrations/INBOX.md)), **Notifications** (opens the Notifications popup) and **Settings**. Opening the calendar window (footer) also triggers the calendar ensure-daily-check API when a calendar is connected, so the Daily calendar check appears in the list without opening Settings first. A popup lets you set repeat (once, daily, weekly, monthly, hourly), time, a detailed prompt, and an optional name. Creation is sent via WebSocket (`create_automation`); the list refreshes on success. The agent can also create automations via the `create_automation` tool in chat.

The same calendar window includes a **per-user planner**:

- **To-do list** (left column): User and agent can add items via an "Add to-do" popup (text and optional due date). Each item has a done checkbox (updates via WebSocket) and a delete button. Data is stored per user and loaded when the calendar opens.
- **Notes** (bottom section, fixed height): User and agent can add notes via an "Add note" popup (optional title, content). Each note shows created-at and can be deleted. The list scrolls inside a fixed-height area so the layout does not grow.

Planner data is loaded with `get_automation_notes` and `get_automation_todos` when the calendar is opened (from the footer or from Settings). Create/update/delete use WebSocket messages; the UI updates optimistically where applicable. The agent can manage the same data via tools: `add_automation_note`, `add_automation_todo`, `list_automation_notes`, `list_automation_todos`, `delete_automation_note`, `delete_automation_todo`.

**Logs window (admin only):** Clicking **Logs** in the sidebar opens a split-pane log viewer (same window size as the Automation window). It is only visible to users with the `admin` role.

The left sidebar has five sections:

- **Overview** (top) - the protection dashboard (see below). The default view when opening the window.
- **Timeline** - the agent tool-use timeline as a horizontal scrubber (see below).
- **Tool Use** - the same timeline events as a vertical, expandable tool-call list ("Tool Calls", newest first; sub-agent, thinking-run, and training entries get their own icons).
- **Activity** - the notification feed: thinking-mode results, automation run results (success/error + summary), handoff decisions, and channel replies. Items expand to show the full summary. Loaded from `GET /api/notifications`; new items pushed via WebSocket.
- **Log Files** (collapsible) - lists every `.log` file in the VAF log directory (`~/.vaf/logs/`), grouped by domain (rag, memory, backend, prompt, headless, attach, tools, tool_use, security, …) with a colour dot per domain. Collapsed by default. Most domains only fill while debug logging is enabled (on by default; no UI switch - opt out via `debug_logs_enabled` in `~/.vaf/config.json`); the **security** domain (blocked access attempts, failed logins, pairing changes) is always written, independent of that setting, and so is the `REJECT` line of the messenger `*_inbound` domains (a sender the agent refused to answer). There is deliberately no switch in Settings: the setting is a config-only opt-out, and the Logs page's empty states name the config key directly, so a config with a legacy `false` is not a dead end (a live incident on a macOS install once forced the switch into the UI because the empty states pointed at a switch that did not exist).

**Whose activity is shown:** beside the date picker (Timeline and Tool Use only) sits a user picker, which appears once the machine has more than one account. Picking a name reloads both views for that person alone. The client sends a USERNAME, never a scope id - the users endpoint deliberately does not hand scope ids to a browser, so `GET /api/logs/timeline/events?user=<name>` resolves the name against the auth DB itself, and a name that resolves to nobody yields an empty list rather than everything. Two things stay deliberately unfiltered: `chain_ok` and `total_raw` keep describing the whole day's file, because the audit badge must not claim a verification it only ran over a selection, and the response carries `unattributed`, the number of the day's entries that carry no user at all. Tool Use prints that number under a filter, because entries written before identities were stamped, and background work that belongs to no user, are invisible under a filter and would otherwise read as "this person did nothing". The other views are unaffected: log FILES are one process-global directory (there is no per-user log file to show), and the Activity feed is the caller's own.

**Security notification badges:** for admins the frontend polls `GET /api/security/alert-count` once a minute; a red dot appears on the sidebar **Logs** button while the newest security event is newer than the last-seen marker (`localStorage` key `vaf_logs_seen_ts`; the same dot also lights when the hash chain reports tampering). Inside the window, the **Log Files** section header shows a pulsing red count under the same unread gate, and expanding it while unread jumps straight to the security log. Opening the security log marks everything up to the newest event as seen and clears both badges - the marker is unread-based, not a permanent counter.

#### Overview view

The Overview is an antivirus-style protection dashboard summarising VAF's security posture for admins:

- **Hero panel** - a large shield showing the overall status as a worst-of roll-up over all modules: `critical` (red; tampered hash chain, a quarantined or high-risk skill) > `attention` (amber; e.g. Docker down so execution is blocked, memory DB down, exposed container ports, a channel open to new senders, a medium-risk skill, a security refusal overridden today, a skill re-scan alert today) > `ok` (green), with a grey no-data floor so absent data never reads as safe. The headline names the actual reasons, not just the colour. Below it, **today's blocked count is a clickable badge** opening the unfiltered event list for the day; it is amber when an override or a re-scan alert is among them and otherwise carries the hero's own colour. The badge exists because the roll-up reads module *states*: until it was added the shield could print "no anomalies" while a stopped HIGH skill install and an admin override sat as two numbers in the Skills panel. A block stays a plain count (the guard working, like the firewall row that stays green while reporting deflections); an override and an alert are what raise the shield.
- **Module status list** - one row per protection module (audit chain, sandbox, firewall/LAN incl. Docker isolation, user isolation, channels, phishing shield, guardrails) with a traffic-light dot and short status. Clicking a row opens a detail popup; the firewall popup lazily fetches its own module's events from `GET /api/security/events?module=firewall`, the shield badge's popup the unfiltered day.
- **Audit chain panel** - live view of the selected day's hash chain (verified/tampered, event count, last event, tail hashes) with a date selector; while today is selected the chain refreshes every 5 s. The selection follows the calendar: after midnight it advances to the new day as soon as it has events, unless the admin explicitly pinned an older day (picking the current day again re-enables following). All date math uses LOCAL time - the backend names timeline files by the server's local day, and the earlier UTC comparison kept showing yesterday as "Today" until 02:00 CEST.
- **Skills panel** - a donut of installed skills by scan level (clean/low/medium/high) plus today's blocked installs, admin overrides, and re-scan alerts. These three counters stay here rather than moving to the hero badge because they are skill-specific by construction - all six emit sites are skill operations - while the badge counts every kind of blocked attempt. Clicking a skill opens its scan detail (`GET /api/security/skills/{id}/scan`) with resolution actions: **delete** and **isolate** are plain admin actions, while **acknowledge** (medium finding) and **restore** (quarantined skill) additionally require the admin's TOTP code, so a stolen admin session alone cannot silence a warning.
- **Background agent** - per-user thinking-mode status (admin view across scopes) from `GET /api/thinking/status`.
- **Recent supervised activity** - the newest supervised actions of the selected day, derived frontend-side from the already-loaded audit-chain events (no extra request) and attributed per user via the isolation scope map.
- **Supervised units** - currently running sub-agent units from `GET /api/supervisor/status`, with per-user attribution and a stale marker.

Module data comes from the admin-only `GET /api/security/overview` aggregator plus the reused `GET /api/thinking/status`, `GET /api/supervisor/status`, `GET /api/memory/health`, and `GET /api/mail/messages` endpoints, refreshed every 30 s while the Overview is open. Fetch failures (non-admin 403, backend down) leave the affected rows grey (not measured), never green. The backend design (module collectors, event-log contract, skill lifecycle) is documented in [Security Dashboard](../security/SECURITY_DASHBOARD.md).

#### Timeline view

The Timeline is a **horizontal scrubber** modelled after video-editing software. It is split into two vertical sections:

```
┌────────────────────────────────────────────────────────────────────────┐
│  [2/5  Activity panel]  │  [3/5  ReactFlow canvas]                    │
├─────────────────────────┴────────────────────────────────────────────── │
│  [Lane labels]  ████████  ███  ██████████  ████   (timeline bars)      │
│                 ←── older                      newer ──→               │
└────────────────────────────────────────────────────────────────────────┘
```

**Bottom row - timeline bars** (left-to-right = time, lanes = tool category):
- Each bar represents one completed tool call; width = duration.
- Colour = category: blue (web/search), green (files), purple (memory), orange (code/bash), pink (messaging), indigo (sub-agents), teal (tool learning - Whare Wananga training runs).
- **Ruler** at the top of the bar area shows time ticks; a **red "now" line** marks the live position (today only).
- **Mouse wheel** scrolls horizontally. **Ctrl + scroll** zooms in/out. `+`/`−` buttons in the top-right corner also zoom.
- Timeline is anchored to the bottom; lanes grow upward as more categories appear.

**Cursor (playhead):**
- Click anywhere on the bar area to place a **thick black cursor line** with a time badge in the ruler. This marks the inspection point.
- The dashed line follows the mouse as a hover indicator. The red line = live "now".
- Clicking the same position again removes the cursor.
- **`▶ live`** button (appears when scrolled away from the right edge) jumps the cursor to the current time and re-enables auto-scroll.

**Top-left - Activity panel (2/5 width):**
- Empty when no cursor is set ("Click on the timeline to inspect that moment").
- When a cursor is placed, shows all events whose bars are **touched by the cursor line** (start ≤ cursor ≤ start+duration). Point events use ±15 s tolerance.
- Each row: coloured left stripe, tool name, duration, status, args preview (`→`), result preview (`←`).
- **Live mode** (Live toggle active): panel refreshes every 3 s to show what the agent is doing right now.

**Top-right - ReactFlow canvas (3/5 width):**
- Populated when cursor is placed; empty otherwise.
- Shows the same events as the Activity panel as **ProcessNodes**: animated cards with tool name, duration bar, status icon, args snippet. Running nodes pulse.
- Layout: events sorted chronologically left→right, one row per lane, minimum 16 px gap - no overlaps.
- Click a node to **select** it (coloured glow ring); click empty canvas space to deselect.
- **Node detail window** (window-in-window in the Activity panel): clicking a node opens a floating panel over the Activity panel showing full event details and **real log lines** fetched from the server (see Log Context API below). Close with the red ✕ button.

A **date selector** in the header lets you switch between days. A **hash-chain integrity badge** has three states: red shield = tampered/deleted event, green shield = chain verified **and at least one event exists**, neutral gray shield ("No data yet") = no events for the day. The gray state exists because the API reports `chain_ok: true` for a missing or empty timeline file (an empty chain is vacuously intact), so a green "intact" claim with zero events would be misleading - the same honesty floor the Overview hero applies with its no-data state.

**Live toggle** auto-refreshes the timeline events every 5 s and enables the live cursor mode. The manual Refresh button also applies.

#### Hash-chain tamper detection

Every timeline event is written to `timeline_YYYY-MM-DD.jsonl` by `log_timeline_event()` in `vaf/core/log_helper.py`. Each event object includes:

```
{
  "ts":        "2026-05-28T14:23:01.123",
  "type":      "tool_start" | "tool_end" | "subagent_start",
  "tool":      "<name>",
  "call_id":   "<uuid>",
  "args":      "<preview>",          // tool_start only
  "status":    "ok" | "error",       // tool_end only
  "duration_s": 1.23,                // tool_end only
  "result":    "<preview>",          // tool_end only
  "prev_hash": "<sha256 of previous event>",
  "hash":      "<sha256 of this event>"
}
```

The hash is SHA-256 of the canonical JSON of the event (all fields except `hash` itself, keys sorted). `prev_hash` for the first event of the day is the fixed chain seed (`TIMELINE_CHAIN_SEED` in `vaf/core/log_helper.py`; files written by builds before the versioned seed start with bare `"GENESIS"` and still verify). This forms a forward-linked chain: deleting or modifying any event breaks all subsequent hashes, which the API detects and surfaces as `chain_ok: false`.

#### API endpoints

All timeline, log, and security endpoints require the `admin` role:

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/api/logs` | List all `.log` files with metadata |
| `GET` | `/api/logs/{filename}?tail=500` | Last N lines of a log file |
| `GET` | `/api/logs/timeline/dates` | Dates for which JSONL files exist |
| `GET` | `/api/logs/timeline/events?date=YYYY-MM-DD&merge=true` | Merged timeline events + `chain_ok` |
| `GET` | `/api/logs/timeline/context` | Event-specific log lines (see below) |
| `GET` | `/api/security/overview` | Aggregated protection-module status (sandbox, firewall, isolation, channels, guardrails, skills) |
| `GET` | `/api/security/alert-count` | Today's security-event count + newest timestamp (sidebar dot poll) |
| `GET` | `/api/security/events?date=YYYY-MM-DD&limit=100[&module=firewall]` | Structured security events for a day; `module=firewall` narrows to the firewall counter's kinds |
| `GET` | `/api/security/skills/{id}/scan` | Live re-scan detail for one skill |
| `POST` | `/api/security/skills/{id}/delete`, `.../isolate` | Skill resolution (plain admin action) |
| `POST` | `/api/security/skills/{id}/acknowledge`, `.../restore` | Skill resolution (admin plus TOTP `code` in the body) |

The security lane is gated via `require_admin` (`vaf/api/security_routes.py`). The Overview additionally reuses the existing `/api/thinking/status`, `/api/supervisor/status`, `/api/memory/health`, and `/api/mail/messages` endpoints rather than duplicating their logic.

The `merge=true` parameter (default) pairs `tool_start` + `tool_end` events by `call_id` into a single merged record. Still-running tools (no matching `tool_end`) appear with `status: "running"`.

**Log Context API** (`GET /api/logs/timeline/context`) returns log entries specific to the clicked event rather than all lines in a time window:

| Query param | Description |
|-------------|-------------|
| `ts` | ISO timestamp of the event (required) |
| `type` | Event type: `thinking_run`, `tool_end`, `tool_start`, … |
| `run_id` | For `thinking_run`: extracts the full multi-line block from `vaf_think_*.log` |
| `call_id` | For tool events: matched against the JSONL timeline entry |
| `tool` | Tool name: filters `tool_use_*.log` lines to this tool. `multi_tool_use.parallel` matches nothing - the wrapper returns before the funnel, so only its inner tool calls are logged |
| `session` | Session ID for additional filtering |
| `window_s` | Time window in seconds (default 30, max 120) |

Response always includes the matching JSONL entry (full call_id/session/scope/duration/result context). For `thinking_run` + `run_id`, the full conversation block (user, assistant, tool turns) is returned. Files larger than 2 MB are skipped.

Path-traversal is prevented on all file endpoints: the resolved path is checked to be a direct child of the log directory (no symlink escape).

#### Log gating

All debug log functions in `vaf/core/log_helper.py` (`append_domain_log`, `append_domain_log_always`, `log_attachment`, `log_thinking_run`, `log_telegram_reply`, `log_discord_reply`, `log_whatsapp_*`, `log_timeline_event`) respect the `debug_logs_enabled` setting - no files are written when it is off. The security event log (`vaf/core/security_events.py`, the `security` domain in the file rail) is deliberately exempt: rejected access attempts are audit signal, not debug noise, and are written regardless of that setting. So is one line of the messenger channels' `*_inbound` lanes: the `REJECT` line for a sender the agent refused to answer (`log_channel_inbound(..., always=True)`, one per sender and throttle window), because the sender gets no reply and that line is the only trace of the attempt; it is a channel log, not a security event.

#### Terminal log viewer

Selecting a domain under **Log Files** opens a **terminal-style viewer** (dark `#0d1117` background, monospace font, blue timestamps, line numbers). Controls:
- **Live toggle** - auto-refreshes every 5 s.
- **Refresh button** - manual reload.
- **Filter input** - client-side line filter with match highlighting.
- **Auto-scroll checkbox** - keeps the view pinned to the bottom.

The viewer shows the last 500 lines of the selected file. The header shows the filename and, when truncated, how many lines are shown vs. total.

### 7. Code Viewer

The Code Viewer is a Monaco-based (VS Code engine) code editor in the right panel. It opens automatically when the agent creates a code file (`.py`, `.js`, `.ts`, `.html`, `.css`, etc.) or when you drag a code file into the chat.

**Features:** Syntax highlighting for 40+ languages, live refresh every 2 s while the agent is generating (shown by a pulsing **LIVE** badge), in-browser editing with undo and redo (Ctrl+Z and Ctrl+Y or Ctrl+Shift+Z inside the editor, or the two arrow buttons in the header, which trigger Monaco's own history and are greyed out when it has nothing to take back; they are hidden while a Markdown file shows its rendered preview, because no editor is mounted then), and save back to disk via `POST /api/file/save` (Ctrl+S supported). The header shows the detected language, the file name and the save state. The footer shows the full file path, the last-updated time and the unsaved-changes indicator. On a phone the viewer opens in the dock's full-screen sheet; its header makes room for the sheet's back button and shows the buttons as icons, and the custom tool editor puts its Visibility panel under the code (see "The code viewer and the custom tool editor" in [MOBILE_UI.md](MOBILE_UI.md)). The custom tool editor in the Tools panel is the same Monaco editor and carries the same two buttons above its code area.

**Offline:** Monaco, its languages and its five workers (editor, JSON, CSS, HTML, TypeScript) are part of the web build, and VAF serves them from its own `/_next/static`. The editor therefore opens no connection to the internet and runs the version in `web/package-lock.json`, in the Code Viewer, the HTML Viewer's source mode and the custom tool editor alike. (The HTML Viewer's preview is another matter: the page shown there can still load what it links to.) The first time an editor opens in a browser, it downloads Monaco from the VAF server, a few MB and more for a JavaScript or TypeScript file, and the editor's box says "Loading…" until it is there; later opens load from the browser's cache. If the editor's own download breaks off, the box says the editor could not be loaded and asks for a reload, and the rest of the page stays: Next's dynamic import (React.lazy) keeps that answer for the life of the page. A language worker that fails to download is different: the editor still opens, highlights and edits, without that language's error marks and suggestions, and the browser console shows the failed worker. For the TypeScript worker, the largest, this was measured: the marks of the file that was open stay missing until the page is reloaded. JavaScript runs in a worker of its own, which Monaco starts when the first JavaScript file opens, so a JavaScript editor opened later can still get its marks. Monaco carries its own copies of DOMPurify and marked inside its build and runs those; the `dompurify` override in `web/package.json` does not reach them, so they change only with a monaco-editor update. Their versions are pinned in `tests/test_dependency_manifests_in_sync.py`, which fails on such an update until the copies are checked again. In the code, `web/components/MonacoEditorRuntime.tsx` hands the installed `monaco-editor` to the loader (`loader.config({ monaco })`), every view imports the editor through `web/components/MonacoEditor.tsx`, whose dynamic import keeps Monaco out of a page's first load, and `tests/test_monaco_served_locally.py` pins both. The loader's built-in CDN address remains in the bundle, unused.

**Agent context:** While the Code Viewer is open, the full file content (up to 30 000 chars) is sent with every chat message via `codeViewerFile`. The backend stores it in `session.runtime_state["code_viewer_file"]` and the headless runner injects it into `effective_input` as a numbered-line block (`--- CURRENTLY OPEN IN CODE VIEWER: <name> ---`) before calling the agent. This means the file content is never stored in the message history (avoiding raw-text bleed into the chat UI on reload). Content comes from the already-loaded viewer state, so it works for both server-path files and browser-dragged files. A small chip (filename + line count) appears on the sent user message to indicate which file was attached.

**File routing:** `.html`/`.htm` files created by the agent open in the **HTML Viewer** (see §7a below). Excel workbooks (`.xlsx`, `.xlsm`) the agent writes open in the **Spreadsheet Viewer** (§7b) from their chip, and in the **Spreadsheet Editor** (§7c) when the agent opens them in the editor or the person clicks Edit. Other code files open in the Code Viewer. Documents open in the Document Editor. **Image files** (`png/jpg/jpeg/gif/webp/svg/bmp/ico`) open in the dedicated **Image Viewer** (`web/components/ImageViewer.tsx`, green chip) - a single-image panel with the same docked-window geometry as the Document Viewer. Images are **not** synced as sidebar documents and are skipped by the attachment RAG indexer (`vaf/memory/attachment_rag.py`), so opening an image never tries to text-index it as a document.

**Markdown preview:** a `.md`/`.mdx` file shows its rendered preview first. A picture in it shows only when it is a file on this VAF (`/api/file`, or a sandbox or host path, which goes there); a picture from anywhere else shows as a link with a picture icon (see Images in Markdown under Security).

**A question with options (`AskChoices`):** when the agent asks with `ask_user` in a chat, its turn ends at the question (vaf/tools/ask_user.py, [AGENT_LOOP.md](../agents/AGENT_LOOP.md)). The turn's answer is the question followed by the options as a numbered list, which every surface without buttons shows as it is; the chat cuts that list off where the tool put it (whole lines, right after its own question, so an option's words inside a sentence stay) and draws the options as buttons under the answer (`web/components/chat/AskChoices.tsx`, the contract in `askContract.ts`: the tool result's `ASKED THE USER.` line and its JSON, pinned against the Python side by `tests/test_ask_user_chat.py`). A click sends the option as the person's next message, exactly as if typed, with the hint "pick an answer or type your own" under the buttons. Once the chat has a reply after that turn, the buttons stay as the record: the picked option dark with a check, the others dimmed; an answer in the person's own words dims them all. Both halves come from the history, so a reload shows the same.

**Image Viewer - vision description & agent context:** when an image is opened, it is described once by the vision model via `POST /api/image/describe` (cached per session in `runtime_state["image_descriptions"]`; reuses a chat-uploaded image's existing `base_description` when present). The chat-upload base-description path and this endpoint share a process-wide, image-keyed memo (`vaf/core/vision_infer.py` → `describe_image_cached`, per-key locked), so the same image is never described - or billed - twice, even when the viewer is opened mid-turn. The describe endpoint enforces the same per-user session-ownership check as the other session endpoints (fail-closed), and reads the picture for the caller's account, up to 25 MB; a larger one gets no description. The description is shown in the viewer as selectable/searchable text, and - **while the viewer stays open** - the frontend sends it as `imageViewerContext` with every chat message; the backend stores it in `runtime_state["image_viewer_context"]` and `headless_runner.py` injects a `--- CURRENTLY OPEN IN IMAGE VIEWER: <name> (vision description) ---` block into that turn's input, then clears it (same per-turn lifecycle as the Code Viewer's `codeViewerFile`). So the agent reasons over the image the user is looking at, and can still call `analyze_image` for finer detail. The image bytes themselves never enter the main model's context.

**Image Viewer - mark a region & ask:** a highlighter toggle in the viewer lets the user drag a **yellow rectangle** over part of the image. On release the frontend burns the rectangle into a full-res copy and also produces a zoomed crop of the region (both via `<canvas>`, same-origin so untainted). While a marking is set, an "Markierung aktiv" chip appears above the input and the next chat message carries `markedRegion: {name, annotated, crop}`. The backend (`web_server.py` chat handler) runs vision **once** on the annotated image + crop with the user's question (offloaded via `asyncio.to_thread`), stores the focused answer in `runtime_state["marked_region_answer"]`, and `headless_runner.py` injects a `--- MARKED REGION … ---` block into that turn, then clears it. The marking is **one-shot** (auto-cleared after the question) so an idle marking never re-bills a vision call - re-draw to ask again. Coordinates are never sent; the yellow box is burned into the image because vision models read "what's in the yellow box" far more reliably than pixel coordinates.

**Learning a document from the viewer.** Every document row carries a learn
button (graduation-cap icon, next to the delete button, in the viewer's
document list). It is disabled until the attachment indexing reports ready
(`attachment_indexed`); the click is the confirmation and sends
`learn_document_start {sessionId, name, id}` (two attachments can have one name). The server resolves the PERSISTED
file itself (a client-supplied path is never trusted: the document must carry a
real path inside the session's attachments directory, to a file the account may
read; the answer is `no_persisted_file` otherwise), gates on session
ownership and on the account's permission for the `learn_document` tool, refuses a second concurrent learn per session, and spawns the same
batched `learn_agent` job the `learn_document` tool uses. Progress renders as
the learning banner ("batch N of M" with a determinate bar and a Cancel that
sends `learn_document_cancel {taskId}`); the button shows a spinner while
learning and a checkmark when done, and `GET /api/memory/learn-status/{doc_tag}`
serves the coverage (learned/partial, pages) across reloads. The completion
message with the full numbers arrives as a chat message.

**Maintenance banner.** Machine-level maintenance jobs (the memory re-embed
migration after an embedding-model change; generic by `kind` for later jobs)
render in the same banner family above the composer: a title, a `done/total`
count and a determinate bar, driven by `maintenance_progress` frames (see
[WEBUI_WEBSOCKET_FLOW.md](WEBUI_WEBSOCKET_FLOW.md)). There is no Cancel: the
job is resumable and finishing it is the safe state. The banner is shown to
every connected client - the job is machine-wide and memory search quality is
affected for everyone until it completes. A client connecting mid-job requests
the current snapshot with `get_maintenance_status` on socket open. On
completion the banner shows a success state and clears itself; on failure it
stays visible longer and points at the log. Only clients connected at the end see
that closing state: one connecting after it gets "no job" and shows nothing.

### 7a. HTML Viewer

A dedicated viewer for HTML files (reports, generated web pages). Opens automatically when the agent creates a `.html` or `.htm` file - shown as an **orange chip** in the chat (distinct from violet code chips and blue download chips).

**Which message a chip belongs to.** Every file chip is bound by the `turnId` its
`file_created` event carries (see [WEBUI_WEBSOCKET_FLOW.md](WEBUI_WEBSOCKET_FLOW.md)),
never by arrival order. A file is announced from inside a tool call, so the answer it
belongs to usually does not exist yet; the chip waits in `createdFiles` until the
assistant bubble with that id appears, and is placed at the latest when the turn
completes. A grouped agentic turn renders one bubble but owns several assistant
messages, so the chips of the WHOLE turn are collected for it - a chip bound to the
turn's final answer would otherwise never be drawn. Chips are stored with the chat:
the announcement records each file on the session (`runtime_state["created_files"]`,
with its `turnId`, `purpose` and `toolId`, from the path as written; for a sub-agent the
server writes the record its child relays; a chip shown live whose path holds a typed
password carries the masked path and opens after a reload), the stored answer carries its
turn id, and
the transcript puts each file on the last answer of its turn (`files` in
`history_update`), so chips survive a chat switch and a reload. Files of a turn that a
regenerate discarded are not shown, and files announced before this was stored are not
backfilled.
A check picture (`purpose: "check"`) is not drawn as a chip at all; it shows in its step
or in the turn's screenshot strip (see Working screenshots under the Actions Timeline), and
the strip shares the chips' lifetime.

**Features:**
- **Preview mode** (default): native iframe render with `allow-scripts allow-forms` - JavaScript-heavy reports (Chart.js, D3, etc.) work correctly. Deliberately WITHOUT `allow-same-origin`: the file can come from anywhere (a downloaded page, a room upload, something the model wrote), and together with `allow-scripts` that flag made it the app - measured in Chromium, a framed page read the parent's `vaf_token` from localStorage (the web UI keeps no token there any more, but the same page could read everything else the app stores). Without it the page runs under an opaque origin: its scripts still run, the parent, its storage and cookies do not answer, and a request it sends to `/api` with an `Origin` header (a fetch, a form) carries `Origin: null`, which the origin guard refuses (its other requests are judged like any foreign page's) ([NETWORK_FEATURES.md](../setup/NETWORK_FEATURES.md#origin-guard-every-mode)). A page that needs localStorage or cookies of its own does not work in the viewer. Pinned by `tests/test_web_untrusted_html_frames.py`, which refuses the two flags together in any frame of the web UI.
- **Source mode**: Monaco editor (read-only, HTML syntax highlighting) - toggle with the `Preview / Source` buttons in the header.
- **Download button**: saves the file locally as `text/html`.
- Loads file content via `/api/file?path=…` if only a path is given (no pre-loaded content).

### 7b. Spreadsheet Viewer

An Excel workbook (`.xlsx`, `.xlsm`) shows the way Excel shows it in the right-hand panel next
to the chat, and **Edit** opens it in the Spreadsheet Editor (section 7c) (`web/components/SpreadsheetViewer.tsx`; the model, the route and the
CSS mapping are in [EXCEL_WORKBOOK.md](../documents/EXCEL_WORKBOOK.md#the-viewer-in-the-web-ui)).

**Where it opens.**
- A workbook the agent writes gets a **green chip** in the chat. A click opens the viewer; the
  arrow beside the name downloads the file at once, as every binary chip does.
- The agent's `document_editor` tool on a workbook (`document_ready`) opens the Spreadsheet
  Editor (section 7c). The tool says so in its result ("... in the spreadsheet editor, where the
  user edits its cells").
- A workbook attached with the paperclip (`.xlsx` and `.xlsm`), opened from the workspace
  window or pushed by the `document_viewer` tool shows the same grid inside the Document
  Viewer (see Attached workbooks under section 8), using the panel's whole width and height. A file the viewer may not read (the tool
  can push one from outside the served folders, see Security) or one that is gone shows its
  text there, as before.
- The workbook belongs to the chat it was opened in: switching chats or starting a new one
  closes it.
- The dock shows one viewer at a time, in the order image, HTML, code, spreadsheet, Document
  Viewer, Document Editor, agent window: a newer image, HTML or code view wins and closing it
  shows the workbook again; new attachments put the Document Viewer in front.

**What it shows.**
- A dark header like the HTML Viewer's: the file name, an `XLSX` or `XLSM` badge, **Edit**
  (opens the Spreadsheet Editor, section 7c), **Download** (the page's one binary download lane:
  the desktop window's Save dialog, otherwise the browser's download), **Full screen** and
  **Close**. Inside the Document Viewer the toolbar carries **Edit** too.
- The formula bar: the selected cell's reference and its formula, or its value as Excel shows
  it there, with the interface language's decimal separator and no grouping (`1798.25`, in
  German `1798,25`, for a cell that reads `1,798.25 €`), a date as the language's short date
  (`3/1/2026`, in German `01.03.2026`). It is the text the editor starts an edit with
  (`barText` in `web/lib/workbookEdit.ts`). A page opens with its first cell selected, as
  Excel opens on A1.
- The grid: column letters and row numbers, column widths and row heights from the file,
  fills, fonts, borders, alignment, merged cells, frozen rows and columns that stay put while
  the grid scrolls (as many as fit in a third of the grid's height and half of its width;
  the rest of a larger freeze scrolls, so no cell is out of reach), gridlines (or none when
  the sheet hides them), numbers too wide for their column as `####`. The grid fills its box
  as a spreadsheet program fills its window: below the last row of a sheet's last page and
  right of its last column (when every used column is shown) empty rows and columns are drawn
  while a whole one still fits the panel, in the sheet's default sizes (at most 200 rows
  more), so a sheet that fits shows no scrollbar; the fixed minimum of 40 rows and 12 columns
  is drawn only before the panel is measured. It lays itself out again when the panel is
  resized. A click selects a cell, the arrow keys move the selection (the grid names
  the active cell to a screen reader, `aria-activedescendant`), and a web or mail link in a
  cell opens in a new tab. Inside the Document Viewer (and its full screen), **Add to chat**
  puts the selected cell into the chat as a chip, named as Excel names a cell of another
  workbook so two attachments stay apart (`'[cash-book.xlsx]Overview 2026'!B5: 1,798.25 €`,
  with its formula), as selecting text did in the old preview. At most 2,000 characters of
  the cell go along, then `…`: a cell holds up to 32,767 and the chip shows 30, and text from
  the file the reader never saw must not reach the model whole under one click. The sheet name
  is cut at 100 characters and the file name at 255 the same way, each by whole characters (a
  cut inside an emoji would make the chat's request fail), and the button says "Added" for a
  moment, also to a screen reader, since in full screen the chip is behind the dialog. A switch to
  another sheet or page keeps the selection until the new one arrives (a failed switch keeps
  it); a reload keeps the selected cell while it is still drawn, or the merge now holding it.
- Below the grid, when it applies: the paging line ("Rows 251 to 500 of 20,000", Previous,
  Next) and one note per thing the viewer does not draw (charts, pictures, shapes, macros,
  conditional formatting and the rest).
- **Calculated values.** A workbook a script or another program wrote often holds its
  formulas without a saved result, so its sums and totals would show empty. The grid shows at
  once with what the file holds; when such formulas are on the page, the line "Calculating the
  formulas..." with a spinner appears, and a moment later the amounts fill in (VAF calculates
  them with LibreOffice once per file, in memory, and never writes them into the file). Then
  the line says "VAF calculated the formulas without a saved result, with LibreOffice; Excel
  can show different values in rare cases", with a sentence more when some stay empty (a
  formula that refers to another workbook, a pivot table, or reads, fetches or runs
  something). Other pages and sheets of the same file show the values at once. When VAF cannot
  calculate here (calculation switched off, no LibreOffice, the server busy, the workbook too
  large or too complex), the line says why and that Excel or LibreOffice shows the values when
  the file is opened; busy and too little time offer **Try again**. A download is always the
  file as it is.
- The sheet tabs at the bottom: the visible sheets, the active one white with green text, a
  sheet's own tab colour as a strip. A hidden sheet gets no tab. A click lights its tab at
  once and opens the sheet at its top left; a sheet or page that fails to load leaves the last
  one on screen with the reason and **Try again**.

**Numbers in your language.** The viewer sends the interface language with every request, and
the server renders numbers and dates in it (`1.798,25 €` in German); a language named in the
number format itself wins.

**When the agent changes the workbook** (`file_created` for the path on screen), the viewer
loads it again.

**Full screen** puts the same viewer over the whole window as a modal dialog: focus moves into
it and Tab stays inside (the shared dialog focus, see Dialog focus under UI Components; the
grid itself does not take Tab, and the cell editor's Tab still commits and moves once); Escape
or the button leaves it (the shared Escape ladder, level 60) and gives focus back to the
button. Below `lg` the button is hidden: the panel is already a full-screen sheet there (see
[MOBILE_UI.md](MOBILE_UI.md)).

**Errors** are worded by the route's code in the interface language: the reader is busy or
cannot start, Excel support is not installed, not a valid Excel file, an Excel 97-2003 file,
password-protected, too large, the sheet is gone, no access, not found. Try again and Download
stay offered.

**Theme.** The formula bar, the grid and the tabs are paper (`vaf-doc-paper`) and stay light in
dark mode; the cell colours are the file's own. The loading and error states are the app's
own text and follow the theme. The header is dark in both themes, like the HTML Viewer's.

### 7c. Spreadsheet Editor

The Spreadsheet Editor (`web/components/SpreadsheetEditor.tsx`, its pure half
`web/lib/workbookEdit.ts`) is the viewer's grid with cells to type into. It saves through
`POST /api/file/save-xlsx`, which applies the cell edits to the file with `vaf.edit_workbook`:
every format, formula, merged cell and sheet name the edits do not touch stays, and the
formulas are calculated again ([EXCEL_WORKBOOK.md](../documents/EXCEL_WORKBOOK.md#the-grid-editor-in-the-web-ui)).

**Where it opens.** **Edit** in the viewer's header (a workbook chip), **Edit** on an attached
workbook in the Document Viewer, and the agent's `document_editor` tool (`document_ready`). It
is the Document Editor of the chat (`DocumentEditor` hands a workbook to it), so its unsaved
cells survive a chat switch like any other draft, and the agent opening another file while
cells are unsaved waits behind **Keep mine** / **Discard and open**. Opening it closes the
viewer and the Document Viewer, which would draw above it in the dock; the agent's open also
closes the image, HTML and code views, except a code view with unsaved text, which stays in
front until it is closed (closing it would drop the text: the Code Viewer holds it only while
it is open, and says whether it has any through `onDirtyChange`).

**Typing, as in Excel.**
- A click selects a cell; a double click, **F2**, or a click or tap on the selected cell edits
  it with its text; a typed character starts an edit with just that character. The input lies
  over the cell in the cell's font. A merged cell edits its top-left cell.
- **Enter** and **Shift+Enter** commit and move down or up; while a cell is typed into, **Tab**
  and **Shift+Tab** commit and move right or left. On a grid with nothing typed into, Tab is not
  taken: it leaves the grid, so a keyboard reaches the paging line and the sheet tabs. The
  arrow keys move the caret while editing and the selection otherwise. **Alt+Enter** puts a
  line break into the text, as in Excel; a cell's existing line breaks survive an edit.
  **Escape** cancels (one layer above full screen on the shared Escape ladder, level 61).
  Leaving the cell, or clicking another one, commits. **Delete** and **Backspace** empty the
  selected cell and keep its format.
- A merged cell is edited at its top-left cell, also when a freeze splits it into two drawn
  pieces, and a step with the keys leaves the whole merge. A piece of a merge that starts on
  an earlier page is not edited there.
- What is typed is never dropped: when the page changes while a cell is typed into (another
  page, the reload after a save, a resize that moves the freeze edge), the input stays open
  while its cell is still drawn and still writes the same cell (`editSurvives` in
  `workbookGrid.ts`); otherwise the text is committed to its own cell.
- The formula bar is an input for the selected cell: typing there edits it. It is one line
  high: a cell with line breaks shows its first line there, and all of them in the cell's own
  input.
- An input method's Enter (Chinese, Japanese, Korean) confirms its conversion and never
  commits the cell, Safari's included, whose confirming keydown says so only by `keyCode` 229.
- Numbers and short dates follow the interface language (`1.798,25` and `1.3.2026` in German,
  `1,798.25` and `3/1/2026` in English); `TRUE` and `FALSE`; a formula starts with `=` and is
  written as the file stores it (`=SUM(B2:B4)`); a leading `'` keeps the rest as text
  (`'00123`). A percent or currency sign stays text; a time is typed as an ISO date-time
  (`2026-03-01T14:30`).
- A changed cell shows what was typed, placed as Excel places it, with a small green corner
  mark (read to a screen reader as "Changed, not saved yet"), until the save loads the file's
  own display; a merge split at the frozen columns shows it across all its pieces, with the
  mark on the first. The header shows **Unsaved changes**.
- **Undo** and **Redo** (Ctrl/Cmd+Z, Ctrl+Y, Cmd+Shift+Z) step through the changes since the
  last save; each save starts a new history. Typing a cell's own value back takes it out of the
  changes.
- At most 200 rows can change between two saves (one operation per row); the 201st is refused
  with a notice and the typed text stays in the cell.

**Saving.** **Save** (Ctrl/Cmd+S, also while a cell is typed into, the first change of a clean
workbook included) sends the changed cells with the revision they were made on. After the save
the sheet loads again from the file, with the values calculated, and a line says "Saved." and
what came of the formulas: how many were calculated, the formulas that show an error with
their cells, or that they were not calculated here, why, and what to do next and who does it
(the next save calculates again, and Excel calculates when it opens the file; install
LibreOffice or start VAF's Docker services, for whoever runs VAF; the `workbook_recalc`
setting in VAF's configuration), each reason code of `vaf.RECALC_REASON_CODES` in the reader's
language. The save stands in every case; a calculation that did not happen is a notice, not a
failed save. There is no button that only calculates: a save with no changed cell has nothing
to send (`edit_workbook` takes 1 to 200 operations), the saved file asks Excel and LibreOffice
to calculate when they open it, and the next save with a change calculates again. A
calculate-only save would be a write of a file nobody changed, through
`vaf.recalculate_workbook`; nothing has asked for it yet.
- **The file changed meanwhile** (the agent, another tab): the save is refused before anything
  runs, and the banner offers **Reload** (drop the changed cells), **Keep mine as a copy** and
  **Overwrite**. Both of the last two apply the changed cells to the file as it is now: the
  person's cells win, every other change in the file stays, because the draft is a list of cell
  edits, not a whole file. **Overwrite** writes the result into the file, **Keep mine as a
  copy** into a copy beside it, and the file stays as it is. The banner says so in a second
  line, which quotes the two buttons as they read in each language (a guard test compares
  them). **Keep mine as a copy** ends with one line, "Saved as … ; … stays as it was."
- **The agent changes the workbook** while cells are unsaved (`file_created` for that path): the
  banner says so (**Reload** / **Keep mine**); without unsaved cells the editor loads it again.
- **A save that would lose something** the editor cannot write (shapes, slicers, threaded
  comments) goes to `<name> (bearbeitet).xlsx` beside the file; the editor works on in the copy
  and its banner names what the original kept.
- **An attached workbook** is never written: its first save makes `<name> (bearbeitet).xlsx` in
  the chat, which appears as a chip, and the editor works on in it with one line: "Saved as …
  in this chat; the attached … stays unchanged." The agent's `edit_spreadsheet` makes the same
  copy for the same attachment.
- **Refusals** say what to do, in the reader's language: a value the editor does not write
  (`=WEBSERVICE(...)`, a formula with `;`, a text over 32,767 characters) names its cell, what
  was refused and what to change there, and selects that cell; no **Save again** is offered
  for it, since the cell must change first. The refusal goes once its row changes (typing,
  Undo, Redo), and a refusal of a row changed while the save was out is not shown at all. The reader is busy, another save of the same
  account is still running, the changes are too large to send at once: the changed cells stay
  with **Save again**.

**What the agent sees.** The saved file (`read_file`), not the unsaved cells: the editor sends no
document text with the chat, so the HTML text tools stay hidden for a workbook.

### 8. Document Editor

The Document Editor is a rich-text editor in the right-hand dock. It supports opening files (HTML, DOCX, etc.), editing, and exporting.

**Editor split:** The Web UI now has two editor paths:

- **Native DOCX editor** for `.docx` files. This path is model-driven and uses a native `DOCX -> NativeDocxDocument -> DOCX` flow instead of the old HTML roundtrip.
- **Legacy HTML editor** for HTML and other non-DOCX editor flows. This path still uses the iframe/contentEditable editor. The frame is sandboxed `allow-same-origin allow-modals`, WITHOUT scripts: the editor drives it entirely from the parent (it writes the document, sets `contentEditable`, runs `execCommand` and `queryCommand*`, attaches its listeners, calls `print()`), and the file inside is from anywhere - with `allow-scripts` an `onerror` attribute or a nested `srcdoc` frame in it ran as the viewer (measured in Chromium; editing, selection, undo and print work the same without it). Two paths that used to parse the file in the app's own document do not any more: the text sent to the agent comes from a `DOMParser` document (inert), and the browser PDF export copies a body cleaned for the app's document (`sanitizeDocumentCopy` in `web/lib/sanitize.ts`: the editor's inline style, which carries alignment and highlights, and images survive; `id`, `class` and `style`/`link` elements do not) into a container with `contain: layout paint`, so a `position: fixed` block from the file cannot draw over the app. That container goes to html2pdf.js as an element, never as an HTML string. Named boundary: html2pdf.js 0.14 carries its own DOMPurify 3.3.1 inside its bundle, which neither the lock nor the `$dompurify` override in `web/package.json` reaches, and that copy only runs on an HTML string handed to `.from()` (or to the `html2pdf(src)` shorthand) or to the bundled jsPDF's `.html()`; it stays unreachable as long as the export passes the cleaned element to `.from()` and calls neither (pinned by `tests/test_web_untrusted_html_frames.py`). The same bundle carries jsPDF 4.0.0, which the lock's `jspdf` does not reach either; the export ends in `.save()`, so the jsPDF paths that carry published advisories are not used (read from the code, not measured in a browser). Both versions are pinned in `tests/test_dependency_manifests_in_sync.py`, which also pins that the export saves and never calls `.output(`. The desktop's offscreen PDF page (`render_pdf` in `vaf/harness/desktop_window.py`) loads the file as a fresh document, so it runs with JavaScript OFF - the print HTML is static markup.

See also: [DOCUMENT_EDITOR_NATIVE_DOCX.md](../documents/DOCUMENT_EDITOR_NATIVE_DOCX.md)

**Layout and behaviour:** The editor keeps an A4 page layout in the right panel (210 x 297 mm sheets, 25 mm padding, automatic block pagination). Per-session state stores the open file plus unsaved editor state. For DOCX files this includes the native document model; for legacy flows it includes HTML/text content. Printing maps one sheet to exactly one page (`@page size: A4; margin: 0` plus a page break per sheet).

**Markdown files:** `.md`/`.mdx`/`.markdown` files (e.g. research and document-agent reports) are rendered to HTML with `marked` (GFM) when loaded, so the editor shows a formatted document instead of raw Markdown source. On save the editor SAYS it sends HTML (`format: "html"`), and only then does `/api/file/save` convert it back to Markdown (`markdownify`). The content used to be sniffed for tags instead, which rewrote a Markdown file saved from the Code Viewer just because it contained a `<table>`; the Code Viewer saves the raw text. The markup is not rewritten for pictures, because a save writes it back into the file; instead the editor's frame carries the Markdown frame policy, so a picture from another server shows as the browser's blocked placeholder with its alt text and is never fetched. Raw inline frames, plugins and head elements are left out of what the editor shows, which the save's conversion back to Markdown drops anyway (see Images in Markdown under Security).

**A save never overwrites silently** (`vaf/core/file_revision.py`, `web/lib/editorFile.ts`). The three load routes (`/api/file`, `/api/file/as-html`, `/api/file/docx-model`) name the file's revision (`X-VAF-Revision`, the SHA-256 of its bytes; `/api/file` leaves it out above 20 MB), and every save names the revision it was edited from (`base_revision`). `/api/file` is answered with `Cache-Control: no-cache`, so a browser asks each time and never shows a changed file from its own cache. A file that changed meanwhile - the agent wrote it, another tab saved it, another program touched it - is not written: the route answers 409 with the current revision, the draft stays, and the banner over the editor offers **Reload** (discard the draft), **Keep mine as a copy** and **Overwrite**. The Code Viewer's live refresh notices such a change under unsaved edits at once. When the agent rewrites a file the editor holds UNSAVED changes to, the draft is kept and the banner says so (**Reload** / **Keep mine**); without unsaved changes the editor simply loads the new file. A save counts as saved only what it carried: text typed while the request was out stays unsaved (all three editors compare what they hold now with what they sent), so an agent rewrite that follows does not replace it. A save keeps the file's mode and is written atomically, into the folder that was checked. Where a folder below `VAF_Projects` is a link, or is replaced during the save, the route answers 409 with a sentence as the detail ("This folder, or one above it, is a link. ..."), which the editors show as it is; the draft stays. A file there that is itself a link to a file in another folder opens, and its save answers 409 with a sentence of its own: open the file it leads to and save that one. A link to a file in the same folder saves.

**A workbook opens in the Spreadsheet Editor** (section 7c). It is saved through its cell edits (`/api/file/save-xlsx`) and keeps everything such a save keeps; the old table view (`/api/file/as-html` for `.xlsx`), which rebuilt a new workbook from text cells, is gone.

**An office file is never overwritten with less than it had.** A deck is written back as the plain text boxes the editor shows. When opening one shows that a save would lose something - shapes, the slide layout, slides past the limit (`_office_loss_report` in `web_server.py`, `X-VAF-Loss`) - the banner says what, and the first save goes to ONE copy beside it, `<name> (bearbeitet).<ext>`. A Word document is not rebuilt: the save changes the edited places in the file that was opened, so page numbers, links, comments, headers, styles and merged cells stay, and it is saved in place without a notice ([DOCUMENT_EDITOR_NATIVE_DOCX.md](../documents/DOCUMENT_EDITOR_NATIVE_DOCX.md#saving-the-opened-file-is-changed-not-rebuilt)). Only when something was deleted that held more than the editor showed, such as a footnote mark or a comment, does that save go to the copy, and the banner then says what the copy no longer has and that the original is unchanged. The same holds when the file named by a save is not the one the model was opened from. **Overwrite** after a conflict writes the document that was opened, with the edits, over what somebody else saved meanwhile; **Keep mine as a copy** keeps both. A save that fails shows the reason as a notice above the editor, which stays as it was, with **Save again** (a 503 because the document reader is busy or cannot start is worded in the interface's language in all three editors, by the code it carries: `saveFailureKey` in `web/lib/workbookEdit.ts`, also section 7c). Any failed save shows that way in every editor, the Code Viewer included. While a notice about the file itself stands (it could not be loaded, it changed on disk, the agent changed it or opened another file), the failed save is said in the same notice, below it and at the same time; that notice's own choices, or Save, are the answer then. A successful load clears it. The editor's error view never reloads the file over unsaved changes: with a draft its button reads **Back to my changes**, a line says the file was not reloaded, and it returns to the draft, whose sheet is written into the new frame. The editor, and with it the agent's view of the document, works on in that copy, which holds nothing the editor cannot write again, so later saves go into it and no second copy appears. Opening a deck again while its copy exists offers **Open copy** (`X-VAF-Edit-Copy`). An existing copy of a Word document is not mentioned on opening, because the document itself is edited and saved as before. A save that would lose something never replaces the copy: the route answers 409 `copy_exists` and nothing is saved. For a Word document the answer names what the save would have lost (`lost`), and the banner says so, that undoing the deletion and saving again saves into the file, and that opening the copy discards the unsaved changes. Where the draft was not opened from this file (`other_file`), there is nothing to undo, and the banner says that instead and offers **Reload**. **Open copy** is a quiet button wherever it discards unsaved changes. A document that cannot be saved at all (422 `invalid`) offers **Reload** in place of **Save again**, after a sentence to copy the changes somewhere safe first. When the agent opens ANOTHER file while the draft has unsaved changes, the draft stays and the banner names the new file with **Keep mine** and **Discard and open** (`pendingFile` in the page's editor state), instead of replacing the draft without a word. The old HTML-to-Word save route is gone; a `.docx` always opens in the native editor.

**Agent context:** When the editor is open, its plain-text content is sent with each chat message. The backend prepends it as `--- CURRENT DOCUMENT (Editor): <title> ---` so the agent sees the current document. For native DOCX sessions this plain text is derived from the native document model, not from browser HTML. You can select text in the editor (e.g. placeholders); the selection is added as a chip and sent with the message. The agent can replace that range via the `replace_editor_selection` tool when a marked region exists. Without a manual marking, the agent can still rewrite a specific sentence or paragraph from the open editor document via `replace_editor_text`, which targets an exact snippet from the current editor content.  
For Document Viewer attachments (paperclip), the backend uses a **session-scoped attachment retrieval lane** (scoped by `session_id` + `user_scope_id`, TTL-based) and injects a "document context active" block plus **top-k relevant snippets** into each turn. This keeps context stable for large documents and avoids prepending full attachment text every message.  
If you want durable long-term memory from current attachments, use `learn_attached_knowledge` (requires explicit confirmation).

**Indexing-status indicator:** while an attachment is being indexed into the retrieval lane, the Document Viewer header status reflects it - an amber pulsing dot with "Indexing…" during indexing, green "Ready" when ready, red "Error" on error (driven by `attachment_indexing` / `attachment_indexed` / `attachment_index_error` WebSocket events). These three labels are English in every language: the viewer has no translations of its own yet. When `learn_attached_knowledge` learns a document, the viewer slowly walks through all pages (~2s per page) until learning finishes, so the long-running operation is visibly in progress.

**Offline:** an attached Markdown document is drawn with github-markdown-css 5.2.0, which is part of the web build (`web/lib/markdownStylesheets.ts`; VAF serves the light sheet unchanged from `/_next/static/media/`). Opening one therefore opens no connection to the internet and works on VPN-only and offline installations. The viewer forces the light sheet, so a document stays white in both the app's themes. If the sheet cannot be loaded (a tab left open across an update, whose old file is gone), the document stays readable on a white page but unformatted: no heading underlines, table borders or code background, and no message; reloading the page after an update brings it back. The sheet path was measured for the production build (`next build`, the static export VAF serves); `next dev` was not measured and may render the document unformatted. The frame's policy allows exactly that file (`markdownFramePolicy`), and `tests/test_markdown_images_web.py` pins it; `tests/test_monaco_served_locally.py` refuses a public CDN host in any web script or stylesheet under `web/app`.

**Attached workbooks:** a workbook (`.xlsx`, `.xlsm`) attached with the paperclip, opened from the workspace window or pushed by the `document_viewer` tool is not converted to a preview any more when the server has its file: the upload is saved in the chat's attachments folder, `sidebar_documents_set` carries that `path`, and the Document Viewer draws the workbook from it with the spreadsheet grid of section 7b (a toolbar with the badge, Download and Full screen in place of the dark header; the card shows the name). A chat reload keeps it (`sidebar_documents_restored` carries the `path` too). Until that answer arrives the card says "Opening the workbook…"; an answer that does not come within 15 s (the socket is down, or the chat was refused) ends the wait and shows the text. Without a saved file (no chat yet, or saving failed) the old preview below stays its only view. The workbook card uses the panel's whole width (no page-wide box as for a PDF or a Word document) and is exactly as tall as the panel, measured, so a single workbook fills it with its sheet tabs at the bottom and no outer scroll, and follows a resize; with several documents each workbook card is one panel high and the list scrolls. While the document list on the right is open (the first seconds after opening, or after a click on its strip) its width stays free beside a workbook card from `lg` up, so the card's toolbar, scrollbar and right columns are never under it; below that the list lies over the card as before. The agent keeps seeing the workbook's text, with the formulas a script left without a value calculated for the read (and a line saying so), as in the grid. **Edit** on the card opens it in the Spreadsheet Editor (section 7c); its first save makes `<name> (bearbeitet).xlsx` in the chat, with a chip, while the attachment stays as it was. An attachment is a copy: a later change of the original by the agent shows when the file is opened again, while the chip of a workbook the agent wrote shows the file itself and reloads.

**The page after a reload:** a chat keeps the text and the path of an attachment, not the file's bytes, so after a reload, or on another device, the Document Viewer loads the page from the `path` (`web/lib/attachmentPage.ts`): a PDF from `/api/file`, a Word, PowerPoint or OpenDocument file from `/api/file/as-pdf`, which makes its PDF again. By the suffix of the path, not of the name: a PDF attached under a Word name is saved as `.pdf`. Only cards within one panel height of what is on screen are loaded, one at a time and from the top: the server lets one person have three waiting requests, and the page must not refuse itself. A request is given up when the viewer closes, the chat changes or the document is removed, and an answer goes to the chat it was asked for and to the document of that `id` and `path` (`withPage` in `web/lib/sidebarDocuments.ts`). Meanwhile the card says "Loading the page…", after 15 s it shows the text under a line that the page is still loading, and the page when it arrives. When there is none, one line above the text says so: the converter is busy or the server could not answer just now ("The page view is not available right now", with **Try again**), the converter gave no PDF (`preview_unavailable`: a sentence that points to Update and Repair, with **Try again**), the file is in a folder `/api/file` does not serve this account (403), or it is gone, no PDF or over 100 MB ("The file can no longer be shown"). While the document list is open its width stays free beside such a line. An entry with `htmlContent` keeps that view, also after a reload: a document attached while the converter was down stays in its simple layout. Reports and cloud files that a chat stored before their path was kept show their text until they are opened again; remove such a cloud file from the list first. A cloud file whose bytes an older version kept in the chat itself gets its file, and with it its pages, as soon as the chat's list is written again (`attachments_on_disk` in `vaf/core/session.py`); a PDF once stored under an Office name is saved as `.pdf`.

**Preview place:** an Office document's preview waits its turn for the converter (the `gotenberg` queue, [DOCKER_SERVICES.md](../setup/DOCKER_SERVICES.md)). When it waits longer than half a second, the same header slot shows its place instead of the index label, with an amber dot and no animation: "Waiting for the preview: place 2, about 1 s" (`docPreviewWaiting`), or "Waiting for the preview: place 2" (`docPreviewWaitingNoEta`) until the queue can estimate (driven by `document_preview_wait`). The place is kept per chat and shown for the chat on screen: the server sends it only when it changes, so a chat switched away from and back to still shows it, and it goes on the grant, on busy and when that chat's documents arrive. When the queue turns the preview away, a neutral toast (the `notice` variant of the page's toast, not the red error style: the document opens fine) says "The preview is busy right now, so report.docx is shown in a simpler layout." (`docPreviewBusy`, from `document_preview_busy`, only in the chat on screen) and the document opens in the simpler layout: DOCX through mammoth, XLSX and PPTX as HTML, ODT, ODS and ODP as their extracted text.

**Workflow behaviour:** If the message contains the editor document block (`CURRENT DOCUMENT (Editor)`), workflow matching is skipped so the agent uses tools (e.g. `replace_editor_selection`) instead of starting a workflow.

**DOCX behaviour:** The native DOCX editor loads `.docx` through dedicated backend endpoints and saves back to `.docx` from the same native model. This avoids the old lossy `DOCX -> HTML -> DOCX` save path for DOCX editing.

**Preview and PDF:** Gotenberg/LibreOffice remains the high-fidelity Office-to-PDF solution for the Document Viewer and future preview workflows, but it is not the mutable editing engine for the native DOCX editor. The editor's immediate PDF export is generated from the current editor preview state.

**UI:** Closing the HTML editor (X) shows a browser confirm dialog. The Word editor closes at once; its draft stays in the chat's editor state and comes back when the file is opened again. A Word document whose load failed is never replaced by an empty one: the editor says the file could not be loaded and Save stays locked.

**Undo and redo:** both editor paths have Undo and Redo as the first two toolbar buttons and answer Ctrl+Z, Ctrl+Y and Ctrl+Shift+Z (Cmd on a Mac) while the keyboard is inside the editor. The history is per open editor: switching chats reopens the editor without it. In the legacy HTML editor the history is the browser's own for the editable body. The buttons run `execCommand('undo')` and `execCommand('redo')` through the same lane as the formatting buttons and are greyed out from `queryCommandEnabled`; a rewrite of the body from outside (a load, or the agent's `replace_editor_selection` / `replace_editor_text`) starts a fresh history, because the sheet is written anew. The React state follows the sheet through every step: the effect that writes the sheet attaches the body's input listener on every run, not only on a rewrite. Before, the cleanup of the previous run removed the listener and the next run, which only had to consume the "this came from the sheet" flag, returned without attaching it again, so from the second keystroke on nothing typed reached the state that Save and the agent context read until a toolbar button re-read the body (live incident). In the native DOCX editor the history is VAF's own over the document model; what counts as one step is in [DOCUMENT_EDITOR_NATIVE_DOCX.md](../documents/DOCUMENT_EDITOR_NATIVE_DOCX.md) under "Undo And Redo".

**Drafts from agent:** When you ask in the Web UI for the agent to write or compose text (e.g. *"Schreib mir einen Text …"*, *"Verfasse …"*, *"Write me a text …"*), the agent’s reply is also opened as a draft. The draft is a Markdown file, so it opens in the **Code Viewer** (section 7) with the rendered preview first, like every text format a workflow opens; the Document Editor takes the office and HTML formats. The draft is saved in the chat's own workspace (`VAF_Projects/<uid8>/<session_id>/drafts/entwurf.md`), where the file routes let its account read and save it. It is an ordinary folder there: the workspace window and its search show it, and deleting the chat keeps it like any other file, because you may have edited and saved it. Switch to **Source** to edit it, then **Save** (Ctrl+S) writes it back, or **Download** exports it. This only applies to Web UI prompts (not e.g. Telegram), and only when the reply is substantial (after stripping `<think>` blocks).

## Local Model Idle Behavior

When the provider is `local`, the tray process only loads the model on real activity (prompt/CLI heartbeat). If there are no active WebUI WebSocket connections for 15 seconds, the model is unloaded from VRAM unless persistence is enabled.

## Switching between the local model and an API

When you switch the provider (Local ↔ API) in Settings, a centered **“Changing model”** overlay appears for about 5 seconds, after which the page reloads. At the same time, switching from Local to API makes the tray unload the model from VRAM (the `llama-server` is stopped), while switching from API to Local loads the model into VRAM. Details: [MODEL_AND_PROVIDER_SWITCHING.md](../llm/MODEL_AND_PROVIDER_SWITCHING.md).

## Local HTTP Backend Reuse

The local LLM runs as a single HTTP backend on `127.0.0.1:8080`. When a prompt arrives, VAF first checks `/health` and reuses the existing backend if it is already running (or still loading). This prevents duplicate `llama-server` processes and keeps WebUI and CLI on the same server instance.

## WebSocket Protocol

The `/ws` protocol between this UI and the server (its version, every message type in both
directions with its payload, the error codes and the answers to an unknown or malformed
message) is documented in one place: [WEBUI_WEBSOCKET_FLOW.md](WEBUI_WEBSOCKET_FLOW.md#message-types).
The table behind it is `vaf/harness/ws_protocol.py`, and this UI reads it as generated TypeScript
(`web/lib/wsProtocol.ts`). That file also carries the declared payload fields of the frames the
page rebuilds field by field, and the Sub-Agent window's state types, the page's learn state and
its maintenance banner are checked against them (`DeclaredView`): a field VAF sends that the page
does not pass on fails the build. The lists and objects of the Sub-Agent window (files, commits,
tasks, sections, sources, drives, steps) are checked down to each element (`ShapeObject`): reading
a key VAF does not send fails the build. The room view's state types (the room, its lines, members,
votes, tasks and invitations, the Veyllo App room's state, the invite list and the task record)
are checked the same way against the declared room shapes (`DeclaredShape`), because the page
stores those objects whole. Every /ws listener of this UI types the frames it receives with
the generated `ServerFrame`, checked when the UI is built, not at runtime. For a message type with
declared payload fields, reading a field VAF does not send or a key a declared nested object does
not have fails the build, also for an element of a declared list (a message of a chat's history,
and its images and files). Reading a field of such an object that VAF may leave out (a room line's
`verdict`, a history message's `toolId`) as if it were always there fails the build too. A
registered type without declared fields stays open to any read.
Handling a message type VAF never sends fails the build for every type. The values of declared
fields are typed too, so reading a declared number as text fails the build, and so does comparing
a Workflow Runtime step's status (`workflow_update.status`, the one status declared as its values)
with a value VAF never sends; every other status is typed as text. A routing stamp, a field of an
undeclared message and a value VAF passes on as it is stored stay open (`WireValue`).

## Configuration

### Starting the Web UI

The web interface is there while VAF runs (`vaf start`, `vaf tray`, the app shortcut). From a
terminal:

```bash
vaf run --web     # Start VAF when none runs, show the address, chat with it
```

The terminal then is a client of that VAF like a browser is
([TUI.md](../platform/TUI.md#starting-vaf-from-the-terminal-vaf-run---web)). VAF keeps running
after the terminal quits, with messengers, mail, timers and every account; `vaf stop` ends it.
Without a terminal (a script, a pipe) the command prints the address and ends. Over SSH the
address is that machine's own; `vaf server status` has the one for the network.

**Via Config File** (`config.json` in the VAF app directory):
```json
{
  "web_ui_enabled": true
}
```

The key starts and stops nothing. The backend always serves the web interface on its own port; the
key only decides whether the tray opens its desktop window.

### Tray Autostart

Use `tray_autostart` to control whether the tray app starts when the OS logs in:

```json
{
  "tray_autostart": false
}
```

### Sub-Agent Terminals (Global Setting)

`sub_agents_in_separate_terminals` applies to CLI and workflow execution. In the WebUI,
sub-agents still run headless and stream output to the docked panel even when this
setting is enabled.

### Web Search API Keys

Under Settings → General, the section **Web Search (API)** lets you set optional keys for web search:

- **Brave Search API Key** – Used first when set (from [Brave API dashboard](https://api-dashboard.search.brave.com/app/keys)).
- **Google Search API Key** and **Google Search Engine ID (cx)** – Used if both are set (Custom Search API and a Programmable Search Engine that searches the entire web).

If none are set, the tool uses the default path (scrape Google, then DuckDuckGo). Stored in `config.json` as `api_key_brave_search`, `api_key_google_search`, and `google_search_engine_id`.

### Port Configuration

**One address**: the backend serves the web interface itself, on the same port as the API and the sockets (see [How the web interface is served](#how-the-web-interface-is-served)). With TLS off that is `http://127.0.0.1:8001`. With TLS on, 8001 speaks HTTPS and this machine's window and browser use the plain internal channel `http://127.0.0.1:8005`; `frontend_port()` in `vaf/network/binding.py` is the one answer for this local port. Nothing listens on port 3000 any more; `local_network_port_frontend` is only the development server's port and the firewall's second port.

**API routing**: every page calls `/api/...`, `/sounds/...` and `/ws` on its own origin, which is the backend (or the HTTPS proxy, which relays every path to it), so the calls stay same-origin and need no CORS.

### How the web interface is served

`next build` writes a static export of `web/` into `web/out` (`output: 'export'` in `web/next.config.js`): one HTML file per route (`index.html`, `login.html`, `mail.html`, `memory.html`, `settings.html`, `404.html`), the client payloads Next.js fetches on a navigation (`<route>.txt`, `<route>/__next.*.txt`), the assets under `_next/static/` and the files of `web/public/`. There is no Node.js process at runtime. Every instance of VAF's web server (8001 and the internal 8005 channel) answers every path outside `BACKEND_PATHS` (`/api`, `/ws`, `/sounds`, `/docs`, `/redoc`, `/openapi.json`, in `vaf/auth/middleware.py`) from that folder (`vaf/harness/ui_bundle.py`, installed as the router's default, so a backend route always wins and keeps its 405 and its JSON 404):

- **Resolution**: `/` is `index.html`; a path ending in `/` is redirected (308) to the path without it; else the exact file, else `<path>.html`, else `404.html` with status 404. A component that starts with a dot, ends with a dot or a space, or holds a `:` or a NUL is never served, and the file must be a regular file inside the folder after every link is resolved (`vaf.contained_path`). GET and HEAD only.
- **The page gate** (it was `web/proxy.ts` while a Next.js server rendered the pages): when there is a sign-in page to go to (the folder's own `login.html`, else VAF's beside a [folder of your own](#serving-your-own-web-interface)), a page without a valid session redirects to `/login` (with `next=<page>` unless it is `/`), a cookie that is there but does not stand adds `reason=ended` and is deleted in the same answer, and `/login` with a valid session redirects to `/`. Valid is what the API asks: an access token, its second factor given, its account and its session standing (`token_account_stands`). The client payloads, the assets and the 404 page pass ungated: they hold no data, and the API and `/ws` stay the authority. A page is exempt from the API's sign-in check, so a device without a session gets the sign-in page instead of a 401 JSON; admission still runs first, so a network VAF does not answer never gets a page.
- **Script nonce**: every HTML answer gets a fresh nonce on every `<script` start tag and on every `<link>` that loads a script (Next.js writes a `rel="preload" as="script"` per page; `rel="modulepreload"` too), and the report-only script policy naming it (see the CSP paragraph in [NETWORK_FEATURES.md](../setup/NETWORK_FEATURES.md)). The page is read as a browser's HTML tokenizer reads it, so the text of a script, a comment, a style, a textarea or a title and the quoted value of another tag's attribute (`<div title="<script>">`) are left as they are. The nonce is base64url and stands unquoted after the tag name (`<script nonce=<nonce> >`), only where the name ends at `>` or at whitespace not followed by `=`. A `<script/` or `<script =` (and the same `<link`) gets no nonce: where a browser reads the name as part of an unquoted attribute value or as an attribute name, a stamp there would turn what follows into attributes (Next.js never writes either form). Where this reading and a browser's differ (SVG and MathML content, the `<!--<script>` escape inside a script; the named boundaries of `insert_nonce` in `vaf/harness/ui_bundle.py`), a misplaced stamp changes some text or gives a tag one more attribute. It adds no element, script or event handler.
- **Headers**: the page set (`X-Frame-Options: DENY`, `Content-Security-Policy: frame-ancestors 'none'`, `nosniff`, `Referrer-Policy`) and no `Permissions-Policy`, which would switch off the microphone the voice input needs. HTML is `no-store`; `/_next/static/*` of VAF's own export is cached for a year (`immutable`, the names carry their content); everything else, a folder of your own included, is revalidated (`no-cache` with an ETag per folder, file version and encoding).
- **Content types** come from a table in the module, never from `mimetypes`: on Windows that module reads the registry, where `.js` is often `text/plain`, and `nosniff` then blocks the script.
- **Compression**: text types and uncompressed binary types (`.wasm`, `.ttf`) are sent gzip-encoded when the browser accepts it (`Vary: Accept-Encoding`); the compressed assets stay in a cache of at most 64 MB.

**Which folder is VAF's own** depends on the layout VAF runs from, never on which folder happens to exist (`own_bundle_dir`): a source tree is what the updater's probe `is_source_tree` recognises (`vaf/version.py` and `requirements.txt` at the root) and holds the web sources `web/package.json` that `web/out` is built from, so a `requirements.txt` another distribution drops at the top of site-packages does not turn a pip install into one. A source tree (a git checkout, a downloaded archive, the installers' folder) serves `web/out` and builds it when it is missing (below). A pip install has no `web/` and needs no Node.js: it serves `vaf/web_ui` inside the package (`PACKAGED_BUNDLE_DIR`), which the release builds, stages with `scripts/stage_web_ui.py` and ships in the wheel and the sdist together with the generated `THIRD_PARTY_NOTICES.txt` ([RELEASING.md](../setup/RELEASING.md#the-pypi-channel)). It is never built at runtime. A staged `vaf/web_ui` in a checkout is therefore never served, and a pip install never reads `site-packages/web/out`, a folder every installed distribution shares. A package without the folder (a wheel built from a checkout without staging, `pip install .`) answers 503 with "This VAF package carries no web interface": on this machine the page names the empty folder, the PyPI install (`pip install -U --force-reinstall --pre "vaf[server]"`; `--force-reinstall` because a wheel built from a checkout can carry the newest release's version, which pip would keep) and `vaf server ui set <folder>`; another device reads only that this installation carries no web interface and that whoever runs VAF finds the reason in its log. The server log says it once per process, with the same two ways out. `vaf server ui show` says `built (shipped with the package)`, or `not in this package` with the two ways out on indented lines of their own. In a pip install the custom-folder refusal names "VAF's installation folder" where a source tree says "VAF's checkout".

**In a source tree, when `web/out` is missing** (a fresh source checkout, right after `vaf update`, which removes it): the process that starts the services builds it once (`npm ci` when `node_modules` is missing, then `npm run build`; the output goes to the dated `web_build_<date>.log`). A failed `npm ci` is the build's failure and is never retried with `npm install`, which would rewrite the lockfile and stop the next `vaf update` at its dirty-tree check; the half-installed `node_modules` it leaves is removed, so the next start installs again. A page that finds VAF's own folder unbuilt while nothing builds it (after `vaf server ui reset`) starts the same one build. Meanwhile every page answers 503 with the startup splash, which reloads itself every 5 seconds, starts on its finished frame (no intro), follows a dark theme and says in one line that VAF is preparing its web interface. A failed build, or no npm, answers 503 with a short page: on this machine it names the cause, what to do and the log, and the folders involved; another device reads only that the interface is not available yet, because those paths name this machine's user and checkout. Measured: about 30 s on 4 cores. A folder of your own is never built; beside one without a `login.html`, VAF's own is built at the start and from `/login`, for its sign-in page.

### Serving your own web interface

How to build one is on one page of its own: [BUILD_YOUR_OWN_UI.md](../BUILD_YOUR_OWN_UI.md). This section says how the server treats the folder.

`vaf server ui set <folder>` makes the server serve a web interface you built yourself instead of `web/out`, on VAF's own address and behind VAF's sign-in. The folder must hold an `index.html`. `vaf server ui show` says which folder is served, whether it is built, whose sign-in page goes with it, the local address and why a configured folder is refused; `vaf server ui reset` goes back to VAF's own. A running VAF picks the change up at the next page load, without a restart. The key is `web_ui_dir` ([CONFIG_SCHEMA.md](../setup/CONFIG_SCHEMA.md)); a settings save cannot write it.

**Trying one without a model.** `vaf server ui try <folder>` (`vaf/harness/ui_try.py`) serves a folder on a VAF of its own at `http://127.0.0.1:8010` (`--port` names another port, 0 a free one) until Ctrl+C, for whoever builds a page and wants to see every case without a model, a database or a running VAF. It is no imitation: the same `create_app()`, the same chat runner and the same sign-in, in a child process with a throwaway home, with a `vaf.ScriptedBackend` for the model, four tools of its own and the accounts in memory. The first word of a message chooses what happens; the command prints the accounts (alice, bob, and carol with the second step) and the words. `set`'s refusals hold here too, judged with the person's own home. The tests of web interfaces run on the same module (`tests/_own_ui_world.py`).

- **What it answers.** The messages and requests [BUILD_YOUR_OWN_UI.md](../BUILD_YOUR_OWN_UI.md) names and the pages of the folder, nothing else (`GuideOnly`): any other message gets an `error` with the code `unavailable`, any other request 403, any other socket is closed. Everything else VAF's server can do is closed there, for everybody, because a page that is tried may hold scripts of others. No account is an admin, and the agent has the script's tools only. So the first setup, rooms, voice, memory, mail, the calendar and the settings cannot be tried.
- **What it touches.** The child runs only where VAF's home, data, configuration and cache folders are the throwaway ones, so it does not open the settings, keys and chats of the person's VAF, which may run at the same time. An audit hook also refuses connections to other processes, process starts, writes outside its folder and running code that lies in it. That is a net under VAF's own code, which goes through Python's `socket`, `os`, `open` and `subprocess`. It is no sandbox for foreign code.
- **The address is `127.0.0.1` on purpose.** A browser keeps its cookies per host name and not per port, so a sign-in at `localhost:8010` would replace the one at `localhost:8001`. For the same reason a folder without a `login.html` gets the test server's own small sign-in page (`vaf/harness/ui_try_sign_in.py`): VAF's page moves the browser from `127.0.0.1` to `localhost`. A VAF the person opened at `127.0.0.1` loses its sign-in in that browser all the same; a private window keeps both.

**The agent does not write into it.** While a folder is set, the agent's file tools, the coder and the sandbox mounts refuse it for every account, the owner included, as they refuse VAF's own folder: a page in it runs with the sign-in of whoever opens it. The refusal names what to do: work in a copy, or ask the person who runs VAF, then `vaf server ui reset` and set the folder again afterwards. A build an agent made is copied to the folder you set, not moved there. Your own editor, a terminal, and an admin's save in the browser are not affected. The rule and its boundaries: [SANDBOXING.md](../security/SANDBOXING.md#the-folder-set-as-the-web-interface).

**Sign-in.** A page of the folder is shown only to a signed-in browser; without a session the browser goes to `/login`, which is the folder's own `login.html` if it has one and VAF's page otherwise (`sign_in_root` in `vaf/harness/ui_bundle.py`), with the second factor and the first-run setup, and then back to `/`. For a folder without a `login.html` VAF's own folder answers `/login`, `/logo.png`, `/icon.png` and the files below `/_next/static/`, each only when the folder has no such file; nothing else of it is reachable. Whether a request is for the sign-in page is decided by its path (`/login`, `/login.html`), so a `login.html` that is a link to another page works. With VAF's own folder missing (not built yet, or a package that carries none) the folder is served without the gate and `/login` shows the startup splash or the reason, so a missing build locks nobody out; the API and `/ws` still ask for a session.

NAMED BOUNDARIES: every file in the folder is served to every client VAF admits without a sign-in (only the pages are gated), so `set` refuses the home folder, the checkout, VAF's state folders and the projects folder, any folder that contains one of them, any folder inside VAF's state (the skills, workflows and custom tools included) and any folder inside the projects folder (every account's agent writes there, so a page from there would run with every account's sign-in), and an `index.html` that leads out of the folder; it never serves a dot file. A refused folder is checked again a few seconds later, so building it is enough; the resolution follows the shape of a static export, so a single-page app that routes on the client gets `404.html` for a deep link, not its `index.html`; and a browser UI on another origin is not supported (CORS admits no origin but the development server's); what to do instead stands with the [Origin Guard](../setup/NETWORK_FEATURES.md#origin-guard-every-mode).

**Local network (other devices):** Enable Local Network in Settings → Local Network (or run `vaf server on`). Network mode is TLS-only and always uses the integrated HTTPS proxy. Access is via `https://127.0.0.1:8443` (or `:443`), and from other devices on your local network or a VPN only via `https://<LAN-IP>:8443`; every other address is refused before any page. Use `vaf server status` to see the access URL per LAN and VPN interface. The tray restarts services automatically when network settings change. Devices reached over a VPN (WireGuard, OpenVPN, Tailscale, NetBird) are managed in the "Remote access (VPN)" section of the same tab, and the certificate devices are served (VAF's authority with its fingerprint to compare, a certificate of your own, checked and served without a restart) in its "Certificate" section, see [NETWORK_TAB.md](NETWORK_TAB.md).

**Entry points**:
- `http://127.0.0.1:8001` (TLS off), or `http://127.0.0.1:8005` on this machine with TLS on: the backend, which serves the web interface.
- `:8443` is the HTTPS proxy entry point for other devices (available when Local Network + TLS is enabled).

## Development

### Running Frontend Locally

The development lane is `next dev` on port 3000 with live reload, in front of a running VAF backend. Start the backend with the development server's origin admitted, then the dev server. Only a new process reads the variable, so a VAF that already runs is stopped first:

```bash
vaf stop
VAF_WEB_UI_DEV_ORIGIN=http://localhost:3000 vaf start --no-watch   # or the tray, started with the variable
cd web
npm ci
npm run dev
```

`next dev` relays `/api` and `/sounds` to `VAF_DEV_BACKEND` (default `http://127.0.0.1:8001`; with TLS on, 8001 speaks HTTPS, so set it to the tray's plain channel `http://127.0.0.1:8005`); the WebSocket goes to the backend's port directly (`getWsBase`, 3000 -> 8001). **The dev server listens on 127.0.0.1 only** (`npm run dev` is `next dev -H 127.0.0.1`), and it must stay that way: to the backend everything it relays comes from this machine, whose requests need no sign-in, so whoever reaches the dev server is VAF's owner (measured with the bare `next dev`, which listens on every address: the account list and the configuration, read from another address without a cookie). Never pass it `-H 0.0.0.0`, and start VAF without the variable when you are done. Without `VAF_WEB_UI_DEV_ORIGIN` the backend refuses the dev server's origin like any other page's ([NETWORK_FEATURES.md](../setup/NETWORK_FEATURES.md#cors-configuration)). The dev server has no page gate and no script nonce: those are the backend's.

### A development server for a page of your own

Vite, `next dev` and the like show your page with live reload and pass `/api` and `/ws` on to a VAF. VAF refuses a page from another address, so it has to be told this one, in the environment it starts with. The example uses Vite's port 5173.

In front of the test server, everything at `127.0.0.1`, because the browser takes the sign-in along only under the same name:

1. `VAF_WEB_UI_DEV_ORIGIN=http://127.0.0.1:5173 vaf server ui try <folder>`. The folder is not what you see, the development server shows the page. Any folder with an `index.html` does, such as the root of a Vite project, but no copy of VAF's own interface, whose `login.html` moves the browser to `localhost`. In PowerShell the variable is set first: `$env:VAF_WEB_UI_DEV_ORIGIN = "http://127.0.0.1:5173"`, then the command.
2. Start the development server at `127.0.0.1`, with `/api` and `/ws` passed on to `http://127.0.0.1:8010`.
3. Sign in at `http://127.0.0.1:8010/login`, then open `http://127.0.0.1:5173`. The sign-in page lies at VAF's address only: a page that sends the browser to `/login` finds nothing there on the development server.

Without the variable, or with another address in it, the page only sees that its connection fails. The terminal of the test server says so once, with the variable to set.

In front of your own VAF it is the same with `localhost`: `VAF_WEB_UI_DEV_ORIGIN=http://localhost:5173`, passed on to `http://localhost:8001`, signed in at `http://localhost:8001`. With TLS on it is port 8005 in both places, because 8001 then speaks HTTPS. VAF's own sign-in page always ends at `localhost`.

**Such a server must listen on this machine only** (`next dev -H 127.0.0.1`; with Vite, never `--host`). To VAF everything it passes on comes from this machine: whoever reaches the server counts as VAF's owner, without signing in. When you are done, start VAF without the variable.

### Building for Production

```bash
cd web
npm run build      # writes web/out, which VAF's own server serves
```

There is no `npm start`: `next start` cannot serve a static export. VAF builds `web/out` itself at its first start when the folder is missing ([How the web interface is served](#how-the-web-interface-is-served)). A page or a component may not need a server at runtime: no route handler, no `headers()` or `cookies()` (`tests/test_web_build_gates.py`).

`web/next.config.js` exports a function of the phase: `next build` gets `output: 'export'` and no rewrites, `next dev` the two rewrites above. It sets two more things on purpose, and `tests/test_web_build_gates.py` pins both:

- `images.unoptimized: true`: a static export has no image optimizer, and the backend serves the export's files as they are.
- `experimental.agentUpgrade: false` turns off the upgrade reminder of Next.js 16.4. Under a coding agent's environment (`CLAUDECODE`, `CURSOR_AGENT`, `AI_AGENT` and others) it fetches the npm advisory list during `next build` and stops the build with exit 1 on its first run while the installed Next.js has an open advisory. VAF builds the web interface at start, with the environment it was started from, so that stop would leave the web UI down. Advisories reach the repository through Dependabot instead.

### Frontend Dependencies

See `web/package.json`:
- `next`: ^16.4.5
- `react`: ^18
- `lucide-react`: ^0.300.0 (icons)
- `tailwind-merge`: ^2.2.0 (utility merging)
- `clsx`: ^2.1.0 (conditional classes)

## Integration with CLI

A terminal attached to the running VAF (`vaf run`, `vaf run --web`) and a browser are two clients of
the same service: both speak its `/ws`, the service's runner answers both, and a chat open in both
shows the same turn. A terminal with an agent of its own (`vaf run --local`, the prompt interfaces)
posts what its turns show to a VAF that runs beside it (`vaf/cli/web_listener.py`), which gives it
to the browsers that have the chat open.

## UI Components

### Message Bubble

- **User**: Right-aligned, indigo background, rounded corners
- **Assistant**: Left-aligned, white background with border, includes bot icon. When the agent uses tools mid-turn, the reply is split: the part before the tool stays in one bubble, the part after the tool appears in a new bubble so tool usage and the follow-up answer are visible separately.
- **Width**: a bubble is never wider than its column, whatever it holds (`min-w-0`, `break-words`). A fence without a language is text and wraps; a fence that names one keeps its lines and scrolls inside the bubble, and so does a table (`web/components/chat/ChatMarkdown.tsx`).
- **System**: Timeline-style with icons, minimal styling
- **Tool**: Card-style component showing tool name, arguments, status (running/completed), and result

### Tool Message

- **Compact header (single row)**: status dot (black pulsing dot while running → green check on success → red alert on error), tool name, the main argument, and a right-aligned **result counter**: `running…` with the elapsed time while running, then the line count, the size in KB (UTF-8 bytes, so a Japanese result is not undercounted) or the sub-agent runtime (the total rounded to whole seconds before it is split into minutes), and `Done` for an empty or one-line result (German `läuft…`, `N Zeilen`, `Fertig`). Every label, the units and the decimal separator come from the page's language catalogue (`main.toolStat*`, `main.duration*`, `main.toolRunning*`), as do the watchdog row, the workflow badge and the kill button of a running sub-agent. The counter's branches live in `web/components/chat/toolCardText.ts`, which returns catalogue keys rather than text.
- **Status**: Dynamic border color (Blue=Running, Green=Success, Red=Error), an indeterminate progress bar while running, and a brief success flash on completion.
- **Collapsible**: Details (args/result/output) are collapsible to save space; the open/close logic is unchanged (sub-agent tool cards still open the docked panel).
- **Live Updates**: Updates in real-time as tool execution progresses

### Chat Header

- **In flow, not an overlay**: the first child of the chat column, `h-16`, so the scroller below simply gets 64px less height. Every scroll site in the file measures the scroller rather than the viewport, so none of them needs to know the header exists.
- **The band the globe used to borrow**: the column and the sidebar are siblings of one flex row and start at the same y, so this header and the sidebar's logo header are the same height and the chat name, the logo and the rail land on one optical line. A change to that height now really does move all three.
- **No edge**: it paints the column's own surface (`bg-white`, which folds) and has no border. The separation is the fade below it, not a rule.
- **The name is the rename entry point**, on the sidebar's own lane: the same `editingId`, the same `submitRename`, the same `rename_session` command. `editingWhere` says which surface started the rename, because only a sidebar rename may pin the sidebar open, and only one field may mount at a time. The field itself is the shared `RenameInput` (the sidebar's two rows and the header). While a room is open the name half goes quiet: the room carries its own header inside the transcript, with its member count and whether the view is live.
- **The rail runs left to right** at the end of the header, read in the same order it used to run downwards: the browser globe, the picked specialists, the plus that adds one. Every seat is one `RAIL_STEP` cell with its glyph centred, so centre-to-centre is the same for every pair whatever the glyph's size is. The group is right-aligned and grows leftward, which makes the plus a target that stays put. The palette's own pictogram runs the same axis, and animates the globe rather than the plus for the same reason: a drawing where the plus slides would teach a rhythm the rail does not keep.
- **The fade below it** is a sibling of the scroller, `--chat-fog` to transparent over 40px, `pointer-events-none`. Text dissolves before it reaches the header instead of sliding under a hard edge. Not painted while a room is open (the room's own header is frosted on purpose) nor over an empty chat. The messages column reserves the same 40px so the first message can scroll clear of it.
- **Small layout**: the header is `max-md:hidden` and the app's own top bar carries the name instead, read-only. One bar per layout; renaming there stays in the drawer, where the pencil already has a full touch target.

### Chat Scroll Position

- **The column holds the position it was put in.** A `requestAnimationFrame` loop
  remembers the intended `scrollTop` and restores it whenever the view moved without a
  person having touched the wheel, a key or the surface. This exists because the engine
  moves the view on its own: measured in the tray window (WKWebView), every keystroke
  with an image in the conversation moved it from 1689 to 969, with content height,
  visible height, image reloads, scroll anchoring and our own writes all ruled out one
  by one. A real interaction with the scroller updates the intent instead, so the loop
  never fights the reader.
- **Therefore every programmatic scroll goes through `setChatScroll`** (declared beside
  `containerRef` in `web/app/page.tsx`). It clamps the target to the real maximum,
  writes `scrollTop`, declares that position as the intent and updates `isAtBottomRef`
  from the same threshold the scroll listener uses. A site that only assigns `scrollTop`
  scrolls and is put back within a frame, which on screen is a control that does
  nothing: this is what silently broke the prompt navigator, the session-switch scroll
  restore and the sub-agent panel's height preservation. `tests/test_chat_autoscroll_guard.py`
  fails when any chat-container `scrollTop` write does not declare the intent.
- **Never `scrollIntoView` on this container.** Measured in the desktop window against
  it, `behavior:'smooth'` moves it 0px, and where a smooth animation does move it, the
  position guard reverts it frame by frame. `scrollChatToMessage(trueIdx)` is the
  supported way to bring one message into view; it addresses the bubble by the
  `data-msg-idx` attribute, which carries the index in the FULL `messages` array, and
  returns `false` when that bubble is not rendered.
- **A follow yields to the person.** The follow of a growing answer is decided in one render
  and runs one frame later (`requestAnimationFrame`). A person who scrolls in between, a
  wheel-up right after Enter, keeps the view where they put it: the frame does nothing when
  `lastHumanRef` (the moment of the last wheel, touch, key or press on the scroller, written by
  the position guard) is later than the moment the follow was armed. The same holds for the
  Veyllo App room's follow of a line it just took (`pendingScrollRestore` parks `{ followFrom }`).
  The person's own input is the signal and not `isAtBottomRef`, which a scroll the engine
  makes by itself moves too. A session switch and a history replay (`'bottom'` or a saved
  position) still restore unconditionally: the view is new, and nothing of the reader's is
  there to keep.
- **A chat left scrolled up comes back at the same message.** The switch saves the number and
  the first visible message with its offset from the top edge (`readChatAnchor`,
  `web/components/chat/chatAnchor.ts`); the return places that message there again through
  `scrollChatToMessage(idx, offset)` and uses the number only when the bubble is not rendered
  (its turn lies outside the virtual window, which every switch resets) or its message is not
  found. A message has no id, so the anchor carries a key (`anchorKey`): its role, its place
  among the rows that are not `system` and the start of its text. The kept picture holds the
  browser's own log lines, which the server's transcript lacks, so a log line above the message
  shifts its index after the swap. The saved index counts only when that place matches too,
  since role and text alone do not tell a message from its twin (identical tool rows, a prompt
  sent twice); `resolveAnchor` otherwise finds it by its place, and the index
  the guard holds is re-resolved on every commit of the messages. A number alone lands on
  other content whenever the column's width differs between leaving and coming back, and the
  agent window decides that width: it reopens after the return, narrowing the column over
  300 ms, or stays closed because its worker finished meanwhile. The server's transcript is
  placed by the saved message as well, and from the end of the chat's replay the position guard
  holds that message at its offset until the bottom pin's deadline (`BOTTOM_PIN_MS`), the same
  lifetime as the stick of a chat left at its bottom; a wheel, touch, key or press on the
  scroller ends it, and so do a jump of the prompt navigator, whose rail sits outside the
  column, and a send (the chat's and the Veyllo App room's), whose box is outside it too: both
  are the person asking for another place. One helper (`endReturnHold`, which the touch calls
  too) ends everything a return holds: the anchor, the pin, and the stick of a chat left at
  its bottom that still waits for its replay, so a prompt jump made before the replay is not
  undone by the bottom the replay would park. Input of the last 300 ms only
  postpones the hold; only its deadline ends it otherwise. A chat switch ends the bottom pin of
  the chat being left, so a pin still running cannot pull the chat switched to down to its
  bottom. `preserveChatScroll` stands down while that hold runs: the replayed window reopened
  through it, and it took the height change between its call and the next frame for content
  added above the view, while the server's picture is shorter at its end than the kept one.
  That moved the view 84 px off the saved message, measured on a running chat with its coder
  window, at 1440 px and at 390 px alike.
- **Scroll anchoring is off** for `.vaf-chat-col` and its children (`globals.css`), so
  the browser does not also adjust the position when content around it resizes.

### Prompt Navigator

- **What it is**: a column of small dashes on the right edge of the chat, one per recent
  user prompt (the last 9). Hovering opens the full list of that chat's prompts, newest
  at the bottom, and clicking a row jumps the conversation to that message.
- **Desktop only** (`max-md:hidden`): a rail on the screen edge sits under the thumb and
  eats the scroll gesture, see [MOBILE_UI.md](MOBILE_UI.md).
- **It reads `filteredMessages`, not `messages`**: a prompt the chat filters out (a
  thinking-mode preamble) has no bubble on screen, so a row for it would be a target that
  cannot be reached. A user message that happens to begin with `__CMD__:` is shown like any
  other.
- **Widening the window is counted in turns.** The chat renders a virtual window of the
  last `MSG_TURNS + msgOffset` user turns, so a prompt older than that has no bubble to
  jump to; the click raises `msgOffset` to exactly the turn it needs. The jump is then
  parked in a ref and run by an effect that watches the widened window, not by a timer
  waiting a fixed number of milliseconds for a render it cannot observe.

### Sidebar

- **Collapsed**: 64px width (icon only)
- **Expanded**: 288px width (on hover)
- **Smooth Transition**: 300ms duration

### Input Box

- **Features**: Attachment button, text input, voice input, send button; file chips and token stats above the form when relevant. When the document panel is open with attachments, **quote chips** appear above the input: any text selected in the panel is automatically added as a quoted snippet (colored by order: dark, orange, pink, blue, green). Chips show a red hover state; clicking a chip removes that quote only. Sent messages combine the typed input and all quote snippets (joined by blank lines).
- **Layout**: On a **new chat** (no messages), the input bar is shown **centered** in the viewport with a short welcome line (“How can I help you?”). After the first message is sent, the bar **animates** (≈500 ms) to its **fixed position at the bottom** and stays there for the rest of the conversation. While a chat's history or a room is still loading, the bar already stands at the bottom, where the conversation will put it, so it never floats over the placeholder and then sinks; a chat that turns out empty centers it after the load.
- **States**: Disabled during loading, focus ring on interaction.
- **Submit**: Enter key or click send button.
- **Where the text lives** (`web/lib/composerStore.ts`): the typed text and the grey suggestion are a small store, not state of the page, and only the box (`ComposerField`) and the mobile send button (`ComposerSendButton`, both in `web/components/chat/ComposerField.tsx`) subscribe to it. A letter therefore draws the box and nothing else. The page's handlers read and write the text through `composerText()` and `setComposerText()`, which work whether or not the box is on screen (dictation, a chat switch, a refused message put back). The text belongs to the page it was typed in: `openComposer()` begins with an empty box and empties it when the page ends, and nothing written after that is kept, so an unsent message never waits for the next page in the tab. The `/` and `@` list is page state and is set only when it opens, changes or closes.
- **Word suggestion**: asked for after 300 ms without a key, with the last words of the text, and never waited for. The answer names the text it is for and is shown only while the box still holds that text; every change of the text takes the grey words away. See `get_autosuggest` in [WEBUI_WEBSOCKET_FLOW.md](WEBUI_WEBSOCKET_FLOW.md).

### Escape

- **Shared primitive** (`web/hooks/useEscapeLayer.ts`): ONE capture-phase `keydown` listener on `window` for the whole app, dispatching to the topmost registered layer and stopping the press there (`stopImmediatePropagation`). An overlay registers with `useEscapeLayer({ active, level, onEscape })` instead of binding its own listener.
- **Why it is a registry and not a listener per overlay**: `stopPropagation` is consulted between the NODES of a dispatch path, never between two listeners on the same node, so a listener on `window` cannot stop a sibling listener on `window`. Every overlay binding its own meant one press dismissing two or three layers at once, and the calls written to prevent that were inert. A single listener over an ordered registry is the only shape that can decide whose press it is.
- **`level` orders the layers**, higher answers first, and the convention is the overlay's own z-index number, so the ladder matches what the eye sees. Content nested inside one overlay and covering it (a draft row, a context menu, a confirmation) counts up from its parent's level. Equal levels break by registration order, latest first. The level is explicit rather than last-in-first-out because React runs child effects before parent effects, which would tie the order to mount timing instead of the screen.
- **`onEscape: null` swallows the press** and dismisses nothing: the shape for a dialog whose Cancel is disabled while the work it guards is in flight, and for a surface Escape must never abort. It also keeps the layer underneath from answering in its place.
- **Opting out is not registering.** With an empty registry no listener is bound at all, so an unconverted overlay behaves exactly as it did before the registry existed.
- **Conversion ledger.** Converted: the chat's workspace explorer (five levels, see the Session Workspace Window section), the context window, the sub-agent palette, the agent window's full-screen sheet below `lg` (level 70, registered only below 1024 px, so it answers before `CodeViewer` and `SubAgentWindow` inside it; see [MOBILE_UI.md](MOBILE_UI.md)), `ConfirmDialog`, the channel dashboards (`ChannelDashboardShell`, shared by WhatsApp, Telegram and Discord) and `ContactsDashboard` (four rungs keyed on their own state: the window at 50, the actions menu at 51, an open inline editor at 52, the edit form at 60, with its `ConfirmDialog` at 70). and `AutomationCalendarModal` (the calendar window: the window at 60, the note, to-do and automation-slot popups at 71, the event popup at 72, its `ConfirmDialog` at 80). Not converted yet: `SettingsModal`'s 22-branch stacked handler and its children (the largest site, and it carries real product decisions such as whether Escape discards an unsaved custom tool), `NotificationsModal`, `CreateAutomationPopup` (the other half of the calendar pair; it still binds its own listener, which the registry's capture-phase listener pre-empts while the window is up), `CodeViewer` (its Escape discards unsaved edits with no dirty check, which is a decision, not a mechanical move), `GitHubDashboard`, `SubAgentWindow`'s idle context menu. The ledger covers surfaces that bind Escape at all; one that binds nothing is simply not in it, and stays unaffected because an unregistered overlay behaves exactly as it did before the registry existed. A surface that must NOT be dismissed by Escape while it is up does not stay unregistered either: it registers with `onEscape: null`, which swallows the press so the layer underneath cannot answer in its place. The set that still hand-rolls a listener is a ratchet pinned by `tests/test_escape_answers_one_layer.py`.

### Dialog focus

- **Shared primitive** (`web/lib/dialogFocus.ts`, DOM only, and `web/hooks/useDialogFocus.ts`): `useDialogFocus(ref, active, { initialFocus?, returnFocus? })` on the element that carries `role="dialog"`, `aria-modal="true"` and `tabIndex={-1}`. `aria-modal` tells a screen reader that focus is held inside, so an overlay claims it only together with this hook; `tests/test_dialog_focus_web.py` refuses an `aria-modal="true"` in a component that does not call it.
- **Who owns the keyboard**: the registered dialog that contains no other registered one; among several, the one registered last. DOM nesting decides, not mount order, so an editor opened inside Settings owns the keyboard whichever registered first (React runs a child's effect before its parent's).
- **Another dialog**: an element inside a `role="dialog"` or `role="alertdialog"` that is neither the owner, nor inside it, nor around it. Focus there is never pulled back and Tab there is never wrapped, so two holders never fight over a press and a dialog that registers nothing stays usable.
- **Moving in**: on open, focus goes to `initialFocus` (the confirmation's safe answer, the picker's search field) or to the dialog itself, unless something inside already has it (an `autoFocus` field wins). When the dialog's own effect moved focus in before it registered, what held focus before that move (as the registered dialog around it saw it) counts as the opener, and the field it focused is its own place to come back to (so a third dialog opened from it gives focus back to that field); with no dialog around it nothing saw the move, so the dialogs call the hook above any effect of their own that focuses (pinned in `tests/test_dialog_focus_web.py`).
- **Holding**: Tab from the last element goes to the first, Shift+Tab from the first (or from the dialog itself) to the last; Tab from outside goes in. A press another handler already took (`defaultPrevented`: the spreadsheet grid, the code editor's Tab) is left alone. Focus moved outside by a click or a script comes back to where it was inside. A mouse click on something outside still acts: the click fires after the focus move.
- **Giving back**: on close, when focus is inside the dialog or nowhere, it goes to `returnFocus`, else to what was focused when the dialog opened, while that is still in the page; focus the person put somewhere else is left there.
- **Listeners**: one `keydown` and one `focusin` listener on `document` while at least one dialog is registered, none otherwise. Escape is not part of it (see Escape above).
- **Reach**: Settings, the Telegram, Discord, Cloud, Calendar, GitHub and WhatsApp setup windows, the soul wizard, the custom tool, skill, workflow and MCP editors, the automation form, `ConfirmDialog`, `PickerDialog`, the shared setup frame (`SetupWizardShell`, the Veyllo App window), the announcement window, the sub-agent palette and the spreadsheet's full screen. Named boundary: the full-screen windows that carry no dialog role (the calendar, notifications, the channel dashboards, the inbox, Update and Repair, the memory page and others) do not register; giving them `role="dialog"` would also change the protocol-reload hold, which counts open dialogs (`documentWork` in `web/lib/socketAccount.ts`).

### Confirm Dialog

- **Shared primitive** (`web/components/ui/ConfirmDialog.tsx`): one yes/no question in front of something that is not cheap to take back. Callers own the wording (title, body, both labels) and nothing else; the body takes a string (rendered as one paragraph) or nodes for several.
- **Behaviour**: the safe answer takes focus on open (`initialFocus` of the shared dialog focus, which also keeps Tab inside and gives focus back on close), so Enter on an untouched dialog does nothing costly, and `Escape` is registered as a **layer** at level 80 in the shared registry (see Escape above), above the modal that opened it, so one press answers the dialog and the modal underneath cannot close out from under it. Default stacking is `z-[80]`, and the level follows it (`escapeLevel`).
- **Buttons**: the emphasis is deliberately inverted against the usual primary/secondary pair - the safe answer carries the emphasis fill and the confirming answer is the black button - because the confirmed action costs real work. A question whose answer deletes or removes something passes `destructive`, and the confirming button is red in both themes. The dark-mode mechanics are in [DARKMODE.md](DARKMODE.md).
- **Reach**: the "Train tool now" confirmation, the WhatsApp window's "let the agent reply" switch, and the Contacts window (delete a contact, delete the selection, remove a note or an event, all `destructive`; enabling Front Office for a person, not), the Front Office window in Connections (switching a channel on, not `destructive`; removing a learned document, `destructive`), Settings, Account (Sign out all other devices and removing a Veyllo App, both `destructive`) and the Veyllo App window (renewing the relay key, not `destructive`; removing a device, `destructive`), and the kept data of deleted accounts in Local Network (deleting it for good, removing an old connection, both `destructive`; portaled to the body, because the settings content sits in boxes with a transform and a fixed overlay would cover only the box). The rest of the app still confirms ad hoc through the browser's `window.confirm()` or a hand-rolled card; converting those is a separate sweep.

## Best Practices

### Performance

- **Bounded UI buffers**: UI keeps recent entries bounded for smooth rendering (for example, the sub-agent console panel keeps the latest 500 lines).
- **Session list paging**: Backend session list limit is configured server-side (currently 500 in `web_server.py`).
- **Auto-Scroll**: the position is set directly, never animated (see Chat Scroll Position above); a smooth scroll moves this container 0px and would in any case be retargeted by the next stream chunk 80ms later
- **Debouncing**: WebSocket messages processed immediately (no artificial delay). The word suggestion is the exception: it is asked for after a pause in typing.
- **What a render of the chat costs**: the conversation on screen is the last eight turns, and their content sets the cost, not the length of the chat (8, 40 and 200 turns of the same kind cost the same). An agentic turn can hold a hundred tool cards, so the page must not build the conversation again without a reason:
  - **A letter does not render the page** (see Input Box above). Put nothing that changes with every key into the page's state.
  - **The conversation is one memo** (`transcript` in `web/app/page.tsx`): a token count, a worker's heartbeat, a panel or the microphone's level renders the page around it and leaves it alone. Its dependency list is every name it reads: a name that is missing leaves an old value on screen, so `tests/test_hook_dependencies_web.py` runs the lint rule `react-hooks/exhaustive-deps` over it and over every other hook of the page. The page's handlers are new functions on every render, so the rows get lasting ones (`web/hooks/useLatestCallback.ts`).
  - **A message is parsed once** (`web/components/chat/ChatMarkdown.tsx`): a memo over its text, with the element components built once per colour scheme outside it.
  - **The timeline reads the layout when its steps or its size change**, never on every render (`TurnActionsTimeline`: the effect's list and a `ResizeObserver`).
  - **No component is defined inside the page's body.** It would be a new one on every render, and everything it drew would be taken down and set up again (`web/components/chat/ChatImage.tsx` was one).
  - **Boundary:** a frame that changes a message (the streamed answer) still builds all rows on screen again; the messages that did not change skip the parsing.
- **Measuring it**: `scripts/typing_latency_probe.py` types into the built page in a headless browser, with a synthetic chat of the shape measured in long agentic chats (305 tool cards in the last eight turns), and prints the time per key, the main thread's work, and, with `--rate 10`, how far the letters trail behind the keys of somebody who does not wait for them. It serves the export itself and needs no running VAF. Medians:

  | Chat and condition | Before: script per key | Now | Before: letters behind the keys | Now |
  |---|---|---|---|---|
  | 826 messages, idle, empty box | 101 ms | 0.4 ms | 112 ms | 15 ms |
  | the same, 5,000 characters in the box | 99 ms | 0.5 ms | 111 ms | 15 ms |
  | the same, 12.5 `stats` frames a second | 432 ms | 0.5 ms | 240 ms | 15 ms |
  | the same, 12.5 streamed answer frames a second | 454 ms | 6 ms | 256 ms | 15 ms |
  | the same, processor slowed to a sixth, idle | 886 ms | 3 ms | 919 ms | 12 ms |
  | the same, processor slowed to a sixth, streamed answer | 2,329 ms | 474 ms | 925 ms | 274 ms |
  | 1,426 messages (7.2 MB), ten keys a second for 30 s | | | 7 s after 5 s, up to 29 s | 13 ms throughout |

  Chromium, one machine; 15 ms is the wait for the next frame. The text in the box never set the cost: what made a long message slower and slower to write was that a key cost more than the pause between two keys. The streamed answer on a slow device is the boundary named above.

### Loading states

- **Nothing enters with an animation.** A Settings tab, a panel or a transcript appears at once, the same way as every other one; there is no slide or fade on a tab switch. The dialog's own opening zoom and small in-place disclosures (a field that unfolds under its switch) are not tab switches and keep their motion.
- **A region waiting for its first data shows the shared placeholder**, `web/components/ui/Skeleton.tsx` (`Skeleton`, `SkeletonBar`, `SkeletonRows`): grey bars in the shape and at the height of what is coming, so nothing below it moves when the data lands. A section whose title is known before its data keeps its real card and title and puts the placeholder in its body, so the settings search finds it while it loads. The placeholder's box is positioned, so its screen-reader line stays inside it: an absolutely positioned line would otherwise belong to the Settings window's frame, make that frame scrollable, and a search jump while a section loads would slide the whole window instead of the pane. Each placeholder's height is the measured height of its loaded content in the common state, with a `max-md:` value where a phone differs by more than 32 px, and a comment beside the class says so. Where long fixed explanations decide the height and the languages differ by more than that (the Certificate section: 55 px taller in German), the placeholder draws those texts for real and uses bars only for what the answer fills in.
- **It never flashes.** The placeholder holds its space from the first frame but becomes visible only after 180 ms (`.vaf-skel` in `globals.css`, pure CSS, no timer), so a load that answers sooner shows nothing at all.
- **It pulses in opacity only** (`.vaf-skel-bar`, `skelPulse`): no shimmer, no gradient, no moving band, per the repaint rule in `globals.css`. With reduced motion it holds still.
- **Screen readers hear one status line**: the placeholder is `role="status"` with a short label (the section's own loading text, else `common.loading`), and its shapes are hidden.
- **In the chat**: the conversation on its way, the session list and the session check use the same primitive (see section 2b), and the composer stays at the bottom while a history loads (see Input Box).
- **A refetch keeps the data on screen.** The placeholder stands only while there is no data yet; going back to a tab, or reloading a list that is already shown, keeps what is there. Fields that stay editable during such a refetch win over it: Persona's name, symbol and soul and the date and time fields count the person's edits (and the answers of their saves), and an answer that lands after an edit or a save began is dropped, because it was read before it (each edit is saved by its own request).
- **A chat that cannot be opened says why at once.** The placeholder of the conversation ends with the server's refusal, and an amber line above the message box (`ComposerNotice`, `data-chat-open-notice`) says whether the chat is not yours, is gone, or cannot be read. The welcome of a new chat does not appear under it, and messages the page kept of that chat stay on screen. The line shows only in the refused chat, or, after a reconnect that could not open the chat again, in the newest chat the page shows instead; it goes when you open another chat. The 15-second limit stays for a server that says nothing.
- **A first load that fails ends the placeholder.** The section says it could not load, with its retry or refresh button, instead of a placeholder that pulses forever (Usage: "Token usage could not be loaded." and Refresh, also for an account whose earlier answer had no calls). The chat's 15 s guard runs from the latest history request: every request (a switch, the first session list, a proactive message that adopts a chat while none is open) goes through one helper in `page.tsx` (`requestHistory`) that restarts it.
- **Not loading states:** a spinner on a button that is doing something (checking a key, refreshing models), live status chips (a connection being checked), and a list that refetches with its rows on screen.
- **Sections that may vanish.** SSH and FTP are hidden for an account without that tool, and Remote access and Certificate for a non-admin. They show the placeholder until the answer says so, then collapse; that only happens below the fold of a long tab.
- **Out of scope so far:** the windows outside the chat and Settings (the inbox, the file viewers, Notifications) and canvases with no predictable shape (the memory graph).

### Error Handling

- **Connection Loss**: Status indicator shows "disconnected"
- **Reconnection**: Manual page refresh required
- **Invalid Messages**: Silently caught and logged to console
- **Refusals from the server**: when the server refuses a change over the socket (the tool, skill, workflow and MCP editors, trusted sources, a model preview or download, an automation, speech input), the page says the reason by the refusal's `code` in the interface language (`web/lib/wsRefusal.ts`, the `wsRefusal` catalogue). For the codes whose server text names the particular reason (`invalid_command`, `not_found`, `conflict`, `unavailable`, `blocked`, `failed`) the server's own text follows as the detail; for `access_denied`, `admin_required` and `busy` it would only repeat the code and is left out. An unknown code or none (an older server, the result of a connection test) shows the server's text as sent. The skill editor offers the security override only for a refusal coded `blocked`.

### Security

- **CORS**: no origin is admitted by default; the pages are same-origin with the API. Only the development server's origin, named by `VAF_WEB_UI_DEV_ORIGIN`, is admitted ([NETWORK_FEATURES.md](../setup/NETWORK_FEATURES.md#cors-configuration)).
- **The sign-in page** (`web/app/login/page.tsx`): the code step also takes a backup code and says there what to do when phone and codes are gone. Whoever signs in with a password an administrator set chooses an own one before the session exists (`password_change_required`, `/api/auth/choose-password`); the user editor shows under Password that this is still due. After a sign-out in this browser the page does not say that the session ended (`web/lib/ownSignOut.ts`).
- **Authentication**: The dashboard treats `GET /api/auth/me` as the source of truth for a valid session (JWT in `Authorization: Bearer` and/or `vaf_token` cookie, validated server-side) and redirects to `/login` when that call is not OK.
- **The page gate (`vaf/harness/ui_bundle.py`)**: the server that serves the pages guards them by **the same questions the API asks** (signature, expiry, an access token, the second factor, the account and the session standing), **not by mere cookie presence**. So `/` without a valid session → `/login`, and `/login` with a valid one → `/`. A present cookie that does not stand is **actively cleared** by the gate (the browser cannot delete an httpOnly cookie itself); without this, an expired-but-present cookie used to fight the client (401 on `/` but a presence-only 307 from `/login`) and cause an infinite `/login ↔ /` redirect loop. It used to live in `web/proxy.ts` and checked the expiry alone, so a cookie whose session had ended still passed it; the backend (`/api/auth/me`, `/ws`) stays the authority, and the gate now agrees with it on every question. After a successful `/me` on the login page, the app uses a **full navigation** to `/` so session and assets align with the HTTPS entry point.
- **The cookie is the only credential (deliberate)**: the web UI keeps no token a script can read. Every call sends the HttpOnly `vaf_token` cookie and no `Authorization` header, the chat socket dials `/ws` with no token in the address, and no sign-in answer carries the session's token in JSON. The client and the server-side page gate therefore route on a **single authority**. Never re-add a token copy in the page's storage: a still-valid copy next to an expired cookie made `/` and `/login` disagree forever (the `/login ↔ /` navigation loop, live incident 2026-07-22), and any script in the page could read it. As a backstop, a `sessionStorage` circuit breaker (`vaf_login_bounce`) keeps the user on the login form after two bounces within 15 seconds instead of looping. The copy an older VAF left in local storage is removed on every page load (`HostnameNormalizer`).
- **Cookie lifetime = token lifetime**: the backend derives the `vaf_token` cookie's `max_age` from the JWT's own `exp` claim at the single place that sets the cookie (`_set_auth_cookie`/`_cookie_max_age_for` in `vaf/api/auth_routes.py`), so the cookie can never outlive the token it carries; the old hardcoded 30-day cookies are gone and `remember_me` no longer extends the session. This removes the cookie/token desync class behind the redirect loop structurally.
- **`GET /api/auth/me` (backend)**: When both `Authorization: Bearer` and `vaf_token` are present, the server tries the **Bearer token first**, then the cookie, so a stale cookie cannot shadow a valid in-memory token. This applies to the dashboard's session check; the login-page bounce deliberately sends no Bearer header (see above).
- **Origin scope note**: Auth state and the page's local storage (theme, language) can differ between `http://127.0.0.1:8001`, `http://127.0.0.1:8005` and `https://localhost:8443` because storage is origin-scoped (the cookie is per host, not per port). The desktop window moves between 8001 and 8005 when TLS is switched: on each address the theme and the language fall back to the defaults once (light, the browser's language) until they are set again in Settings.
- **Images in Markdown**: Markdown the UI shows is untrusted text (a reply the model wrote, a file an agent wrote, an attached document, a model card), and a browser fetches a picture the moment it is shown, so `![p](https://host/x.png?d=secret)` would send that address to a foreign server merely because someone looked at the reply. A picture in Markdown therefore loads only from this server's file lane `/api/file`, where the per-user file isolation holds; a sandbox path (`sandbox:/...`), a host path or a Windows path is sent there the same way a link is (see Links in Markdown). A picture keeps only the path and query of that address: the first `#` starts a fragment, which a picture drops, so a `#` inside a picture's file name is written `%23`. A file path that names a network share or a Windows device namespace (`\\host\share`, `//host/share`, `\\?\`, `\\.\`, `\??\`) is never an own picture: on Windows the server opening it is an SMB connection to that host, and the server refuses it too (`is_remote_path`, see the file routes in [USER_ISOLATION.md](../security/USER_ISOLATION.md)). Every other picture is a link to its address (new tab, `noopener noreferrer`, a picture icon kept on one line with the first letter of the label, an address that wraps anywhere, and on hover and for a screen reader the sentence `common.markdownPictureLink` in the page's language, "Picture on another server. Opens in a new tab.", with the full address under it on hover; labelled with its alt text or the address), and a picture inside a link becomes that link's text; links of the model card, which has no link style of its own, are underlined; any other scheme (`data:`, `blob:`, `javascript:`) shows only the alt text. VAF itself never writes a Markdown picture: pictures it means to show arrive as attachments, file chips or the screenshot strip. One decision serves every renderer (`ownImageSrc` in `web/lib/markdownImages.ts`): the one react-markdown wrapper `web/components/Markdown.tsx` (chat bubbles, the Code Viewer's preview, the model card) and the attached-document renderer of the Document Viewer (`renderMarkdownDocument`). The two frames that show Markdown (an attached `.md` document in the Document Viewer, a Markdown file in the Document Editor) also carry a policy of their own first in the head (`markdownFramePolicy`): `default-src 'none'`, pictures and media only from `<origin>/api/file` (an exact path, so no other request of this server can be triggered from the frame) and `data:`/`blob:`, styles inline and the light github-markdown-css sheet of the web build, by its exact path. It covers raw HTML in a Markdown file (`<img>`, `srcset`, `<video poster>`, CSS `url()`), which no Markdown rewrite sees; measured in headless Chromium, none of those fetched anything. A raw picture or video blocked this way shows as the browser's empty box (a broken-picture sign, a dark player), on purpose. An inline frame is the exception: the policy blocks its navigation, but Chromium still resolves the host and connects first (measured), so both document renderers drop raw `iframe`, `frame`, `frameset`, `object`, `embed`, `applet`, `portal`, `link`, `meta` and `base` before the frame sees them (`stripRawEmbeds`, repeated until nothing changes). In the Document Viewer a remote picture's link carries the same picture icon, drawn inline and kept on one line with the label's first character. A `.md` attachment that holds a whole HTML document is still rendered as Markdown under this policy, never as an HTML document without it. The Document Editor keeps pictures as written, because a save writes its markup back into the file; there the frame policy alone blocks foreign pictures. It drops the raw embeds too, which costs the file nothing: the save's conversion back to Markdown (`markdownify`) drops those elements anyway (measured; an inline frame between two spaces leaves one, and an iframe left unclosed no longer takes the text after it with it). Its PDF export copies the document into the app's own page, where the frame's policy does not hold, so for a Markdown file that copy keeps only own sources (`sanitizeDocumentCopy` with `ownSourcesOnly`, decided by `ownSourceValue`): a `src` is rewritten to the file lane's own address, so no other route of this server is fetched, and an `img` keeps an inline `data:` picture; no `srcset`, `poster`, `background` or other fetching attribute; a link target only on a link or inside the document (`#id`); and in every attribute, not only `style` (SVG's `mask`, `clip-path`, `fill`, `stroke`, `filter`, `marker-*` and `cursor` are read as CSS, and Chromium fetched them), a `url()` only when it points inside the document, nothing with a CSS escape that could spell one; the desktop window's PDF takes the frame's whole document, policy included. The policy stays with a frame across `document.open()` (measured), which is safe because the editor is mounted once per file. NAMED BOUNDARY: the page policy is still report-only (see the CSP paragraph in [NETWORK_FEATURES.md](../setup/NETWORK_FEATURES.md)), and the HTML Viewer, HTML documents and office documents keep loading remote resources: they are documents and site previews, not Markdown. The rule is pinned by `tests/test_markdown_images_web.py`, which also allows `react-markdown` and `remark-gfm` to be imported only by the wrapper and `marked` only by the module. The research report's cleaner (`sanitizeUntrustedHtml`) and the document copy also drop the `background` attribute, a picture the browser fetched from a table, row or cell (measured); pinned by `tests/test_web_untrusted_html_frames.py`.
- **Links in Markdown**: a link in Markdown the wrapper renders (chat bubbles, the Code Viewer's preview, the model card) to a sandbox path (`sandbox:/...`), a host path (`/...`) or a Windows path (`C:\...`, `C:/...`) opens the file through `/api/file`, where the per-user file isolation decides; the server answers with the file as a download, so it is never rendered on the app's origin. One decision maps it, `normalizeDownloadHref` in `web/lib/markdownImages.ts`, the same one an own picture goes through: a sandbox path stays absolute with one leading slash (relative, the server would resolve it against its own working directory) and is never spelled as a share (`sandbox://host/s` is `/host/s`); both Markdown libraries percent-encode a destination (`C:\x` arrives as `C:%5Cx`), so the path is decoded before it is sent, and a name with spaces or umlauts reaches the right file. It is decoded exactly once, so a file whose name literally holds a valid escape (`b%41.csv`) is reached with that escape itself escaped (`b%2541.csv`). The first `#` starts the fragment, as in any address: `report.pdf#page=2` opens `report.pdf` with `#page=2` after the file lane's address, and a `#` inside a file name is written `%23` (`C%23.md`); both Markdown libraries hand a `#` over as written and keep `%23`. A link already on `/api/file` is kept as it is. Web links, `mailto:`, page anchors, relative links and a protocol-relative `//host/x` (which a browser reads as another host) are unchanged. The wrapper does the mapping in react-markdown's `urlTransform` and passes every result through react-markdown's own filter (`defaultUrlTransform`), which by itself empties every unknown scheme, `sandbox:` and a drive letter included, before any component sees the address; so every other scheme (`javascript:`, `data:`, `vbscript:`, `file:`, `blob:`, `SANDBOX:`) still renders without a target. The chat's own link component takes the address as it comes. A sandbox path that exists only inside the container (`sandbox:/mnt/data/...`) does not open: the file is not on this machine. Pinned by `tests/test_markdown_images_web.py`.
- **VAF's own file link in a reply**: the coding agent and the workflow engine name their folder and files with a terminal link (`[link=file:///path]/path[/link]`, `file_link` in `vaf/core/terminal_text.py`). A reply that repeats it shows the path as plain text, while it streams and in the saved chat: the browser bridge (`WebInterface.emit_agent_message`, `emit_agent_message_append` for an assistant message, `emit_message_complete`) and the stored copies (`_clean_for_session`, `_clean_drain_text` and the drain's fallback message in `vaf/core/headless_runner.py`, an automation's result in `vaf/core/automation.py` and a question the agent asks in the chat in `vaf/core/thinking_mode.py`) pass the text through `own_links_as_labels`, which turns only that link into its path and keeps every other character, so `arr[i]`, a Markdown link and a task list's `[x]` stay as written. It is deliberately not a link: its shape does not prove VAF wrote it (any text can write it), the main one names the project folder, which `/api/file` does not serve, and the files the coding agent writes already arrive as download chips. Any other link, a foreign address or a label that is not the path the link opens, stays as written with its address visible. A reply that puts the link inside the parentheses of a Markdown link or picture gets the path as that link's address, which is then an ordinary file link: it opens through `/api/file`, where the server's file check decides, exactly as a Markdown link to that path written directly does (see Links in Markdown). While a reply streams, a link shows as its markup until its closing `[/link]` arrives. A chat reloaded in the browser shows the same: the transcript projection (`_stored_reply_text` in `vaf/harness/web_server.py`) turns the link of a chat saved before the stored copies converted it into its path too, and keeps every other bracket. NAMED BOUNDARIES: the tool card's Output shows a tool's raw result as the model received it, markup included; the Veyllo App room's lines (the tasks sent to the app's agent and its answers) are stored as they were exchanged. Pinned by `tests/test_own_link_outside_terminal.py`.

## Troubleshooting

### Web UI Not Starting

**Check**:
1. Backend/proxy status: `vaf server status`, and `vaf server ui show` for the folder served and whether it is built
2. The backend reachable (`http://localhost:8001` in local mode, `http://localhost:8005` on this machine or `https://localhost:8443` in TLS/network mode)
3. A page that says the web interface is not built or could not be built names the cause: usually npm missing (`npm --version`) or a failed `npm run build`

**Logs**: `logs/web_build_<date>.log` (the build), the server log for the rest

### Server not reachable (full-screen message)

When the backend is down or unreachable, the Web UI shows a full-screen message: *"Server unreachable. Make sure VAF is running (e.g. \"vaf start\")."* with a **Try again** button. This appears when the initial auth/health check fails (for example VAF not started, proxy/backend not reachable, or TLS endpoint unavailable).

**What to do**: Start VAF (`vaf start` or `vaf tray`, or the app's own icon; plain `vaf run` is the terminal app and serves no web UI). Ensure backend/proxy ports are free, then click **Try again** or refresh the page.

### `Bad Gateway` on `https://…:8443` (including `/login`)

The integrated HTTPS proxy forwards every request, pages included, to the backend's internal channel on `http://127.0.0.1:8005`. If the backend is still starting or was restarted (a network settings change restarts it), the proxy returns **502** with body `Bad Gateway`. Wait a few seconds, then reload.

### WebSocket Connection Failed

**Causes**:
- Backend not running
- Port 8001 blocked by firewall
- Browser security restrictions

**Solution**: Check browser console for errors, verify backend is running

### Messages Not Appearing

**Causes**:
- Session mismatch (switched sessions during response)
- WebSocket disconnected
- Message filtering (e.g., "Agent Thinking..." is intentionally hidden)

**Solution**: Refresh page, check connection status

## Session Workspace Window (file browser)

Every open chat shows a slim workspace chip above the input field - leftmost element of the indicator bar (RAG/token displays stay on the right; the bar mirrors the input row geometry so nothing sticks out beyond the input field). It is a standing "this chat has its own workspace" affordance, not a "you already saved something" indicator: opening a chat creates its (empty) workspace folder right away, so the chip appears immediately, before any file, upload, or agent output ever lands in it. Clicking it opens a centered window in Context-Window size with an explorer-style file browser: a Back button with navigation history, a clickable address bar (which covers "up one level", so there is no separate Up button), and an icon grid (folder and file tiles) - empty at first, same as any other folder.

Files and folders can be deleted from the tile hover actions; a confirmation dialog inside the window warns before anything is removed (folders delete recursively with their item count shown). `POST /api/session/workspace/delete` enforces the same ownership and boundary rules as browsing: targets must stay inside the workspace root, the root itself cannot be deleted, traversal names are rejected.

- **Root = the chat's own folder** (`VAF_Projects/<uid[:8]>/<session_id>/`), which can contain several project folders; legacy sessions fall back to their single project directory. Resolution lives in `_resolve_session_workspace` (`vaf/harness/web_server.py`), which takes a `create` flag: `GET /api/session/workspace`, the upload endpoint and the new-folder endpoint pass `create=True` (opening a chat, or saving into it, always has somewhere to write); browsing or deleting a specific entry inside an already-known workspace stays read-only (`create=False`, the default) and never conjures a folder into existence just to fail a lookup inside it.
- **Deleting a chat cleans up an unused workspace.** `SessionManager.delete()` (`vaf/core/session.py`) removes the chat's workspace folder too, but ONLY when it is still empty at that point (no visible files or folders, ignoring dotfiles like the channel label below) - a workspace that was actually used for real output is never touched by deleting the chat; only the session record goes away and the files stay on disk. When the folder DOES survive, the chat's title is written into the workspace label first (`_preserve_workspace_title`, unless the user already set one via Rename - an explicit rename always wins), so the orphaned folder keeps a human name in the Data Explorer instead of showing the raw session-id folder name (the title lives in the session record, which is about to be deleted). This is what keeps eager creation from littering `VAF_Projects` with abandoned empty directories. Two safety rails on that emptiness decision: while a sub-agent or workflow is still running (or pending) for the session, workspace removal is skipped entirely - "empty right now" says nothing when a live run may drop its first output file between the check and the rmtree; and the recursive emptiness walk passes `onerror=raise`, because `os.walk`'s default silently skips unreadable subdirectories (a permission-denied subtree full of files would otherwise read as "empty" and be deleted - anything that cannot be fully inspected is kept).
- **In-chat image uploads** are stored here too, under `attachments/`, and emit a `file_created` event.
- **Navigation:** folders open on click, a breadcrumb and a `..` row navigate back. Browsing is strictly confined to the chat folder - `subpath` values are resolved server-side against the workspace root and escapes are rejected with 400 (`_resolve_workspace_subdir`, which decides containment through `vaf.contained_path` on resolved paths, so a symlink inside the workspace does not lead out of it). A `subpath` longer than 4096 characters is a 400 before anything resolves, and a folder too long for the disk once joined to the workspace is a 404.
- **Download** per file via the existing `GET /api/file?path=...` endpoint; file rows are draggable out of the browser (Chromium `DownloadURL`).
- **Upload** via the footer button (multi-select) or by dropping files anywhere into the list - they land in the currently open folder. Sent as base64 JSON to `POST /api/session/workspace/upload` (25 MB cap, filename sanitized).
- **New folder:** `POST /api/session/workspace/mkdir` creates one folder inside the currently browsed subpath (same jail, name validated like an upload filename: basename only, no dotfiles; duplicates answer 409). Consumed by the idle Coder window's Explorer context menu and by the workspace window's own right-click menu (`web/app/page.tsx`): right-clicking the file area offers "New folder" (rendered as a draft tile in the grid; Enter creates, Escape cancels, a navigation dismisses it) and "Upload files"; right-clicking a folder tile adds "Open folder" and "Delete folder".
- **What was refused is said in the window.** An upload handles each file on its own: one that is refused, cannot be read, is over 25 MB or comes after the tenth of one batch does not stop the others, and a strip under the header names each such file with its reason (at most three lines, then how many more). A refused rename shows there too. A refused delete keeps the confirmation dialog open with the reason in it; the dialog closes only on what was deleted. The reason is the server's own `detail` sentence, or a translated fallback (`web/lib/apiRefusal.ts`). The strip goes away with its close button, a new upload or rename, and every navigation. If the window was closed before the answer came, the page's toast says it.
- **Leaving the window:** Escape steps back one level, innermost first: the delete confirmation, then the right-click menu, then a half-typed folder name, then the search box in the index view, then the window itself. It goes through the shared Escape registry (see the Escape section), so one press dismisses one layer and never something behind the window; while a delete is actually running Escape is ignored, matching the greyed-out Cancel. Closing the window, by Escape or by the X or by clicking a file open, resets it through one shared path (`closeWorkspaceModal`): view, search, legend, navigation history, the dismissable layers and which workspace was being viewed. Without that reset the chip reopened the LAST VIEWED workspace, because it refreshes without naming a session, so a chat's own folder button could show another chat's files.
- **Data source:** `GET /api/session/workspace?sessionId=...&subpath=...` lists non-hidden folders (with item counts) and files (size, modified).
- **User isolation:** every one of these endpoints verifies session ownership (`metadata.user_scope_id` vs. the requesting user; local admin exempt; a session with NO recorded scope is admin-only, same policy as the WebSocket gate) and `GET /api/file` refuses downloads from another user's `VAF_Projects/<uid[:8]>/` subtree - see `docs/security/USER_ISOLATION.md`.
- **Live refresh:** chip and window refresh on session switch, on every `file_created` event and after uploads.

This matters most when VAF runs as a server: the browser is then the only way to get files in and out of the workspace.

### The account window (Settings, Users)

A click on an account in the user table shows its role and state, when it was last active, and the tools and
workflows it may use, read from the stored lists by the rules of the picker (`StoredAccess` in
`web/components/SettingsModal.tsx`, `ticked` and `emptyListMeaning` in `web/lib/accessPresets.ts`): the
names, workflows by their title, or one sentence for a list without a limit or with nothing in it. An
administrator has one sentence and no lists. Nothing is changed here; that is what "Edit user" is for.
A long name wraps in the header of this window and of the user editor, which grows with it, and the
badges move to a second line, so the close button stays inside. On a phone the buttons at the bottom
of both windows wrap too. Guarded by `tests/test_user_detail_web.py`.

### Central Data Explorer (all workspaces)

The workspace window's index view lists ALL of the requesting user's workspaces (`GET /api/workspaces`, security model in `docs/security/USER_ISOLATION.md`). Its visual language, implemented in the index grid in `web/app/page.tsx` (its words are the `workspaceWindow` catalogue; an answer of 503 shows the server's reason in the place of the empty list, or above the one listed before, until an answer comes; the chat's own folder view does the same):

- **Amber folder icon** = workspace of a live chat. **Gray folder icon + "chat deleted" badge** = an orphaned workspace: the chat was deleted, its files were kept (only the attachments go, once the chat is gone for good). A **green dot** marks the currently open chat's workspace.
- **Display name precedence** (`resolve_workspace_display_name`): user-set label (Rename) > live chat title > raw folder name (the session id, or for a messenger or mail chat its beginning and a hash). Because delete-time title preservation (above) writes the title into the label, orphans normally keep their chat's name; a raw session-id name only appears for orphans created before that behavior existed.
- **Sort order**: one flat list, live chats first, orphans at the end (each group alphabetical by display name). Deliberately NOT two sections - server-side sort in `list_my_workspaces` (`vaf/harness/web_server.py`).
- **Info button** in the header toggles a legend panel explaining exactly these signals (an explicit panel, not a hover tooltip, so it works on touch). Rename changes only the display label; Delete removes the folder and its files permanently (confirmation dialog).
- **Search** (input in the window header, index view only): workspace names filter instantly client-side; from 2 characters the same query also runs a debounced server search (`GET /api/workspaces/search`, `_search_one_workspace` in `vaf/harness/web_server.py`) over file/folder NAMES and text-file CONTENTS inside the caller's own workspaces. A tile stays visible when its name matches OR the server found matching files; matched paths render under the tile (snippet in the tooltip). The query is the only client input, never a path, so the per-user root scoping is the boundary; on top of that:
  - **Symlink containment (user-isolation critical):** file CONTENTS are read only when the file's real path stays inside the workspace root. `os.walk` runs with `followlinks=False` (symlinked directories are never descended), and a symlinked FILE that escapes the workspace (an agent/coder can create files here, so a user could plant one pointing at another user's `VAF_Projects` file or any host file) is never opened for content - it can still match by NAME, which is a no-leak. The top-level walk also skips any workspace entry that is a symlink escaping the user's root.
  - **Bounded on every axis:** per workspace 5 hits, 400 content files, an entry (dir+file) breadth cap, depth 6, 1 MB per file; binary files (NUL in the first 8 KB) match by name only; dotfiles skipped. On top of the per-workspace caps a whole-request budget (wall-clock deadline plus total files-read and entries-visited across ALL of the user's workspaces) stops the walk on the shared thread pool, so a crafted wide/deep tree cannot monopolize it (each debounced keystroke fires a fresh search).
  - Stale responses are dropped via a sequence counter that is bumped on every change including clearing the box, so an in-flight response can never paint match chips under an emptied search field.

## Future Enhancements

Potential improvements:
- File upload support (Paperclip button currently placeholder)
- Multi-user support with authentication
- Persistent WebSocket reconnection
- Message search and filtering
- Export conversation history
- Mobile-responsive design improvements
