# WebUI WebSocket Flow & Debugging

This document explains how the WebUI connects to the backend over WebSocket, how session
scoping works, and how to debug missing responses. It is intended to prevent regressions
like "no answers shown in WebUI while CLI works."

If you build a web interface of your own, read [BUILD_YOUR_OWN_UI.md](../BUILD_YOUR_OWN_UI.md) first: it
has the messages a chat page needs, with their fields and the rules a page must keep, on one page.
This document has every message and how VAF's own page handles them.

## Architecture Overview

```mermaid
flowchart TB
    subgraph WebUI
        FE_WS[WebSocket Client]
        FE_State[currentSessionId]
        FE_Render[Message Renderer]
    end

    subgraph Backend
        WS_Server[FastAPI WebSocket /ws]
        WebIface[WebInterfaceManager]
        TaskQueue[TaskQueue]
        Scheduler[QueuePolicy(legacy or weighted_fair)]
        Agent[Headless Agent Worker(s)]
    end

    FE_WS -->|"chat + sessionId"| WS_Server
    WS_Server -->|"tq.add(session_id,input,metadata)"| TaskQueue
    TaskQueue --> Scheduler
    Scheduler -->|"tq.get(worker_id)"| Agent
    Agent -->|"emit_agent_message"| WebIface
    WebIface -->|"sessionId tag + WS send"| FE_WS
    FE_WS --> FE_Render
```

## The second WebSocket: agent rooms

`/ws` is the browser's socket and everything below is about it. There is now a second
one, `/ws/a2a/{room_id}`, for agents rather than people, and the two share nothing on
purpose - so a reader of this document does not have to wonder which rules apply where.

| | `/ws` (this document) | `/ws/a2a/{room_id}` |
|---|---|---|
| Who connects | a browser, the desktop shell | an agent, possibly not VAF and possibly on another machine |
| Credential | access token, or the `vaf_token` cookie. A socket without either is refused, also from this machine. With Local Network on, an EXPIRED token from this machine counts as the local admin's, so the desktop is not locked out of its own chats | an access token or a single-use join ticket, in the query string. NO fallback: no credential means no connection |
| Identity storage | `manager.set_connection_user`, the table every ownership check reads | nothing. A room peer is never filed where a browser is looked up |
| Origin | judged BEFORE the credential by `ForeignOriginGuard`: a handshake whose `Origin` is not VAF's own page (a page on another localhost port gets the cookie too, as the same site) is closed with 4003 before accept, in every mode | the same guard. An agent sends no `Origin` and is not judged; a web page from another origin is refused |
| On accept | `manager.connect()`: appended to `active_connections`, sent `state_full`, counted by the tray | `websocket.accept()` alone |
| Carried by the proxy | `WebSocketRoute("/ws")` | `WebSocketRoute("/ws/a2a/{room_id})`, and the relay carries the PATH through against an allowlist |
| What it speaks | the message types below | the A2A frame, see the room modules under `vaf/core/a2a/` |

A third socket, `/api/app-link`, carries the Veyllo App's direct path: binary frames with the
bytes of a TLS session that ends in VAF, no credential, no cookie and no fallback for this
machine; the relay's allowlist carries it, and the device certificate inside decides
(`vaf/api/app_link_routes.py`, [VEYLLO_APP.md](../integrations/VEYLLO_APP.md)).

Three things about the proxy are worth knowing before adding another socket, because each
failed in a way that looked like success:

- Starlette's catch-all route matches HTTP scopes only, so a websocket path with no
  explicit `WebSocketRoute` is answered with **HTTP 403 at the handshake**. It never
  reaches the backend, and it never appears in the backend's logs.
- The relay used to hardcode the backend path. A new route registered without also
  carrying the path through would have opened, exchanged frames, and been answered by
  the WebUI handler.
- The relay dials the backend before it accepts the device, and accepts only once the
  backend accepted the relayed handshake. A handshake the backend refuses before accept
  fails at the device's handshake too (HTTP 403, as on the desktop's 8005); it used to open
  on the device and close with 1000, a socket that seemed to work. A route that accepts
  first and refuses in-band (the room socket, the VNC stream) still opens on the device.

Neither is visible on the developer's desktop, which is handed `ws://127.0.0.1:8005`
directly and never passes through the proxy at all. **A new socket is tested over
`wss://` on the proxy port or it is not tested.**

## Connection Sequence (Happy Path)

1. WebUI opens its WebSocket. Any HTTPS page, and an HTTP page on port 80 or with no explicit port in its URL, dials its own origin (`/ws`): it came through a proxy, and the integrated one relays `/ws` itself. Asking the server instead would name the port the proxy bound, which is not the port the browser dialled once a port forward, a NAT or a load balancer sits in between (measured: a page on a forwarded `:18443` dialled `:8443` and never connected). Every other page asks `/api/network/ws-config`, which names the backend's plain local port (`frontend_port()` in `vaf/network/binding.py`): `ws://<host>:8001/ws` when TLS is off, and plain `ws://127.0.0.1:8005/ws` for the local desktop while TLS is on (it loads `http://127.0.0.1:8005`, which the backend serves itself, and cannot use the proxy's self-signed cert). Pinned by `tests/test_ws_config.py`.
2. Backend sends `auth_state` first, before anything else on that connection (`{authenticated, accountId, username, role, protocolVersion, chatFields}`; `accountId` is the account the ownership checks use: the token's scope, or the local admin's for an expired token from this machine; `protocolVersion` is the version of this protocol, see [Version, registry and errors](#version-registry-and-errors); `chatFields` names the optional `chat` fields this connection may use), then `session_list` and then `history_update` (auto-load latest session, marked `autoLoad: true`; the first CONVERSATION of the list, `first_conversation_id`, never the Veyllo App room's row or an agent room's, which name no session) followed by that chat's `live_replay` and, when the chat waits for an answer, its open question (`gate_required`). A page that already shows a chat (a reconnect) ignores the auto-loaded one and sends `load_session` for its own chat.
3. Frontend sets `currentSessionId` and starts sending `chat` messages with session ID.
4. Backend queues the task with metadata (`origin_channel`, `task_class`, `enqueue_session_id`).
5. Headless agent processes and streams `agent_message_update`.
6. Frontend renders the assistant response and the `<think>` block if present.

## WebSocket Authentication

Who may connect at all is decided before any socket handler runs. `AdmissionGuard`
(`vaf/network/admission.py`, run by `NetworkModeLayers` in `vaf/auth/middleware.py`) is pure ASGI
and judges the handshake of EVERY WebSocket route, `/ws`, the room socket `/ws/a2a/{room_id}` and
the interactive browser's stream alike: in network mode a client outside the admitted networks
(`inbound_policy()`), with Local Network off any client that is not this machine, is closed with
`4003` before accept and recorded as `ip_blocked`. The HTTPS door applies the same rule to the
handshakes it relays (`ByLocalNetwork` in `vaf/network/admission.py`), so with Local Network off a
device on the LAN is closed there already. Starlette's `BaseHTTPMiddleware` never sees
websocket-scope connections, so the address check used to be a `BaseHTTPMiddleware` that judged
no socket at all: only `/ws` checked the address itself, and the room socket and the browser
stream checked none.

The `/ws` endpoint (`websocket_endpoint` in `vaf/harness/web_server.py`) then authenticates **inside
the handler**, not via the HTTP `AuthMiddleware`, for the same reason. The token is read from the
`?token=<jwt>` query param (a program's own token) or the HttpOnly `vaf_token` cookie, which is
all the web UI sends: it dials `/ws` with no token in the address, and keeps no copy of the
token a script could read.

**A client that is not a browser.** The terminal app attached to the service
(`vaf run` while it runs, `vaf/harness/ws_client.py`) dials this machine's own address of the server
(`parent_relay.internal_api_base()`: 8001, or the plain 8005 while TLS is on) and sends its
token as the `vaf_token` cookie, never in the address, and no `Origin`, so the origin guard
does not judge it (a request without browser marks). Its token is minted in the terminal after
the terminal's door (`sessions.mint_terminal_token`, 12 hours) and carries the `this_machine`
claim, so a copy presented from another address is refused. It refuses a first frame that is
not `auth_state` with `authenticated: true` and its own `protocolVersion`, ignores the
auto-loaded chat (`autoLoad: true`) and sends `load_session` or `new_session` for the chat it
shows. A client that asks for a new chat must not take the first `history_update` for the
answer: that one is the auto-loaded chat. When any other `history_update` is of a chat it does
not show and no switch is open, it asks for the chat on its screen again (see `history_update`).
It sends `save_config` with single keys, never the whole configuration and never an API key: the
provider and its model after it wrote them itself, so that the service's agents reload, and the
settings those agents hold as a copy. `config_saved` names no request, so it goes to the oldest
one unanswered, also after its wait ran out.
It sends `get_tools` for its tool list and shows the `tools_list` that answers it, not
the one every connection gets first. It sends `stop_generation` (no `scope`) for the chat it shows only while a turn runs
there, since a stop also drops the messages queued for the chat, a browser's included,
and it treats `generation_stopped` as the acknowledgement it is, not the turn's end: the
stopped turn's own `message_complete` still follows. It names each message it sends
(`client_id` on `chat`), learns the turn the message became from `chat_queued`, and ends the
message with that turn's `message_complete` or `turn_left_queue`, whichever comes first;
another turn's end ends none of its messages. With each message go the folder the terminal
was started in and the files the message names (`workFolder` and `atFiles`, when `chatFields`
in the greeting offers them). From a server older than `chat_queued` it takes
each `message_complete` for the end of its oldest message. It matches an `access_denied` to its
request by `command` (the oldest outstanding request of that type), and falls back to the
oldest-request order only for a frame without one, from a server older than that field.
**Which refusal a client sees:** the handler closes with `4001`/`4003` BEFORE it accepts,
and a close before the accept reaches the client as an HTTP `403` at the handshake, as does
the admission layer's refusal of an address it does not admit. So the terminal reports a
refused sign-in from the `403` (measured against the real handler); the close codes reach a
client only from a server that closes after accepting.
**When its connection ends** it connects again by itself, on its own rules rather than the browser's
(below): at once, then every second, after a minute every five seconds, with the same token and only
while the service's own process listens on the port. HTTP `403`, `4001`, `4003`, a first frame that
is not a signed-in `auth_state`, another `protocolVersion` and another `accountId` than the first
connection's (or none any more) end that for good; every other failure is tried again. It sends `load_session` for the chat on its screen (the `autoLoad` one is ignored
again) and reads from that `history_update` what became of its open messages, by `turnId`: answered
when an `assistant` entry has it, still open when only a `user` entry has it and `isActive` is true
in the same process, cut off when none has it. It sends no message a second time.

**Trust model.** Localhost (loopback: `127.0.0.1`, `::1`, `binding.is_localhost`, the same rule
the HTTP localhost bypass uses) is trusted. In **network mode** (`local_network_enabled=true`) a
non-localhost client must come from an admitted network, present a valid `access` JWT, and have
passed 2FA (an admin on localhost is the exception). With Local Network off a socket needs such a
token too, without that exception. Every token names its account by `user_scope_id` and `username`.

**Gating (first match wins):**

| Condition | Result |
|-----------|--------|
| Network disabled + non-localhost IP | reject - close `4003` (`AdmissionGuard`, before the handler) |
| Network disabled + localhost, missing/invalid token | reject - close `4001` |
| Network enabled + an address outside the admitted networks | reject - close `4003` (`AdmissionGuard`, before the handler; `ip_blocked`) |
| Network enabled + no token | reject - close `4001` |
| Token EXPIRED, from **localhost** | accept - fall through to the local-admin floor below (see the note) |
| Token expired (non-localhost) / token invalid (any origin) | reject - close `4001` |
| Token from before the second factor, Network disabled | reject - close `4003` |
| Token from before the second factor, Network enabled (and not admin+localhost) | reject - close `4003` |
| Account deactivated, deleted or demoted, or the token's session ended (logout, password change, admin reset, deactivation; `vaf/auth/sessions.py`) | reject - close `4001` |
| Token accepted, but it names no account (`user_scope_id` or `username` missing), from any origin | reject - close `4001` |
| Auth-phase error (secret/import/other) for a **non-localhost** client | reject - close `4003` (fail-closed) |
| Network enabled, and the check whether the account still stands fails itself, from any origin | reject - close `4003` (fail-closed). A database that is down is no such failure: the sign-in stands until it can be asked again |
| Auth success | `manager.connect` + `set_connection_user(user_scope_id, username, role)` |

Every rejected NETWORK handshake (`_emit_sec_ws` in `vaf/harness/web_server.py`) also emits a
`ws_rejected` security event into the security event log (admin-only `GET /api/security/events`,
mirrored human-readably into `security_<date>.log`); the trusted-localhost rejection paths in
network-disabled mode do not emit.

**Why an expired token from localhost is not a rejection.** A login on the machine itself is
valid for 30 days (one from another device for `local_network_jwt_expiry_hours`, 720 hours
by default, and it ends sooner after `local_network_session_idle_days` without use), and the
desktop window keeps the token it was given. Rejecting it here while the HTTP routes floor the same caller to the local admin
(`request_account` in `vaf/auth/caller.py`) put the two lanes in disagreement, and the disagreement
was a deadlock: the socket was refused, the client's `/api/auth/me` re-check answered `200`,
so it never routed to `/login` and retried forever - and with no client ever connected, the
tray's idle check shut the whole Docker stack down (live incident 2026-08-26, twice within
twenty minutes). An expired token from the machine itself is that machine's own former
login, so it now falls through with no user context and the localhost local-admin floor
further down decides. That is the only way there: a socket without a token is refused before,
from this machine too (measured: HTTP 403 at the handshake). A malformed or
forged token (whatever the decoder trips over) stays a hard reject from every origin, and non-localhost
clients keep the strict behaviour: expiry means log in again.

**Client reconnect (`web/app/page.tsx`).** The browser only opens `/ws` once `GET /api/auth/me` reports an
authenticated session, and reconnects with **exponential backoff + jitter (capped 30s)** rather than a fixed
interval. When a socket closes **without ever opening** - the handshake was rejected (`4001`/`4003`, e.g. an
expired token mid-session) - the client re-checks `/api/auth/me`; a `401`/`403` clears the token and routes
to `/login` instead of retrying. This stops a stale/expired token from hammering `/ws` once per reload. It holds
on the LAN too: the integrated proxy accepts a device's socket only after the backend accepted the relayed
handshake, so a refused handshake reaches the browser as one (it used to open and close with 1000, and a LAN
client whose session had ended reconnected with backoff instead of going to `/login`).

**Fail-closed guarantee.** A non-localhost connection is **never** established without a resolved
`user_scope_id`. RAG no longer treats a missing scope as global/admin: for an unscoped/`None` request
`RagPipeline.search()` returns `[]`, and `run_memory_search_sync` denies in server mode (and floors to
the local-admin scope in single-user mode), so an unscoped RAG query yields nothing rather than the
whole corpus. As a defense-in-depth guard the handler still closes (`4003`) any non-localhost client
that reaches the connect step without auth context (`user_context is None`), before `manager.connect`,
since `session.list()` would otherwise see no scope. A localhost
client whose auth phase hits a transient error still connects (trusted), so a desktop session is never
bricked by a transient secret/import failure. Note: an `Upgrade: websocket` header on a plain HTTP
request does **not** bypass HTTP auth - real WS handshakes are websocket-scope and never reach the HTTP
middleware, so that header is treated as a normal (authenticated) HTTP request.

On success, the connection's `user_scope_id` and role (from the JWT, via `set_connection_user`) scope
all subsequent RAG/memory/session/automation operations for that socket (see the per-user handlers
below).

## Session Scoping Rules

All updates are scoped by `sessionId`. The frontend **must** keep `currentSessionId`
in sync with backend session updates; otherwise the frontend will filter out messages.

Key rules:
- `chat` must include `sessionId`.
- WebSocket responses are tagged with `sessionId`.
- Frontend ignores messages where `data.sessionId !== currentSessionId`, **except**
  events that intentionally target other sessions: `session_list`, `history_update`,
  `session_unread`, and `agent_message_append`. These pass the
  cross-session filter so the UI can refresh lists, show an unread badge, or surface a
  proactive message instead of silently dropping it. Also whitelisted are the
  **terminal/bookkeeping events** `message_complete`, `generation_stopped`,
  `turn_left_queue` and the
  attachment index family (`attachment_indexing` / `attachment_indexed` /
  `attachment_index_error` / `attachment_index_cancelled`, and `sidebar_documents_denied`,
  which ends the indexing a refused attachment had started): their handlers write
  per-session state first and gate every visible mutation on the active session
  themselves. They must pass because a terminal event can race the user's switch away
  from its session; dropping it froze that session's client-side state at
  "generating" (or "indexing") with nothing left to ever clear it - the stop button
  then re-armed on every later visit to that chat.
- Passing the filter is only half of it: the event has to ARRIVE. A browser holds one
  subscription (the open chat), and a switch moves it, so a terminal event sent per
  subscription reached nobody once the user had left the chat (measured live: the
  completion of a backgrounded chat marked nothing unread). `message_complete` is
  therefore delivered to the session's subscribers AND to the owner's other
  connections - `TERMINAL_SESSION_EVENTS` and `session_event_coroutine` in
  `vaf/harness/web_interface.py`, the one decision both the in-process push and the
  `/api/subagent/stream` fallback take. `turn_left_queue` goes the other way: to the
  chat's subscribers and nobody else, also while a room's worker runs in the chat
  (`CHAT_ONLY_EVENTS`, the same two lanes), because one Stop can drop thousands of turns and
  the owner lane loads the chat's file per frame. A browser that shows another chat learns
  the state from `history_update.isActive` when it opens this one. The live stream itself (`agent_message_update`,
  `tool_update`, ...) stays per subscription: that is display isolation, and a chat
  the user is not looking at must not paint into the one they are.
- **A chat the browser left is still recorded, and replayed when it is opened again.**
  Because the live stream stays per subscription, a browser that switched from chat A to
  chat B receives nothing more about A (measured with a real `WebInterfaceManager`: of
  `agent_message_update`, `tool_update`, `coder_state`, `file_created`, `subagent_update` and
  `message_complete` emitted by A after the switch, only `message_complete` arrived). The
  stored transcript does not have the running turn either: the runner sends the turn's
  `message_complete` first and saves the chat afterwards. So the server keeps `LiveViewLedger` (`vaf/harness/live_view.py`,
  `WebInterfaceManager.live_view`), a per-chat record of the live events, written in
  `broadcast_to_session`, `broadcast_to_session_and_owner` and the room branches of
  `_push_session_update` and `/api/subagent/stream` (the lanes that bypass the first one),
  always BEFORE the send. It is coalesced, not a log, in three groups:
  - **turn**: `agent_message_update` (the last text of a round at the round's first place;
    an untagged stream starts a new entry after any other turn event), `clear_last_assistant`,
    `tool_update` (a start and an end per `toolId`; the event carries `turnId` like every
    other turn event), `file_created` (per path and turn) and the turn's end
    (`message_complete`, kept and replayed: a turn that ended but is
    not stored yet is drawn as ended, quietly). The group lives until the turn LEAVES THE
    QUEUE: the task queue publishes a `turn_left_queue` event (`{"turnId", "dropped"}`, for the
    turn's chat) exactly once for every chat turn (web and messenger alike, never a system
    command) that leaves it, synchronously and before the chat's next turn can start; the web
    interface's listener calls `WebInterfaceManager.turn_left_queue(session, turn)` for it and
    then sends the frame. That happens on the normal end (after the save) and on every other exit (a revoked account, a failed load, a refused or
    stopped turn, a turn a Stop dropped while it waited, a worker that died); only then do that turn's entries and prompt go, never those of the turn
    queued after it (an image upload it announced meanwhile stays). A stream event names the
    turn that runs now: a turn that left the queue never becomes current again (an async coder
    announces its files with its own, earlier turn id while the next turn runs, the drain its
    summary between turns), and any other new id takes over from the turn on record (one that
    died without leaving cleanly), whether or not it recorded a prompt (messenger turns,
    automations and wakes record none). Only the running turn's prompt is kept alive by the
    turn's events. Next to it, the prompt of each queued or running web turn,
    by turn id (`set_prompt` after `tq.add`, as typed, without the editor block; the
    regenerate re-ask too), at most 20 per chat; the prompt of a turn a Stop dropped leaves
    with its `turn_left_queue`;
    the runner also stores the turn id on the person's message (`metadata["turn_id"]`), so a
    view built between the save and `turn_left_queue` recognises the stored copy by its turn,
    never by its text (`_unstored_prompts`);
  - **worker**: the last value of `subagent_update` and of every `*_state` type, merged
    shallowly like the page merges them (a `subagent_update` without steps keeps the previous
    ones; an embedder's own `*_state` view needs no registration), the last
    `browser_frame_update` (none above 1.5 MB), rings of 200 `subagent_output_stream`,
    `browser_step_update` and `workflow_output_stream` lines and of 20 `subagent_output`
    blocks, and the workflow run (`workflow_start` resets it, `workflow_update` per `stepId`,
    `workflow_done`). Survives the turn end, because async workers outlive it. A last value
    moves to the end of the record on every write, so the replay plays a worker's states in
    the order they happened (an idle after a frame stays the last word). Every type of
    `VAF_LIVE_VIEW_TYPES` (`vaf/core/progress.py`) is kept here, pinned by
    `tests/test_live_view.py`;
  - **preview**: a `document_preview_wait` with a place (the upload socket's lane records
    through `_recording_notify`); position 0, `document_preview_busy` and
    `sidebar_documents_set` clear it.
  Every other type is ignored. Bounds: 64 KB per string field (cut and marked
  ` [truncated]`; content nested deeper than 12 levels replaced), 600 entries and 2 MB per
  chat with the prompts counted, 32 chats (the one written least recently goes). Eviction
  goes by rank, oldest first within a rank: output lines, tool results and browser frames
  first; streamed text, files and step updates next; worker states, the turn's end and the
  preview place after that; a tool that started and has not ended last of the entries, then
  the prompts, so the limits always hold and a long tool flood never takes the worker's
  window. Expiry: 10 minutes after a worker said idle or error or after `workflow_done`, 10
  minutes for a preview place without an update, 30 minutes after any other entry's last
  write; a running tool and the prompts only after six hours, as a memory safety net (the
  queue's state and `turn_left_queue` decide what is shown). A deleted or hidden chat's
  record goes with it. **A forgotten credential** (`vaf/core/forget_secrets.py`) is replaced
  in the record like everywhere else the chat is kept: the web interface registers a forget
  listener that scrubs the chat's entries and prompts when the agent stores a value mid-turn
  and after a save replaced one, and every later event of the chat is scrubbed as it is
  recorded. **The owner:** the record is stamped with the chat's owning account when it is
  created (asked from the store once, or given by `set_prompt`), and both readers pass the
  chat's current owner; a record kept for another account (a deleted chat's id claimed by a
  second account while a late event re-created it) is dropped, not sent.
  `load_session` (after its ownership gate) and the connect-time auto-load (the connection's
  own newest chat) send the `history_update` and then exactly one `live_replay`, both through
  `_open_chat_view`; nothing else
  reads the record, and it is never read for prompt content, so a replay reaches exactly the
  people the live events reached. Each of the two frames reads the record right before its
  send, with no await in between: an event recorded earlier is in the frame, and one recorded
  later reaches this (already subscribed) connection by its own send, so no event is lost. No
  live frame of the chat comes between the two (`WebInterfaceManager.opening`), on no lane, the
  room's included: `record` says whether it kept an event and as which number, a replay knows
  the newest number it has, and what it does not have waits and follows it. So a page is never
  told a turn's end before it has the turn's text. What waits is kept like the record keeps it
  (`Waiting`: the newest value of a streamed text and of a state, forgotten credentials taken
  out at the send) and goes out on a task of its own, so a slow connection's next command is
  answered meanwhile. At most 2,400 frames or 8 MB of them wait (`WAITING_ENTRIES`,
  `WAITING_BYTES`); past that the connection takes less than the chat produces and is closed, and
  the client gets the chat as it is when it connects again. The close names the code 1013, but a
  client whose line is full may only see that the connection ended. Named boundary: this limit
  holds while frames wait behind a replay. Afterwards a live frame is sent at once, and to a
  connection that stops reading then the sends pile up until it reads again or breaks.
  A connection somebody ends (too slow, signed out, account revoked, a send that failed) gets no
  frame and gives no command from that moment on (`WebInterfaceManager.leave`), and keeps its
  account until its endpoint has ended. One that was opened for an account and has none any more
  is refused every command (`identity_lost`).
  **The server wins:** a turn
  the queue says is over (`TaskQueue.is_busy_for_session` false) is never replayed, neither
  its events nor its prompt, so a turn that ended while nobody watched cannot come back as a
  spinner. **A turn is in the history or in the replay, never in both and never in neither.**
  The runner publishes a turn's end, stores the chat, says that the turn left the queue and
  frees the chat, on its own thread, while the server reads the transcript and then the
  record. The transcript that is sent decides (`_unstored`): (1) a turn whose id it carries is
  over for this view, so its events are not replayed and neither `live` nor `isActive` counts
  it (`besides` of `is_busy_for_session`); (2) a turn that was on record before the transcript
  was read (`turn_ids`) and is in neither now was stored in between, so the transcript is read
  once more, and the ownership gate judges it again; (3) the events of a turn that leaves while
  the history is being sent are kept for the replay (`keep_leaving`). VAF's own words (the
  summary of a helper, no `turnId`) follow the same rules by their text and its time, because
  they name no turn (the same words stored before their end was heard are an earlier message):
  what the transcript holds of them is not replayed, also not while the next message
  waits or runs. The record keeps an end for each message of them, which is what parts two.
  `tests/test_turn_shown_once.py` runs every order of the two sides. Named boundaries: words of
  VAF's own longer than 64 KB are cut in the record, match nothing and are replayed as long as
  something runs; a file announced for a stored turn between the read and the subscription shows
  after the next load; and VAF's own words whose live event the server's loop delivers only
  after the chat was stored and read reach the connection once more. Worst case 32 x 2 MB of
  server memory, and for each view that is being sent 2 MB more (`keep_leaving`, until its
  replay is out) and at most 8 MB behind the replay (`Waiting`); a usual active chat holds a few hundred KB.
  **The terminal UI does not need this (named boundary):** it runs every turn and every chat
  switch on one lane thread (`_lane_loop`/`_submit` in `vaf/cli/tui_app/agent_bridge.py`), so
  a switch waits behind a running turn and replays the stored transcript; it never shows one
  chat while another runs, and it has no `file_created` consumer.
- The per-session UI state (stop button, loader) is restored from the client's own
  bookkeeping on switch, but the `history_update`'s `isActive` (queue-answered, per
  session) is the truth and overrides a stale local "generating" flag. The local flag
  wins only within a short window after a LOCAL send (the enqueue race: the snapshot
  was computed before the chat frame reached the queue); the send-time ref is zeroed
  on every session switch, so a stale flag can never survive a switch-back.
- WebUI enqueue path rejects implicit fallback into messenger sessions (`telegram_*`, `discord_*`, `whatsapp_*`) when `sessionId` is missing, to prevent cross-channel routing.
- **Server-side ownership gate:** The Veyllo App room's row id (`app:veyllo_app`) names no session and is refused for everyone, the admin included (`is_app_row_id`). Beyond frontend `sessionId` filtering, the backend enforces ownership before the first side effect of every session command - `chat` (before subscribing to the session stream), `load_session`, `delete_session`, `rename_session`, `hide_session`, `artifact_edit`, `restore_context` (the strict form as well: a chat that does not exist is refused in the words a foreign one is), and `regenerate_last_reply` (which deletes stored messages, so it takes the strict form of the gate: a session that does not exist is refused rather than allowed through). The caller must own the session (`metadata.user_scope_id` matches) or be admin (connection role `admin` or local-admin scope); a session with no recorded scope is admin-only. An id that cannot name a session file (a path separator, `.` or `..`, a leading dot, a control character, a drive prefix, surrounding spaces; `check_session_id`) is refused for everyone, and for an id with no file yet a non-admin passes only with an id the server hands out (a minted `<colour><6 digits>` or their own default chat), so the first message cannot claim a channel chat's id or a variant of someone else's. On denial the server sends `{"type":"error","code":"access_denied","message":"Access denied","command":"<the refused command>"}` and continues the receive loop (it does not close the socket). The `session_list` agrees with the gate on no-scope sessions: it lists them for the machine owner's scope only (`SessionManager.list_ui`, `is_session_owner`), so no account is shown a chat the gate refuses it.

## Message Types

This section is the `/ws` protocol: every message type the server dispatches on and every
frame it sends, each with at least one line below. Three pieces keep it true. The registry,
`vaf/harness/ws_protocol.py`, DECLARES the types, the version and the error codes. The snapshot,
`tests/fixtures/wire_contract/ws_types.json` (written by `scripts/wire_contract.py --write`),
MEASURES what the code does: what the `/ws` handler dispatches on (`client_to_server`), what the
web UI's three listeners handle (`page.tsx`, `VoiceCallLayer.tsx`, `VoiceEnrollmentCall.tsx`;
`server_to_client.handled_by_the_web_ui`), and the known mismatches (types the UI handles that
nothing in `vaf/` sends, `handled_without_a_sender`; frames the web modules send that no listener
handles, `sent_without_a_handler`). The tests TIE them: `tests/test_ws_protocol.py` requires the
registry's client types to be exactly what the handler dispatches on, its server types to hold
every sender, every error frame to carry a registered code, and this section to name every
registered type in its direction's subsection; `tests/test_wire_contract_snapshot.py` requires
the snapshot and `web/lib/wsProtocol.ts` to equal the generator's output and `CHANGELOG.md` to
name the snapshot's digest.

### Version, registry and errors

- **The version.** `protocolVersion` in `auth_state`, the first frame of every connection, is
  version 1 (`PROTOCOL_VERSION`). It goes up only for a break: a type or a field a client reads
  removed or renamed, or a field whose meaning changed. A new type, a new optional field or a
  new error code keeps the version. The keys inside `config` (`config_update`, `save_config`) are
  settings, not fields of the message: a change of whose they are or who may write them gets a
  `CHANGELOG.md` line and no new version. Every change of the registry's types, version or codes,
  breaking or not, changes the snapshot's digest and therefore needs a `CHANGELOG.md` line; a
  version change, a removed code, a removed declared payload field, a removed declared nested
  field or shape nesting, a nested field whose container changed (one object to a list or
  back), a removed routing key, a removed or changed value type (a narrowing included) or a field
  of a shape that may now be missing is reported by the generator as `BREAKING:`; a field that may
  no longer be missing is not. The step-list speaker words (below) are not part of the digest.
  The same number covers the ten HTTP routes [BUILD_YOUR_OWN_UI.md](../BUILD_YOUR_OWN_UI.md) names,
  declared beside the messages as `HTTP_ROUTES` (what a client sends, what it reads, the codes it
  decides by) and carried in the snapshot as `http_routes`; `GET /api/version` and
  `GET /api/auth/needs-setup` answer it too, for a client that has no `/ws` yet. For them a new field
  that has to be sent, and an answer's field that may newly be missing, is a break as well. Every
  other route under `/api` is recorded without that promise.
- **The web UI's side.** `web/lib/wsProtocol.ts` is the registry as TypeScript, generated by
  `scripts/wire_contract.py --write` and never edited by hand: `WS_PROTOCOL_VERSION`,
  `CLIENT_FRAME_TYPES`, `SERVER_FRAME_TYPES` and `WS_ERROR_CODES`, each list with its union type
  (`ClientFrameType`, `ServerFrameType`, `WsErrorCode`), and `STEP_LIST_SOURCE_WORDS`, the
  speakers of a `new_log` line the chat's live step line shows, in the registry's order. It also
  carries the declared payload fields of the frames the page rebuilds field by field
  (`PAYLOAD_FIELDS`, with `PayloadType`, `PayloadField` and `DeclaredView`), from the registry's
  `PAYLOAD_FIELDS`, the union of three declarations: the framework's live views
  (`VAF_LIVE_VIEW_FIELDS` in `vaf/core/progress.py`), the framework's events
  (`VAF_EVENT_FIELDS` in `vaf/core/agent_events.py`) and the server's own frames
  (`SERVER_OWN_PAYLOAD_FIELDS` in `vaf/harness/ws_protocol.py`). Each of the three is derived
  from a typed table that gives every field its value type (`VAF_LIVE_VIEW_FIELD_TYPES`,
  `VAF_EVENT_FIELD_TYPES`, `SERVER_OWN_PAYLOAD_FIELD_TYPES`; the registry's union is
  `PAYLOAD_FIELD_TYPES`), so no field name is written twice. The shapes of the nested objects have
  two sources, joined in the registry's `PAYLOAD_SHAPE_TYPES`: the live views' objects are declared
  beside the views (`VAF_LIVE_VIEW_SHAPE_TYPES` in `vaf/core/progress.py`), the server's own
  frames' in `SERVER_OWN_SHAPE_TYPES` (`vaf/harness/ws_protocol.py`). The five view types of the
  Sub-Agent window (`web/components/SubAgentWindow.tsx`), the page's learn state and its
  maintenance banner are written as `DeclaredView<'<type>', {...}>`, so a field declared there
  that the page does not forward, makes optional or does not know fails `npm run build`, and
  `tests/test_live_view_wire_types.py` and `tests/test_frame_payload_fields.py` fail without a
  build (the producers' payloads and the page branch's reads are pinned to the same list). The
  objects inside those views (a file, a commit, a task, a section, a source, a drive, a step) are
  typed `ShapeObject<'<shape>'>` there, so a key the window reads and VAF does not send fails the
  build as well; a folder's row adds the item count of the window's own idle listing to its shape
  (`FolderRow`). The declared nested objects (`PAYLOAD_SHAPES`, `PAYLOAD_NESTED` and `SHAPE_NESTED`,
  below) are recorded in the snapshot's `payload_shapes`, `payload_nested` and `shape_nested`, and
  the routing stamps the web interface and the server write into a frame beside its payload
  (`ROUTING_KEYS`: `sessionId` and `roomId`) in its `routing_keys`; `wsProtocol.ts` carries all
  of them, and the frame types built from them: `ServerFrame`, a `PayloadFrame<'<type>'>` per
  declared type (exactly its declared fields and the routing keys, each optional, a nested
  field an object of its shape or null, or for a list a `ShapeObject<'<shape>'>[]`) and an
  `UndeclaredFrame` for every other registered type, open to any field. An object of a shape
  (`ShapeObject<'<shape>'>`) has each field with its value type, and exactly the fields VAF may
  leave out are optional (their declaration ends in `?`, "Value types" below). A read into one of
  those is guarded: `(m.images ?? [])` for the whole list, `m.images?.[0]` only for its first
  item; every other field is read as it is (`data.git?.commits.length`). An object the page stores
  whole is typed with `DeclaredShape<'<shape>', {...}>` (`ShapeField` names a shape's fields): the
  type names exactly the shape's fields, each optional or not as the page needs, a nested field as
  its child's type (`<Type>[]` for a list, `<Type> | null` for one object), so a field VAF sends
  that the type does not name, or one it names that VAF does not send, fails `npm run build`
  (TS2344). The room view's types in `page.tsx` are written this way (`RoomView`, `RoomMessage`,
  `RoomMember`, `RoomVote`, ..., the 15 room shapes). The three listeners type
  their frame with it (`page.tsx`'s `handleFrame`, which also takes the page's own `replay`
  marker, and the two voice listeners). The check is the compiler's, at build time, not at
  runtime: `JSON.parse` validates nothing, and a frame arrives as VAF sent it. For a declared
  type, a read of a field it does not carry, a key its nested object lacks or an unguarded read of
  a nested object that may be null or of a shape's field that may be missing fails
  `npm run build`, and so does a head for a type the registry does not know; a registered type
  without declared fields stays open to any read. What the compiler reports, and the fix: TS2339
  ("Property 'x' does not exist on type ...") on a frame means the field is not declared for that
  type, so declare it where the type's fields are declared, build it in the producer and run
  `scripts/wire_contract.py --write`, or drop the read. In `page.tsx` the type is printed expanded,
  starting `{ type: "<kind>"; }`, and in the voice listeners as `PayloadFrame<"<kind>">`; a read
  before the dispatch narrows the frame names `HandledFrame`, so read the field inside its type's
  branch. TS2367 on a `data.type === '...'` head means the type is not a registered server message
  type (a type only the browser sends fails too), so register it in `vaf/harness/ws_protocol.py` if
  the server sends it; the TS2339 errors on type `never` inside that branch follow from it. TS18049
  on a nested object means it may be null, so read it as `data.<field>?.<key>`. A declared field the
  page does not read is caught only by the field guards (`tests/test_frame_payload_fields.py`,
  `tests/test_live_view_wire_types.py`). The one read across frame types, the room worker
  card's status word before the dispatch narrows the frame, goes through one untyped view
  (`Record<string, WireValue>`), and `tests/test_frame_payload_fields.py` keeps it the only one.
  The page reads `WS_PROTOCOL_VERSION` and compares error codes through `WsErrorCode`; it reads
  the step-list words through `web/lib/stepLine.ts` (`isStepListSource` for the `new_log`
  handler's step check, `stepLineParts` for the speaker label and the text of the live step line),
  so no speaker list is typed in the page. The words are no type and no field, so they are not
  part of the snapshot's digest; the generated file is still compared byte for byte. The client
  type list is consumed by one cast only (the `command` of an error frame, compared as a
  `ClientFrameType`); sends typed by it are a later step. The server type list is what
  `ServerFrame` is built from. The page compares the server's version with its own in the
  `auth_state` branch, before the account check (`protocolVerdict` in `web/lib/socketAccount.ts`):
  a server NEWER than the page reloads the page once per server version (sessionStorage
  `vaf_ws_protocol_reload` lists every version the tab already reloaded for, and there is no
  reload without it), which fetches the matching bundle; any other difference (an older server, a
  server that names no version, a version already reloaded for) is reported once in the browser
  console and the page goes on. At version 1 nothing of this is visible. At a later bump, a tab
  with older code reloads once.
  The reload waits, and asks again every five seconds, while the page holds work it would
  destroy (`protocolReloadHold` in `web/lib/socketAccount.ts`); while it waits, a quiet line
  above the message box (`main.protocolUpdateWaiting`) says a newer version is ready, shown
  exactly as long as the retry timer runs. Two kinds hold it:
  - **What the person holds** waits with no time limit, because only the person ends it: text,
    an attached image or a marked range in the composer; a draft kept for another chat; a
    Document Editor or Code Viewer with unsaved changes; a live voice call; a dictation being
    recorded; any open dialog (`role="dialog"`, `role="alertdialog"`, `aria-modal="true"` or an
    open `<dialog>`: Settings, the setup wizards, the editors, the automation form); a focused
    text field that is not empty; an element marked `data-unsaved="true"` (a held draft being
    edited). Named boundary: a voice call is not ended when the socket dies (`VoiceCallLayer`
    has no end of its own for that), so a call left open in an unattended tab holds the reload
    until it is hung up.
  - **Running work** waits for at most 10 minutes in a row (`PROTOCOL_RELOAD_CEILING_MS`), then
    the page reloads anyway: a reply still streaming or awaited in any chat, a workflow running
    in any chat, a running sub-agent, an artifact edit the server has not confirmed, its save
    still in the 500 ms debounce included (it counts for 30 seconds after the edit,
    `ARTIFACT_CONFIRM_WINDOW_MS`, also when no echo comes), a first message waiting for its
    chat, a dictation between its recording and its send (the WAV conversion and the file read,
    on every path including the fallback), a dictation waiting for its text (`stt_result`).
    These are flags the page keeps for work under way, most of them ended by an event from the
    server, and a restart, the moment a protocol changes, can take that event with it. The 10
    minutes count from the first ask of each socket that finds such work and start again
    whenever an ask finds none.

  The per-chat reply flags and the unconfirmed artifact edit belong to their socket: a closed
  socket drops them (a chat opened later asks the server whether it runs; an artifact save
  still in its debounce is dropped too, the edit stays in the editor and its chat says "Not
  saved"), and a chat that left `session_list` drops its flag. An artifact edit has two parts.
  Its save belongs to the chat it was made in: after a chat switch it keeps holding the reload
  until its debounce fires, and is then sent to that chat (the server accepts it for any chat
  the connection owns), never to the chat open by then; an edit in another chat sends it at
  once instead of replacing it. Its shield, which keeps the server's `artifact_update` and
  `agent_message_update` from replacing the person's newer text in the editor, belongs to the
  open chat alone: a chat switch ends it, so the next chat's updates reach its window, and that
  shield ends with the socket too, so after a reconnect the editor shows the server's code
  again. The editor's word follows the save (`artifactSaveTarget` in
  `web/components/chat/liveView.ts`): "Saving…" while a sent save waits, "Saved" on its echo or
  on the stored artifact a load sends, "Not saved" for a save that could not leave (no open
  socket, no chat, the socket closing during its debounce) and for an `error` frame with
  `command: "artifact_edit"` naming a chat whose word is "Saving…" (that chat's alone, in its
  window or its kept view; a frame that names none means the open chat); a save sent for a chat
  left meanwhile writes "Saving…" into that chat's kept view, so a return never shows a stale
  "Editing". Markup a model wrote cannot pose as any of this: the sanitizer of model HTML in
  the page's own document (`UNTRUSTED_FRAGMENT` in `web/lib/sanitize.ts`) removes `role`,
  `aria-modal`, `<dialog>` and every `data-*` attribute. Typed text in a field that is neither
  focused nor inside a dialog, and work no component reports in one of these ways, is not seen.
  The waiting timer ends when the page reloads, when a later socket's server asks for no
  reload, or with the socket. A reload for the same account keeps the screen and the workflow
  panel; only a change of account hides the screen and drops the panel first, and such a reload
  never waits.
- **Value types.** Every plain declared field has a value type, written where its name is declared,
  in one grammar (`VALUE_TYPE_NAMES` in `vaf/harness/ws_protocol.py`): `str`, `int` (a number, never
  a bool), `float` (a number, an int included), `bool`, `list` (a list whose elements have no
  declared shape), `dict` (an object without a declared shape), `null`, a quoted literal such as
  `'running'` for a closed set of strings, and `json` for a value passed on as it is stored, alone;
  alternatives are joined by `|` in one canonical order (the literals sorted, then the names in that
  order, `null` last; never `int|float`). A nested field's value type is its shape reference.
  In a shape's table one trailing `?` after the whole value type (`bool?`, `str|null?`,
  `history_file[]?`) says that a builder of the shape may leave the field out; a field without it
  is in every literal that builds the shape, and the guards compare both ways. The registry
  resolves the `?` into `SHAPE_REQUIRED` (shape to the fields that are always there), the snapshot
  records that as `shape_required`, and `ShapeValueTypes` writes the other fields as optional. Only
  a shape's field takes the `?`, and a frame's own field with one is refused.
  `scripts/wire_contract.py` refuses any other form, records the value types in the snapshot
  (`payload_value_types`, `shape_value_types`) and renders them into `wsProtocol.ts` as
  `PayloadValueTypes` and `ShapeValueTypes`: `str` is `string`, `int` and `float` are `number`,
  `bool` is `boolean`, `null` is `null`, a literal is itself, `list` is `WireValue[]`, and `dict`
  and `json` are `WireValue`. `PayloadValue` and `ShapeObject` type each plain declared field by
  them. These stay `WireValue` (`any`): the routing keys (typed `string`, the page's routing code
  gave 18 compile errors, on keys whose presence depends on the lane), every field of an undeclared
  frame, a `json` value, and what a `list` or a `dict` holds. Those are the lists of text
  (`sectionsHtml` of the research and the document view, the browser view's `history`,
  `gate_required`'s `command_categories`, `model_download_done`'s `models`), `coder_state`'s `diffs`
  (a map from file name to diff text, which the grammar has no form for), `workflow_start`'s `steps`
  (the page keeps each as its own store's state) and a Sub-Agent window step's `actions`, which
  every producer sends empty. Every declared field of a frame stays optional: a masking failure
  sends an empty payload, and the sub-agent bridge drops a null value. Neither happens inside an
  object of a shape. Two boundaries there. The masking replaces a credential in a key's name too (a
  forgotten value, or a typed one that is no plain word), so when a key's name contains one, a field
  that is always built is missing. And a reference to one object is typed "object or null" for each
  of its 8 fields, although 5 of them (`coder_state.git`, `room_transcript.room`,
  `room_invitation.invitation`, `room_view.appRoom`, `room_view.invited`) never hold null, because a
  read of each needs its guard anyway: the field itself may be missing. Two closed sets are declared
  as literals, `workflow_update.status` (`failed`, `running`, `skipped`, `success`) and the `kind`
  of a librarian's drive (`cloud`, `disk`, `home`), each the union of what its producers send
  (`tests/test_payload_value_types.py` reads them). A few values are passed on as their source holds
  them (the configuration, a stored message and its metadata, a room's manifest, a member's own
  file), and the tables name them where they are declared. The titles and the document type in
  `document_state` come from a plan the model writes and are text: the plan's repair writes a number
  out and gives a null, an object or a blank a name of VAF's own ("Section 2", "Document",
  "report"). A Sub-Agent
  window's `model` and `provider` (`subagent_update`) are `str|null`: they are read from the
  configuration as stored, and a settings save over `/ws` or `PATCH /api/config` stores a null as
  sent. A chat history message's `content`, `timestamp`, `kind`, `toolName`, `toolId` and
  `toolStatus` and the room values from a manifest or a member's file are text (or a number)
  wherever VAF writes them, so only a session or room file edited by hand can make one of them null
  or another type. What the compiler reports, and the fix: TS2322 ("Type 'number' is not assignable
  to type 'string'") or TS2339 ("Property 'toUpperCase' does not exist on type 'number'") on a
  declared value means the page reads it as another type than VAF sends: fix the value type where
  the field is declared and run `scripts/wire_contract.py --write`, or widen the page's own type
  (`score?: number | null` where VAF sends null); never cast. TS2367 on a declared literal means VAF
  never sends that value. The byte tests of the declared frames read every frame they capture
  against the value types and the fields every object of a shape carries (`tests/_value_types.py`),
  and `tests/test_payload_value_types.py` pins
  the tables against the grammar, the bridge models, the pure builders and the producers' own
  expressions.
- **A chat page's other frames.** The fields and value types of the remaining frames a chat page
  handles, of a row of its chat list and of the frames it sends are declared in tables of their
  own (`CHAT_FRAME_FIELD_TYPES`, `CHAT_SHAPE_TYPES`, `CLIENT_FIELD_TYPES`), recorded in the
  snapshot (`chat_frame_value_types`, `chat_shape_value_types`, `chat_shape_required`,
  `client_value_types`) and a break when one is removed or changed. Named boundary: they are not
  in `wsProtocol.ts`, so VAF's own page reads those frames as `UndeclaredFrame`.
  `tests/test_own_web_ui.py` ties them to the code: it runs a real server and runner on a scripted
  model and compares every frame a chat page gets with them.
- **The gate.** Every text frame passes `read_command` before the handler's if/elif chain: a
  frame that is not JSON, nests past the parser's limit or is not a JSON object is answered
  `bad_frame`; an object whose `type` is missing, not a string or not registered is answered
  `unknown_type`. The answer is one error frame with a fixed sentence (the received type is not
  echoed), and the socket stays open: the next valid command is answered as always. A frame
  that was dropped without a word before (an unknown type) or that closed the socket (`[1]`,
  deep nesting) now gets this answer. The page's `error` branch also runs its reconnect fallback
  on any error frame, so a type the page sends must be registered first (the tests require
  every literal type the web UI sends to be).
- **Error frames.** `{"type": "error", "code": "<code>", "message": "<text>", "command":
  "<type>"}`, built by `error_frame` (which refuses an unregistered code, and a `command` that
  is not a registered client type); `room_rate` adds `client_id`, and the two answers of
  `artifact_edit` add `sessionId` (the chat the save was for). `command` names the client
  type the frame answers, so a client with several requests in flight knows which one was
  refused; the gate's two answers (`unknown_type`, `bad_frame`) carry none, because they never
  echo what they refused. A client
  decides by `code`: `message` is English, may be reworded in a later version, and is not
  meant to be matched, so a client shows its own localised text per `code` instead of it. The
  codes:

| code | meaning |
|---|---|
| `access_denied` | the connection's account may not act on that chat, room or setting |
| `room_rate` | too many room lines, reactions and ballots in a minute; `client_id` names the refused write |
| `room_failed` | a room command failed on the server; the server logged why |
| `room_files_left` | the room is deleted all the same; its shared folder, or part of it, stays |
| `room_refused` | the room refused the action; the message is the room's own reason |
| `app_not_paired` | no Veyllo App is paired with this account |
| `invitation_closed` | the invitation is not open (any more) |
| `unknown_account` | an invitation names no VAF account |
| `own_account` | an invitation names the inviting account itself |
| `unknown_type` | the frame's type is missing, not text, or not one this server knows |
| `bad_frame` | the frame is not a JSON object |
| `admin_required` | the action needs an administrator account |
| `invalid_command` | a field the command needs is missing or empty, or holds a value the command does not take |
| `not_found` | what the command names does not exist, or no longer (expired included) |
| `conflict` | the command collides with the current state (exists already, decided already, too close to another automation) |
| `busy` | the resource is busy; the same command may succeed later |
| `old_copy_left` | an old copy of the notes or to-dos could not be removed and would undo the change; nothing was changed, the server logged the file |
| `unavailable` | the feature is off or not installed on this server, or no provider answered |
| `blocked` | a security scan blocked it; `can_override` says whether an override is offered |
| `failed` | the server tried and failed; the text says why |

- **Answer frames.** An answer the server builds with an `error` text (`skill_error`,
  `custom_tool_error`, `stt_error`, `trusted_source_updated`, the automation results and the
  like) carries a `code` from the same table beside it, non-null exactly when `error` is (so a
  `model_download_done` that succeeded has `"error": null, "code": null`). The same rule as for
  error frames: decide by `code`, show your own words for it; `error` is the server's English,
  except on `voice_call_error`, where `error` stays the token VAF's call window reads
  (`no_call`, `bad_format`, `busy`, `busy_local`, `no_speech`, `llm_failed`,
  `session_not_owned`) and `code` is still the field to decide on. An answer built in a
  handler's catch-all carries the code of what it caught (`_answer_code`): the handler's own
  refusals keep their meaning (a missing or malformed field, a path that names no single entry
  and the id of a built-in workflow `invalid_command`, a workflow or skill id that is taken
  `conflict`, a workflow to update or delete and a skill to update that does not exist
  `not_found`), a folder that moved on the server after its check (`FolderMoved`) is no fault of
  the client and answers `failed`, a busy automation store answers `busy` (the same command may
  succeed later; a store whose lock cannot be opened stays `failed`), anything else `failed`.
  Named boundary: an input error a library raises rather than the handler still answers `failed`, for
  example a schedule time of `create_automation` or `update_automation` that is no number, a
  `limit` of `get_notifications` that is no number, and audio of `process_audio` or the zip of
  `upload_skill` that is not base64.
  Not part of this rule: `code` on `subagent_update`, which is the coder's file content, a field
  of the port's event; the frames whose `reason` is already a token keep it and carry no `code`
  (`context_restore`, `learn_denied`, `regenerate_refused`, `sidebar_documents_denied`, `document_preview_busy`,
  `tts_state` with `busy`, and `voice_turn_end` and `voice_call_started`, which refuse nothing);
  and the `error` of a `mcp_server_test_result` built from a connection test the server carried
  out, which is that test's result, not a refusal (the refusals of that command have a code).
  VAF's own page decides this way (`refusalText` in `web/lib/wsRefusal.ts`): it shows the
  code's sentence from its `wsRefusal` catalogue in the interface language, adds `error` as the
  detail only for `invalid_command`, `not_found`, `conflict`, `unavailable`, `blocked` and
  `failed` (for `access_denied`, `admin_required` and `busy` the text repeats the code), and
  shows `error` as sent for a code it does not know or none. The skill editor's security
  override is offered for `code: "blocked"` alone.
- **Named boundary:** the payload fields are declared in the registry only for the frames the
  page rebuilds field by field or stores whole whose producers build literal payloads (or
  spread one of the two builders the guard follows, or a result the guard's anchor proves,
  below): the live views
  `coder_state`, `research_state`, `document_state`, `librarian_state`, `browser_state`,
  `learn_state`, `browser_frame_update`, `browser_step_update`, `subagent_update` and
  `browser_interactive_state` (`VAF_LIVE_VIEW_FIELDS`; the last one's server reply spreads
  its builder's result, below), the events `gate_required`, `model_download_progress`,
  `model_download_done`, `speaker_confirm_pending`, `workflow_start`, `workflow_update`,
  `workflow_output_stream`, `workflow_done` and `turn_left_queue` (`VAF_EVENT_FIELDS`), and the
  server's `chat_queued`,
  `maintenance_progress`, `workflow_run_state`, `workflow_error`, `chat_wait`, `stt_wait`,
  `voice_call_wait`, `document_preview_wait`, `history_update` and the four room frames
  `room_transcript`, `room_invite_candidates`, `room_invitation` and `room_task_history`
  (`SERVER_OWN_PAYLOAD_FIELDS`), recorded in the snapshot's `payload_fields`, each field with
  its value type in the typed table the set is derived from (`VAF_LIVE_VIEW_FIELD_TYPES`,
  `VAF_EVENT_FIELD_TYPES`, `SERVER_OWN_PAYLOAD_FIELD_TYPES`, and `VAF_LIVE_VIEW_SHAPE_TYPES` and
  `SERVER_OWN_SHAPE_TYPES` for the shapes), recorded in `payload_value_types` and
  `shape_value_types`. Each declared type is handled in exactly one /ws listener, where the guard
  reads it: `page.tsx`, except `voice_call_wait`, which the live call's own listener in
  `VoiceCallLayer.tsx` reads, and `turn_left_queue`, which both read. The workflow frames'
  producers publish through wrappers that take `(event_type, data)` and add only the chat; the guard (`tests/test_frame_payload_fields.py`) pins
  each as passing `data` on unchanged and reads the literals at their calls. The four waiting frames
  share one place builder, `_wait_place` in `web_server.py` (`position`, `eta_ms`, `waited_ms` of a
  `vaf.WaitInfo`), and the history builders the activity helper `_session_activity`; the guard
  follows the `**` spread of exactly these two into their dict-literal returns, and pins the
  sender the waiting frames go through as passing each builder's payload on unchanged. The
  nested objects of `history_update` are declared. `chatWait`: its shape `chat_wait_place`
  (`eta_ms`, `more`, `position`) in `PAYLOAD_SHAPES`, its nesting in `PAYLOAD_NESTED`, its one
  builder `_session_chat_wait`, and the page's reads of `data.chatWait?.<key>` pinned both ways.
  `messages`, a list of `history_message` (`"history_message[]"`), whose `images` and `files`
  are lists of `history_image` and `history_file` (`SHAPE_NESTED`): each element is built by
  one builder in `web_server.py` (`_stored_entry`, `_round_entry`, `_prompt_entry`; an image by
  `_projected_image`, a file chip by `_file_chip`), the functions that lay out the transcript
  (`_history_projection`, `_expand_turn_rounds`, `_attach_created_files`) are pinned as
  building no element of their own, the live record's prompts as keeping their shape, and the
  readers: the page's element rebuild (`historyMessage`) reading every declared field and no
  other, the terminal's transcript replay only declared ones. The room frames' objects are
  declared too (`room_view` and the 14 shapes beside it, `room_transcript` above) and read
  where they are built: as literals in the member view (`_send_room_transcript`), the door
  (`_room_door_payload`), the candidates and the task record in `web_server.py`, a list of
  them as a list display, a comprehension or a list bound once to `[]` and appended to; the
  typing list and the read positions through their anchor in `derive_room_presence`; a worker
  card by its builder `_worker_card_entry`; the Veyllo App room's view through the spread of
  `view`'s result (`vaf/core/app_link/room.py`), whose one binding the guard's anchor proves,
  and its lines by their builder `_line` there, which the terminal app reads too. The values a
  room passes on as its store or its folds hold them (a line's `to` and `files`, a member's
  `card` and `can`, a task's `progress`, a vote's `tally`, `options` and `waitingFor`, the
  app room's `sessions`) are plain fields of the value type `json`. All ten live views are declared,
  and so are the 20 shapes of the objects inside them, each built by dict literals the guard
  (`tests/test_live_view_wire_types.py`) reads key for key.
  `browser_interactive_state` is built by one builder, `lease_state`
  (`vaf/core/browser_interactive.py`), whose result the lease manager both publishes and
  returns from a start or a stop; the server spreads that return into its direct reply, and
  the guard's anchor proves what the spread holds. Every other type's fields are described
  here, not declared: their producers pass built or copied dicts (a `data` parameter,
  `dict(payload)`, a `**` spread of anything but the two followed builders) whose keys a
  guard cannot read, or nest shapes of their own.
- **Adding a type.** Register it in `vaf/harness/ws_protocol.py` (`CLIENT_TYPES`, or
  `SERVER_OWN_TYPES` for a frame the server builds; an agent event is registered by being in
  `vaf.UI_EVENT_TYPES`, and one that is no frame is named in `NOT_ON_THE_WIRE`, today
  the coder's terminal display `coder_output`), give it a line below, run `scripts/wire_contract.py --write` (the
  fixtures and the TypeScript) and add the `CHANGELOG.md` line with the printed digest. A live
  view's fields are declared with their value types in `VAF_LIVE_VIEW_FIELD_TYPES`
  (`vaf/core/progress.py`), a declared event's in `VAF_EVENT_FIELD_TYPES`
  (`vaf/core/agent_events.py`) and a declared server frame's in `SERVER_OWN_PAYLOAD_FIELD_TYPES`
  (`vaf/harness/ws_protocol.py`); the name sets (`VAF_LIVE_VIEW_FIELDS` and the like) are derived
  from them. A new field goes there with its value type (above) and is forwarded by `page.tsx`
  in the same change. A field that holds a nested object gets its shape in
  `VAF_LIVE_VIEW_SHAPE_TYPES` (`vaf/core/progress.py`) for a live view or in
  `SERVER_OWN_SHAPE_TYPES` (`vaf/harness/ws_protocol.py`) for a server frame, never a live view's
  in the registry (the framework names no shape of the harness); the field's value type is the shape
  reference, from which `PAYLOAD_NESTED` is derived; its value is built by one builder the guard
  names. A reference is the shape's name for one object or null, the name followed by `[]` for a
  list of objects of the shape. A field of a shape that holds a nested object or a list is typed
  by its reference the same way, and `SHAPE_NESTED` is derived from it. A shape's field ends in
  `?` exactly when a literal that builds the shape leaves the key out, also when the code writes it
  afterwards under a condition; the guards name the literal. Adding the `?` to a field that had none
  is a break for a client, so prefer to build the key always. A room shape (the guard's
  `_INLINE_SHAPES`) may also be built as a literal where its frame is built, and a state that
  stores a declared object whole is written `DeclaredShape<'<shape>', {...}>`, naming the
  field in the same change.

### Client → Server

- `chat`: user input (must include `sessionId`). Always answered on the sending connection: with `chat_queued`, or with an `error` whose `command` is `chat` (`access_denied`; `invalid_command` for a message with neither text nor file; `failed` when the message could not be taken in, or when the chat's file is there and the chat cannot be opened: the same sentence as to a `load_session` of it, with nothing stored or queued). Optional: `client_id` (a UUID the client chose for the message, given back in that answer; not stored); `sidebarDocuments` (`Array<{ name, data, mimeType? }>`, same format as `set_sidebar_documents`); `editorDocument` (`{ name, content }`, plain text of Document Editor when open); `editorSelections` (`Array<{ start, end, text }>`, marked ranges in the editor for `replace_editor_selection`); `codeViewerFile` (`{ name, path, content }`, full text of the file currently open in the Code Viewer, sent automatically on every chat message while the Code Viewer is open - content is NOT stored in the message history); `files` (`Array<{ name, data (base64 data-URI), mimeType }>`, used for **vision/image input** - files with `mimeType` starting with `image/` bypass Librarian text extraction and are passed directly to the LLM as multimodal content blocks via `task.metadata["images"]`; non-image files are extracted as text as before). If present, the backend stores sidebar docs in `session.runtime_state["sidebar_documents"]`, editor doc in `session.runtime_state["editor_document"]`, refreshes the attachment index for that session/scope, prepends the editor doc to the user turn as `--- CURRENT DOCUMENT (Editor): ... ---`, stores `codeViewerFile` in `session.runtime_state["code_viewer_file"]` (the headless runner then injects it into `effective_input` as a numbered-line block per turn and clears it afterwards - keeping it out of persisted message history), and stores editor selections in `session.runtime_state["editor_selections"]` for the selection-based tool path. For native DOCX sessions, `editorDocument.content` is flattened from the native DOCX model instead of browser HTML.
- `set_sidebar_documents`: set documents shown in the Document Viewer (attachments panel) for the current session. Payload: `{ sessionId?, documents: Array<{ id?, name, data? (base64/data-URL), mimeType? }> }`. The list replaces the chat's; one entry means one document (`vaf/core/attachment_list.py`): (1) an `id` the chat has: that document, kept as it is stored, whatever else the entry says; (2) neither `id` nor `data`: the next stored document of that `name`, kept the same way; (3) `data` (an empty string is an empty file): a new document, with the sent `id` when it is 8 to 64 letters, digits, `-` or `_` and free, else with one the server gives it; (4) anything else names a document the chat no longer has and is left out. An `id` of another form counts as none. So a client sends `data` once, for a document the chat does not have yet, and after a reload, when it has no bytes, it can still add or remove a document. A client that knows no ids sends every document with `data` as before. A document that could not be read is kept too: to try again, remove it and attach the file again. Backend stores extracted text in `session.runtime_state["sidebar_documents"]`, rebuilds the session-scoped attachment index, and injects attachment **top-k snippets** into the next user turn (with an explicit "document context active" header). Send `documents: []` to clear (this also clears session attachment index entries).
- `get_sessions` and `new_session` (no payload), `load_session` (`{ id }`), `delete_session`. `get_sessions` is answered with `session_list`; `new_session` with `session_list` and then a `history_update` with `messages: []` and the new chat's `sessionId`, without `live` and `isActive`. `load_session` is answered with the chat (`history_update`, `live_replay`, then its artifact, its open question and its sidebar documents, each when there is one), or with one `error` that names it as `command`, before the answer to the connection's next frame: `access_denied` when the gate refuses, `not_found` when the chat has no file any more, `failed` when its file cannot be read or its history cannot be built. The last two are said only past the gate, to an administrator or to the account just recognised as the owner, so for everybody else a missing, a foreign and a damaged chat (their own damaged one included, whose owner stands in the file nobody can read) get the same `access_denied`. The refusal names neither the chat (the answers come in order, and a page drops frames that name another chat than the one on screen) nor the reason, which is in the `webui` log. Behind the chat, the server also enqueues `__CMD__:LOAD_SESSION:{id}` so the headless runner immediately loads that session’s context (history and runtime state); the agent stays in sync when the user only switches sessions without sending a message. `new_session` creates and stores the new chat in the server and enqueues `__CMD__:NEW_SESSION`, which a runner worker answers with nothing: every task binds its own chat before it runs, and a reset there used to empty the history while the worker still claimed the chat it served last, so that chat's next message ran without its history. `load_session`, `delete_session`, `rename_session`, and `hide_session` each verify session ownership before acting and reply with `Access denied` (without closing the socket) if the caller does not own the session and is not admin. `delete_session` and `hide_session` additionally take `archive` (keep a copy) and `confirmed`, and `delete_session` takes `for_good` (`true`: the chat cannot be brought back; with `archive` the copy wins). Without it a deleted chat can be [brought back for a while](../memory/SESSION_MANAGEMENT.md#deleted-chats). What still runs in the chat is stopped. **`confirmed` is not advisory:** it says a person read the delete dialog, and without it the server decides for itself whether the chat may go unasked - `is_untouched` in `vaf/core/session.py`, read from the record, because the browser's sidebar row carries a message count that no chat turn refreshes. A chat that holds anything is not deleted; the server answers `session_delete_result` with `needsConfirm: true` and the browser opens the dialog. A record that cannot be read counts as not untouched, so an unreadable file is asked about rather than removed silently. So is a chat with a running or waiting turn: the person's message is stored with the answer, so its record is still empty, and a chat without a file yet belongs to the account its turns name.
- `rename_session` (`{ id, newName }`): renames a chat the caller owns (`Access denied`
  otherwise), tells the runner (`RENAME_SESSION`) and answers every connection of the account
  with a fresh `session_list`. A missing `id` or `newName` changes nothing and gets no reply.
- `hide_session` (`{ id, archive?, confirmed? }`): takes a chat out of the sidebar the way
  `delete_session` does (same ownership check, same `confirmed` rule, answered with
  `session_delete_result`), because a thinking run leaves the sidebar the same way.
- `regenerate_last_reply`: discard the newest exchange of a session and ask the same question again. Payload: `{ sessionId }`. Refused (`regenerate_refused` with `reason: busy | subagent | nothing | error`) while a turn is running or queued for that session, and while a sub-agent of that chat is still working - a result delivered after the cut would answer a question no longer in the transcript, and a sub-agent result is never dropped silently. On success the session file is truncated at the last user message (`truncate_to_last_user_turn`, `vaf/core/session.py`; the cut takes the whole turn, so an assistant's `tool_calls` and its `role:"tool"` results can never be separated), the client is told to drop its cached copy (`context_checkpoint`) and every view of that chat is repainted (`history_update` via `broadcast_to_session`, so a second window does not keep showing the discarded reply). The repaint carries the re-asked question back as its last entry: it was just removed from the record and the runner only writes it again when the turn ends, so without it the new answer would appear with nothing asking it. The turn is then re-queued with `force_reload` in the task metadata so the worker rebinds its in-memory history to the rewound file instead of answering from the reply just discarded, and with the original `images` so a question about a picture is not re-asked blind.
- `restore_context` (`{ sessionId }`): the agent reads the stored chat again. The store keeps every
  message while the agent's own history is shortened, so afterwards it has the whole chat; what does
  not fit its context is shortened again. Nothing stored changes. Answered on the asking socket with
  `context_restore`: `queued`, or `refused` with the reason `busy` (a turn of that chat runs or waits)
  or `error` (the chat cannot be read, or the load could not be queued). Then no load and no figures
  come; only after a load that could not be queued is the next message still answered from the whole
  chat. The answers come in the order of the requests. The rebuild happens at the next load
  of that chat, which the server queues at once (`LOAD_SESSION`); a message that comes in between is
  answered from the whole chat as well. The queued load takes the goal,
  the summary, the files and the errors noted from the chat's stored state (`runtime_state`), as any
  chat switch does. The new figures follow as `context_status`. With `parallel_main_workers` above 1
  the rebuild reaches the worker that loads the chat first. VAF's own page does not send it; the
  terminal app does (`/restore`).
- `gate_response`: the person's answer to a confirmation dialog. Payload: `{ decision, gate_id,
  sessionId }`, the decision `allow_once`, `allow_chat`, `allow_always` or `cancel`
  (`vaf.core.trust.Decision`). An answer belongs to ONE question:
  the server answers the chat's open confirmation only when `gate_id` is that question's id
  (`vaf.answer_confirmation`, the framework's store of open questions in
  `vaf/core/confirmation_store.py`), after the same ownership gate as the session commands;
  an answer for a chat the account does not own changes nothing and is answered `error`
  (`code: "access_denied"`, `command: "gate_response"`). An answer without the id, or for a dialog that is no longer open (another tab answered, Stop,
  a later question), changes nothing and is answered `gate_expired` (`{ gate_id, sessionId }`),
  so a stale "always" from an old tab can never approve a different command. The agent's store
  responder (`vaf.wait_for_confirmation`) opens the question before anyone is told, so an
  answer faster than the agent's wait is kept; the web manager hears it through its
  confirmation listener (`vaf.add_confirmation_listener`) and pushes `gate_required` to that
  chat's tabs (`_push_session_update`, never the global lane). Every tab of the chat hears
  `gate_decision` (`{ gate_id, tool, decision }`) and closes that dialog, and `load_session`
  and the connect-time auto-load send a confirmation the chat is still waiting on to the tab
  that opens it, behind its `live_replay` (`_open_question` in `web_server.py`)
  (`vaf.pending_confirmation`, the very frame the live tabs got). A question nobody is asked
  (an automation, a thinking run, another agent's request, a non-interactive agent, no chat)
  opens nothing and sends no frame; the call is refused.
- `get_config`, `get_models`, `get_tools`, `get_workflows`
- `get_workflow_run_state`: "is the run my Workflow Runtime panel is showing actually
  still going?". Payload: `{ workflowId?, sessionId?, templateId? }`. Answered with
  `workflow_run_state`. Needed because workflow panel events are fire and forget: if the
  browser socket dies mid-run, every later event is broadcast to zero subscribers and the
  panel sits on the last state it happened to receive, with no way to detect the gap
  (live incident 2026-07-20: frozen at "step 1 running, 50 percent" long after the run
  had finished). The client sends this on reconnect, on tab focus and on
  `visibilitychange` - a timer alone is not enough, because browsers freeze timers in
  hidden tabs. The server answers only for the session the connection is subscribed to.
- **MCP servers (admin):** `get_mcp_servers` (no payload) lists configured servers with live status, for every account, with the short row below for one that is no administrator; `create_mcp_server` / `update_mcp_server` (`name`, `command`, `transport?` - `stdio`, `http` or `sse` -, `url?`, `enabled?`, `permission_level?`, `env?` - a `{ key: value }` map for the server process, where an empty value keeps the stored one and a name left out is removed -, `token?` - a remote server's access token, empty keeps the stored one -, `clear_token?`, `auth?` - `"oauth"` for a sign-in per account, `""` for none; left out keeps what the entry has -, `oauth_client_id?`, `oauth_client_secret?` - empty keeps the stored one -, `clear_oauth_client_secret?`) upsert a server through `mcp_registry.upsert_server` and hot-reload the tools; the secrets go to the key ring, never into `mcp_servers.json`; `delete_mcp_server` (`name`) removes one and its secrets; `test_mcp_server` (`name?`, `command`, `transport?`, `url?`, `env?`, `token?`, `auth?`) probes a config without saving, falling back to the stored secrets of `name` (its token only while the tested URL is on the saved server's host); a server with a sign-in per account is tested as the tester's own account, never as another's. Signing in to such a server is not a WebSocket message but the HTTP routes under `/api/mcp/sign-in` (every account's own, see MCP_INTEGRATION.md). See [MCP_INTEGRATION.md](../agents/MCP_INTEGRATION.md).
- **Automations:** `get_automations` (no payload). Server responds with `automations_list` (`automations: []`). Admins see root + own scope + local_admin_scope tasks; regular users see only their scope. The same rule (`AutomationAccess` in `vaf/core/automation.py`) decides `update_automation` and `delete_automation`: a task the connection does not see answers exactly like a missing one (`update_automation_result` with `error: "Automation not found"`, `delete_automation_result` with `ok: false`). An update writes only the fields it was sent, onto the task as it is on disk at that moment, under the automation store's lock; another writer that holds that lock for more than five seconds answers `error: "automation store is busy"`, and a lock file that cannot be opened `error: "automation store could not be locked"` (neither text carries a path). `day` and `weekday` of `create_automation` and `update_automation`, and `enabled` of `update_automation`, are read like every lane's (`coerce_schedule_fields`): a day as text or a number is clamped to 1 to 31 and dropped when it does not parse, `enabled` as text is folded and parsed ("false", "0", "no", "off", "nein", "aus" are off; `bool("false")` used to keep it on) and a word that says neither is off, a weekday is lower-cased and a German name mapped. `create_automation` always creates the task enabled: the web UI's create form sends no `enabled`, and a task is switched off with `update_automation`. `create_automation` stores into the connection's own scope and refuses a connection without an account (`error: "No account on this connection"`). Both `create_automation` and `update_automation` accept an optional `trigger` object (`{ kind: "room_message" | "room_reaction", room_id, match?, emoji?, from? }`); when present the task becomes event-driven (`frequency: "on_event"`, no `time`) and runs when the named room says something matching (see [AUTOMATIONS.md](../platform/AUTOMATIONS.md), "Event triggers").
- **Thinking workspace handoffs (per-user):** `get_thinking_workspace_handoffs` (no payload) to list pending handoffs for review. Actions: `approve_thinking_workspace_handoff` (`task_id`, `handoff_id`) and `reject_thinking_workspace_handoff` (`task_id`, `handoff_id`, `reason?`). All operations use the connection's `user_scope_id`. Both ids must be single names of at most 128 UTF-8 bytes; an id that is not (a path, a walk) or is longer than that answers exactly like a missing handoff (`ok: false`, `error: "handoff not found"`), and so does a filesystem error while the handoff is looked up. A handoff that was approved or rejected before is not applied again: it answers `ok: false`, `error: "handoff already decided"`. Decisions of one account run one at a time, also across connections and processes, each on the server's own handoff decision pool (two threads, not the event loop and not its default executor); a worker is held only for one attempt that does not wait for the decision lock (an approved automation update may wait for the automation store's lock: well under a millisecond for a task of a few KB, about 5 ms more per MB of task file, at most five seconds, then "not saved"), the wait itself happens on the event loop, and an account has at most one decision queued or running (a second one answers `error: "handoff is being decided"` at once), so a locked decision lock never holds up another account's decision or another socket's commands (decisions of more than two accounts at the same instant queue for the length of the decisions ahead of them: with the automation store's lock free that is milliseconds, with a very large automation store up to about a second each, never a wait for another decision's lock; while an account's automation store is held by another writer, a worker can be held for up to five seconds by that wait, and a decision queued behind it waits as long); a decision that waited more than five seconds for another one answers `error: "handoff is being decided"`. An invalid id answers "handoff not found" before any wait. A decision that could not be made or saved (the lock file, the handoff or the automation could not be written) answers `error: "handoff decision not saved"`; an approval that was already claimed is then finished by the next approve without creating its automation twice, or given up by a reject while its automation does not exist yet. A reject that finds the claimed approval already in effect finishes it instead and answers `ok: false`, `error: "handoff already approved"`, with the approval's `automation_action_result`, its `new_log` and its notification. Any other refused decision (`ok: false`) sends only this result frame: no `new_log` and no notification. An action with a field of the wrong type is approved with `automation_action_result: { ok: false, error: "invalid automation action" }`. Once a decision is saved, a failure in the bookkeeping after it (archive copy, task status, event, notification) is logged on the server and the reply still reports the decision (`ok: true`, with the approve's `automation_action_result`).
- **Automation planner (per-user):** `get_automation_notes`, `get_automation_todos` (no payload). Create/update/delete: `create_automation_note` (`title?`, `content`, `client_id?`), `create_automation_todo` (`text`, `due_at?`, `client_id?`), `update_automation_todo` (`id`, `text?`, `done?`, `due_at?`), `delete_automation_note` (`id`), `delete_automation_todo` (`id`). Server uses `user_scope_id` from the connection (same as `get_automations`).
- `get_notifications`: optional. Payload: `{ limit?: number }` (default 50). Server responds with `notifications_list` for the connection’s user.
- `contact_reply_decision`: approve or reject a pending contact reply (Front Office). Payload: `{ replyId: string, decision: "approve" | "reject" }`. Server responds with `contact_reply_result` (`ok`, `decision`, `replyId`, optional `error` with its `code`). VAF's web interface sends it no more: nothing sends `contact_reply_pending` (see [FRONT_OFFICE.md](../agents/FRONT_OFFICE.md)). The command and its answer stay on the wire until a protocol version removes them.
- `speaker_confirm_reply`: answer to a speaker-confirmation card. Payload: `{ confirmId, answer: "yes" | "no", name? }` (name only meaningful with `"no"`: stores a named third-party voice profile). The scope is taken from the CONNECTION identity, never from the client. Server responds with `speaker_confirm_result` (`ok`, `outcome`, `ack`, `confirmId`, optional `error`).
- **Speech:** `process_audio` (`{ audio: base64, format?: "wav" }`; the frontend records via MediaRecorder, converts to 16 kHz mono WAV client-side and sets `format: "wav"`; if conversion fails it sends the raw WebM/OGG recording without a `format` field). The backend transcribes via the configured STT lane (cloud provider, Docker Whisper, or local faster-whisper, the last in an executor thread), waiting in that lane's fair queue under the connection's scope ([SPEECH_FEATURES.md](SPEECH_FEATURES.md), "Waiting in line"). `speak` (`{ text }`) requests TTS synthesis, through the TTS queue the same way; `stop_speech` (no payload) stops the machine's own player, for an admin only; anybody else's is ignored without an answer, since what a page reads aloud plays in that browser.

- **Sub-agent window context:** a `chat` message carries `subAgentWindow`
  (`"coder" | "research" | "document" | "librarian"`) while that specialist's
  window is open in this tab. The browser needs no such field - its context is
  read SERVER-side from the lease at send time - but these windows exist only in
  the tab, so the client states the fact. The server validates it against the
  known kinds before storing it in `runtime_state["subagent_window"]` (it ends up
  inside a prompt, so an unchecked client string would be an injection lane) and
  DELETES it when the field is absent, which is the entire close mechanism: the
  client stops sending, the block stops appearing, no close event to miss.
  A sibling `subAgentWindowDetail` says what the person is DOING in the window:
  the idle librarian and coder send the folder being browsed, and the coder adds
  the folder marked as the project with its ABSOLUTE path, which the runner tells
  the model to pass on as `coding_agent`'s `project_path`. It is flattened to
  one line and capped at 200 chars before it is stored - client prose that ends
  up inside a prompt block must not be able to imitate the block's own
  structure - and it lives and dies with the kind. `headless_runner` injects
  both into that one turn and pops them. Guard:
  `tests/test_subagent_window_context.py`.

- **Interactive browser:** `browser_interactive_start` (`{ sessionId, session? }`)
  asks for the interactive lease on the sandbox browser (ownership-gated like every
  session command, a chat the account does not own answered `error` with `code:
  "access_denied"`; identity from the CONNECTION; a repeat from the same window refreshes
  the lease). Persistence is decided SERVER-side - interactive use is always the
  persistent mode, and a client-sent save flag is deliberately not read.
  `browser_interactive_stop`
  (`{ sessionId }`) releases it (a `sessionId` the account does not own is answered
  `access_denied` and stops nothing). The pixel stream itself never rides this socket: the
  reply's `streamPath` names a ticketed proxy path (`/api/browser-vnc/t/<ticket>/...`)
  which the window's iframe loads SAME-ORIGIN (the ticket is the credential there:
  auth-middleware-exempt path, validated per request against the lease, the room-seat
  pattern). An open stream socket is closed with 4403 when its lease or watch grant ends,
  the same code a dead ticket gets at connect, and the relay passes nothing after that end
  in either direction. The close can arrive a moment before the `stopped` state; the
  window's rule that its cover is up whenever the viewer reports no picture applies to that
  gap as to any reconnect. The frontend appends `host` and `port` for the stream socket from
  `getWsBase`, because the dev server cannot proxy websockets; the LAN lane needs both a
  `WebSocketRoute` and an `_WS_ALLOWED` entry in `vaf/network/https_proxy.py`, and that
  relay carries binary frames. Both handlers run the manager's blocking work (container
  probe, cookie transfer) in an executor. See
  [BROWSER_AGENT.md](../agents/BROWSER_AGENT.md#interactive-browser-driving-the-sandbox-by-hand).

- `open_app_room` (no fields): asks for the Veyllo App room of the connection's own account
  (`vaf/core/app_link/room.py` `view`). It names no room and no account, so it cannot ask for
  another account's room; with no paired device it answers `error`. The answer is a
  `room_transcript` with `room.roomKind = "veyllo_app"`, `room.id = room.roomId =
  "app:veyllo_app"`, the three peers (`person`, `vaf_agent`, `app_agent`) in `members_list`,
  `me = "person"`, `agentPeer = "vaf_agent"`, `typing` holding the VAF agent while a turn of
  either of the room's sessions runs, `canManage`/`canInvite` false, no tasks, votes,
  invitations or read positions, and `room.appRoom = { devices, connected, canWrite, reason,
  agentName, handle, sessions }`. Each message adds `toLabel` and, as they apply: `state`
  (`delivered`, `waiting`, `not_delivered`) with `reason` (`removed`, `lane_off`, `expired`,
  `dropped`) and `device` for a line to the app's agent, `code` (how a task ended, or
  `turn_failed`) with `seconds` for a timeout, `pending` for a question whose turn runs or
  waits, `msg` for the person's own line to VAF's agent (the id the page chose for it),
  `resend_of` for a line that sends an earlier one again and `resent` on the line that was
  sent again. A message is a `room_line` like an agent room's (`_line` in
  `vaf/core/app_link/room.py` builds it) and `appRoom` is the shape `app_room_state`. After
  the answer went out the read position moves to the newest line OF THAT ANSWER
  (a line arriving meanwhile stays new), and a move sends `app_room_changed`. The page
  stores `data.room` whole, typed as a `room_view` (`DeclaredShape`). The 3-second
  poll sends `open_app_room` again while that room is open.

- `open_room` (`{ room_id }`): asks for one agent room's transcript. A room is NOT a
  session and deliberately does not travel through `load_session`: `Session.save()`
  rewrites the whole message list, which with N writers is the lost update the room
  store exists to avoid. Membership is checked with the SAME function that built the
  sidebar rows (`_room_rows`), so there is one answer to "is this user in that room";
  a room the caller has not joined is answered with `Access denied`. The reply is
  read-only - writing into a room happens through the agent's room tools or
  `vaf a2a say`. The membership read, the room and the reply are built on the room lane's
  threads (`vaf-room-lane`, see `room_say`).
- `room_typing` (`{ room_id }`): the browser reporting that a human is pressing keys in
  the open room's input box, throttled client-side to one signal per two seconds and
  only while the box carries text. Fire and forget - no reply; the signal lands in an
  in-memory map, the 3-second room poll carries it to the room's other viewers as a
  `typing` entry of kind `keys`, and it expires by clock seconds after the last key.
  It writes nothing to the room store or the A2A wire: the protocol deliberately has no
  typing frame kind, and presence must stay off the transcript. It does READ the store:
  the membership check (`member_room_ids`, the same question `room_say` asks) opens every
  room on this machine, about 0.25 s with one room of 400 lines, so it runs on the room
  lane's threads and only the map write stays on the loop.
- `room_say` (`{ room_id, text }`) and `close_room` (`{ room_id }`): the person at the
  browser acting in a room themselves. They act on the **CLI participant lane**, not on
  a lane of their own: the lanes separate the human from the agent, and a browser and a
  terminal in front of the same person are one actor - a `web` lane would derive a second
  handle and split one person into two members of the same room. If the room reached the
  sidebar because the user's AGENT is in it, speaking makes the user a member too, and
  `Room.join` carries the tenant check. `close_room` is refused for anyone who is neither
  the room's host (the account that opened it) nor a leader; a redeemed ticket sets a
  guest's scope to None, so no guest can ever be the host. Both answer with a fresh
  `room_transcript` read from the store rather than an echo of what was sent.
  The store work of every room command of the socket (`open_room`, `room_typing`'s
  membership check, `room_say`, `close_room`, `delete_room`, `kick_peer`, `rename_room`,
  `set_room_agent_mode`, `cast_room_vote`, `room_react`, `room_task_history`, the
  invitation commands and the answer at the door) and the `room_transcript` it answers with
  run on a pool of their own (`vaf-room-lane`, four
  threads), not on the server's event loop and not on the default executor: room calls read
  and decrypt the room's files and grow with its length (a room of 800 lines costs about
  0.16 s per line written and 0.12 s per view), and on the loop five lines into a long room
  stalled every connection for 1.4 s. One socket's commands still run one at a time, in
  order. One account writes at most 60 lines, reactions and ballots (`room_say`,
  `room_react`, `cast_room_vote`) in any minute (`ROOM_WRITES_PER_MINUTE`, a
  `vaf.RateWindow` keyed by the account), asked on the loop before any store work; the 61st
  is answered `{"type": "error", "code": "room_rate", "message": "Too many room messages in
  a minute. Wait a moment and write again.", "client_id": "<the refused write's id>"}` and
  writes nothing. Every `room_say`, `room_react` and `cast_room_vote` the page sends carries
  `client_id` (a UUID; anything else is echoed as ""), and the `room_transcript` that answers
  it carries it back as `ack`: the page settles a write only by that id, never by matching
  text. The page words the refusal from its catalogues by the code: only the named write is
  settled, a refused line leaves the pending list and goes back into the box when the box is
  empty and its own room is still on screen (never into another room's box), a refused
  reaction or ballot gives nothing back, and the room shows
  `appRoomRateLimited` above the box (the amber status notice the Veyllo App room uses)
  until the next line, reaction or ballot, or until another room is on screen. The transcript is built for a MEMBER
  only: membership is asked again of the room where the transcript is read, so an account
  removed while its build waited for a thread is sent nothing, and an account that is only
  invited gets the door. NAMED BOUNDARY: the four threads are shared by every account, and
  the reads (`open_room`, the 3-second poll) are not charged, so an account with many
  sockets delays the others' refresh (another account's `open_room` waited 0.28 s with 8
  competing sockets and 1.2 s with 24, each build stubbed to 0.2 s); one queued read per
  account and room is the follow-up. The sidebar list (`get_sessions`, the list on connect
  and every `session_list` broadcast) is built on the same threads: it opens every room on
  this machine to find the account's rows (150 ms with one room of 400 lines, 300 ms at 800,
  also for an account in no room), and the page asks for it after every room write (the read
  mark's `rooms_changed`). So do the workspace routes, whose fallback for a room id reads
  every room the same way.
- `kick_peer` (`{ room_id, peer }`) and `rename_room` (`{ room_id, title }`): the same lane
  and the same membership check. `kick_peer` is decided by the ROOM - a leader in its chain
  or the room's host, never against one of the room's own host handles - so the browser adds
  no rule of its own; `room_transcript.room.canManage` and each member's `protected` flag
  exist so the view can leave the button off rather than offer one that is refused.
  `rename_room` changes the manifest topic and is host-only; it deliberately writes no
  frame, because a topic is a property of the room and not something anybody said.
- `delete_room` (`{ room_id }`) and `set_room_agent_mode` (`{ room_id, mode }`): the same lane
  and membership check as `room_say`. `delete_room` closes the room first and then deletes
  it, the room deciding who may (its host only; anyone else is refused with `room_refused`);
  the answer is the `session_list` pushed to every connection of the account, not a
  transcript. If the shared folder, or part of it, is still there, an `error` with the code
  `room_files_left` follows.
  `set_room_agent_mode` sets the mode of the caller's OWN agent in that room (one
  of the room's modes; the handle is derived from the caller's account, so another account's
  agent is unreachable) and answers with a fresh `room_transcript`; an unknown mode or an
  agent that is not in the room is refused with `room_refused`.
- `room_task_history` (`{ room_id }`): the room's whole task record, answered with
  `room_task_history` (`{ roomId, tasks }`, up to 400, each `{ id, title, status,
  assignee, requester, result, reports, started, ts }`, the shape `room_task_record`; a room
  that cannot be read answers an empty `tasks`, a non-member `access_denied`). Deliberately
  NOT part of
  `room_transcript`: that payload is polled every three seconds, and a room that has
  run for a month would pay for its entire history on every tick. The transcript
  carries a WINDOW of finished work (thirty minutes); this is the record behind it,
  fetched when somebody opens it.
- `invite_account` (`{ room_id, account, ttl? }`), `revoke_room_invite` (`{ room_id,
  invitation_id }`), `room_invite_agent` (`{ room_id, display, ttl? }`),
  `room_invitation_text` (`{ room_id, invitation_id }`) and `room_invite_candidates`
  (`{ room_id }`): a MEMBER handing out, withdrawing or reading the room's
  invitations. Members only (`member_room_ids`), and deliberately NOT part of the
  acting block above: that block joins a non-member the moment they speak, and
  looking at invitations must never make anybody a member. `invite_account` names
  a VAF account by user name (resolved to its scope off the loop); on a room that
  holds one account it first opens the room to other accounts (`Room.open_to_accounts`,
  which the panel warned about before the click), then `Room.invite_account` mints
  the invitation, the invitee's bell and sidebar are told
  (`user_notifications.announce_room_invitation`)
  and `room_account_invited` is logged. `room_invite_agent` mints the briefing exactly
  as `vaf a2a invite` does and answers with `room_invitation`; `room_invitation_text`
  rebuilds the briefing of an OPEN agent ticket (address and checksum looked up afresh)
  so closing the panel never costs a second ticket. All but the two lookups answer
  with a fresh `room_transcript`, whose `invitations` list is where the outcome shows.
- `accept_room_invite` and `decline_room_invite` (`{ room_id }`): the INVITEE at the
  door. Membership is exactly what they do not have, so the check is the invitation
  itself - the `invited` row `_room_rows` built for them - and the framework does the
  rest in one step (`Room.accept_invitation`: admission onto the guest list, then the
  join on the person's CLI lane; `decline_invitation` spends the ticket and keeps the
  answer). Both push a fresh `session_list` to every screen of that person (the door
  becomes a room, or leaves the list); accepting also answers with the room's
  transcript, and logs `room_account_admitted`.
- `cast_room_vote` (`{ room_id, vote_id, choice }`): the person voting in an open
  question, on the same CLI lane. The choice is RESOLVED against the vote's options by
  the room at ingest, not here - a shortened answer lands on the option it means, and one
  that matches nothing is refused with the options named. Answers with a fresh
  `room_transcript`, so the card redraws from the store rather than from the click.
- `room_react` (`{ room_id, reply_to, emoji }`): the person putting an emoji on one
  message, on the same CLI lane. The room writes the line (the text is synthesized from
  the emoji at compose), so the browser sends the emoji and the id and nothing else;
  a reaction wakes nobody and counts as unread for nobody. Answers with a fresh
  `room_transcript`, where the chip appears under its message.
- `stop_generation` (`{ sessionId?, scope? }`): the Stop button. Without `sessionId` the
  connection's current session is used, and with neither nothing happens and no frame is sent. A
  session the caller does not own stops nothing; it is logged and answered `error` (`code:
  "access_denied"`, `command: "stop_generation"`; `_ws_session_owner_ok`, `allow_missing`). The call goes to `vaf.stop_session` (the generation, queued follow-ups, a
  waiting confirmation) and cancels the session's in-flight attachment indexing. A stop while
  nothing of the chat runs drops its queued messages and leaves the next one alone. A running
  sub-agent is stopped only with `scope: "all"`. Answered with `generation_stopped`
  (`{ sessionId, subagentsKept }`).
- `artifact_edit` (`{ sessionId?, file, code, source? }`): the artifact panel saving an edit
  (debounced 500 ms in `page.tsx`). Ownership-gated like the session commands (`allow_missing`);
  a refusal answers `error` (`code: "access_denied"`). Stores `{ file, code, updatedAt, source }`
  (`source` defaults to `"web"`) in `runtime_state["artifact"]` and sends `artifact_update` to
  every connection on that session (`broadcast_to_session`). A failed load or save (a chat with
  no file included) answers `{"type":"error","code":"failed","message":"The artifact could not
  be saved","command":"artifact_edit","sessionId":"<the chat>"}` and sends no
  `artifact_update`; a failed echo after a save that happened is only logged. Both answers name
  the chat the save was for in `sessionId` (the id the client sent, or its default chat), since
  a page saves for chats it has left; the page lets these two through its filter of other
  chats' frames and marks only that chat.
- `get_autosuggest` (`{ text }`): the inline completion of the chat input, suggested only from
  what this account has typed (`autosuggest_for`). Answered with `autosuggest_result`
  (`{ text, suggestion }`). An empty `text`, or a connection without an account, gets no reply.
  Nothing waits for a suggestion: the lookup, the first read of the account's corpus and the
  learning from a sent message run on one worker thread, never on the event loop, so no other
  frame of any connection is held up. A newer ask of the same connection drops the one before
  it, and an answer later than 1 s is not sent, so a client must not wait for one. Only the last
  words count: the server looks up the last 1,000 characters and leaves an ask of more than
  100,000 unanswered. The page sends whole words from the end of the text, 200 characters at
  most, and asks after 300 ms without a key.
- `learn_document_start` (`{ sessionId?, name, id? }`): the learn button of the Document Viewer (see
  [WEB_UI.md](WEB_UI.md)). Ownership-gated. The file is the stored path of the
  `sidebar_documents` entry with that `id`, or without an `id` of the first one called `name`; it must lie inside the session's attachments
  directory and must be one the account may read (otherwise `no_persisted_file`); a path from
  the client is never used. Spawns a `learn_agent` sub-agent and answers
  `learn_started` (`{ sessionId, id, name, taskId }`), `id` the document's, also when the command
  named it by `name`. A refusal answers `learn_denied`
  (`{ sessionId, id, name, reason, message? }`, `reason` one of `missing_session_or_name`, `not_owned`,
  `tool_not_allowed` (the account's list does not hold `learn_document`), `permission_unreadable`
  (that list could not be read just now; asking again later can work), `no_persisted_file`,
  `already_learning`, `already_learned`, `spawn_failed`). `message` is a sentence in English and comes
  with `already_learned`, `tool_not_allowed` and `permission_unreadable`.
- `learn_document_cancel` (`{ sessionId?, taskId }`): touches the job's cancel flag file, which
  the job reads at its next batch boundary. It does this only when the caller owns the session
  and `taskId` is an active task of that session. Not answered on success (the job's
  `learn_state` reports the stop). A refusal answers `error`: `invalid_command` without a
  `taskId`; `access_denied` for a chat the caller does not own, and the same for a task that is
  not one of that chat's, whether it belongs to another chat or does not exist, so the command
  tells nothing about another account's task ids.
- `save_config` (`{ config }`): the Settings save; it runs the same function as
  `PATCH /api/config`, `Config.apply_settings_save`. A body that is not an object, nests too deep, is larger than 4 MB (an ordinary
  account's: 512 KB) or holds text UTF-8 cannot
  encode is answered `config_saved` with `status: "error"`. Route-owned keys are dropped for
  everyone. For a non-admin, `split_connection_toggles` stores only the account's own choices,
  `tts_auto_speak` and its channel switches; every other key goes without a word and the reply
  still says `success`. So do the keys server mode holds, and a `telegram_config` or
  `discord_config` without a bot token while nothing is stored for that bot (a page loaded before a
  disconnect): send `bot_token` with the block when you set a bot up. API keys move into the encrypted store, and a key the key ring refuses
  saves nothing (`status: "error"`). The same answer comes when `config.json` cannot be read or
  written now, and for settings that carry `_settings_could_not_be_read`: they were answered while
  the file could not be read and are only the defaults, so fetch them again before the next save.
  `PATCH /api/config` answers both with 503. On success the server queues `RELOAD_CONFIG` (priority 1,
  ahead of waiting chats) and answers `config_saved` (`{ status: "success", requires_refresh }`,
  true when `provider` changed). An empty object `{}` gets no reply.
- `get_api_models` (`{ provider?, api_key? }`, `provider` defaults to `"openai"`): the Settings
  model picker, read from the provider's discovery URL (`provider_registry.models_discovery`).
  When the payload has no `api_key`, the stored key is used (`resolve_api_key`); the key never
  leaves the server. Answered with `api_models_list` (`{ provider, models }`). A provider with no
  remote listing, a missing key, an HTTP error and an exception all give an empty `models` list
  with no error field.
- **Local models:** `get_model_preview` (`{ repo_id }`) answers `model_preview`
  (`{ repo_id, card_content, gguf_files }`, the files as `{ filename, size_bytes }` sorted by
  size, or `error`). The Hugging Face calls run directly on the server's event loop, not in an
  executor. `download_model` (`{ repo_id, filename? }`) is admin-only and is refused while the
  installation profile forbids local inference. Without `filename` it downloads the smallest
  GGUF in the repo. It streams `model_download_progress`
  (`{ progress_pct, bytes_done, bytes_total, speed_str }`) and ends with `model_download_done`
  (`{ success, error, code, models }`); every refusal is a `model_download_done` with
  `success: false`. `cancel_model_download` (no payload) cancels this socket's own download.
  Any other running download (the first-run GGUF, a vLLM model of an engine switch) can be
  cancelled only by an admin. It is never answered: a refused cancel is silent.
- `get_maintenance_status` (no payload): the snapshot for a client that connects during a
  maintenance job; `page.tsx` and the attached terminal send it on connect. Answered with `maintenance_progress`
  (`{ kind, active, done, total, pct, phase, error }`). A finished job is answered as no job
  (`kind: ""`, `active: false`), so a reload does not show its closing banner again.
- **Custom tools (admin):** `create_custom_tool` (`{ name, code, shared_with? }`, `name` in
  lowercase snake_case, `shared_with` defaulting to `["*"]`) writes `<name>.py` and registers it
  once it holds a `BaseTool` subclass. `update_custom_tool` (`{ name, code }`) replaces a
  registered tool's source, and `delete_custom_tool` (`{ name }`) removes it.
  `update_custom_tool_permissions` (`{ name, shared_with }`) sets who sees the tool: `["*"]`
  everyone, `[]` admins only, or a list of scope ids. Each write hot-reloads the agent's tools.
  The replies are `custom_tool_created`, `custom_tool_updated`, `custom_tool_deleted` (`{ name }`)
  or `custom_tool_permissions_updated` (`{ name, shared_with }`), followed by a fresh `tools_list`
  to every connection, filtered per account.
- `get_custom_tool_source` (`{ name }`) and `get_custom_tool_users` (no payload): the first
  answers `custom_tool_source` (`{ name, source }`), the second `custom_tool_users` (`{ users }`: the active
  non-admin accounts as `{ id, username, user_scope_id, role }`, or an empty list when the
  account database cannot be read). For all six custom-tool types, a non-admin and every failure
  get `custom_tool_error` (`{ error }`). The editor also sends `shared_with` with
  `update_custom_tool`, but that branch does not read it. No browser code sends
  `get_custom_tool_source` or `update_custom_tool_permissions`.
- **Workflows (admin):** `create_workflow` (`{ workflow_id, name, description?, triggers?,
  steps }`) writes `~/.vaf/workflows/<workflow_id>.py` (`workflow_id` in lowercase snake_case, a
  taken id refused). `update_workflow` (the same fields) and `delete_workflow`
  (`{ workflow_id }`) act only on such user files: the id of a built-in workflow
  (`templates.is_builtin_workflow`) is refused with `invalid_command`, and an id that names
  neither, such as one deleted in another tab, answers `not_found`. A non-empty
  `name` and at least one step are required. The replies are `workflow_created`,
  `workflow_updated` or `workflow_deleted` (`{ workflow_id }`), followed by a fresh
  `workflows_list` to this socket only. A non-admin and every failure get `workflow_error`
  (`{ error, code }`).
- **Skills:** `get_skills` (no payload) is answered for every account with `skills_list`
  (`{ skills }`). An admin gets every skill, invalid ones included, each with its SKILL.md
  `source` and `can_manage: true`. Any other account gets only the skills shared with its scope,
  with `can_manage: false`. All other skill types are admin-only and answer a non-admin, and every
  failure, with `skill_error` (`{ error }`). After a successful write every connection gets a
  fresh `skills_list`, filtered per account.
- `create_skill` / `update_skill` (`{ skill_id, skill_md? }` or
  `{ skill_id, name, description, body }`, plus `shared_with?` and `override?`) check the
  SKILL.md before writing. Separate fields are merged into the existing frontmatter rather than
  replacing it. Creating under a taken id, a shipped one included, is refused; updating a shipped
  skill saves a user copy that replaces it. A HIGH scan result blocks unless `override` is set
  and answers `skill_error` with `scan` and `can_override: true`. Success answers `skill_created`
  or `skill_updated` (`{ skill_id }`); `update_skill` without `shared_with` keeps the stored
  sharing.
- `upload_skill` (`{ data: base64 zip, shared_with?, override? }`): imports a folder bundle
  under the same scan rule as `create_skill` and answers `skill_created`.
- `delete_skill` (`{ skill_id }`), `update_skill_permissions` (`{ skill_id, shared_with }`) and
  `get_skill_source` (`{ skill_id }`): answered with `skill_deleted`,
  `skill_permissions_updated` and `skill_source` (`{ skill_id, source }`). No browser code sends
  the last two; an admin's `skills_list` already carries the source.
- **Trusted sources:** `get_trusted_sources` (no payload) answers `trusted_sources_list`
  (`{ categories }`, custom categories first, each `{ id, name, description, is_custom, sources }`).
  Four types change the list: `add_trusted_source` (`{ category_id?, name, url }`; `category_id`
  defaults to `custom`, the domain is taken from the URL, the trust score is 6),
  `create_trusted_category` (`{ name }`; an existing name is refused),
  `delete_trusted_category` (`{ category_id }`, also read as `categoryId`; custom categories
  only) and `remove_trusted_source` (`{ domain, is_custom? }`; deletes a custom source, or adds a
  shipped one to `trusted_sources_disabled`). All four answer `trusted_source_updated`
  (`{ ok, categories }` or `{ ok: false, error, code }`). The list belongs to the whole
  installation, so the four are for administrators: another account is answered with
  `code: "admin_required"` and nothing is changed; reading stays open to every account. The
  stored domain is the host name of the URL without one leading `www.` (`www.de` stays whole),
  a name with letters outside ASCII in its `xn--` form. An address without a usable host name,
  for example one with a blank or a quote in it, is refused with `code: "invalid_command"`.
- **Voice calls** (the turn pipeline and every server frame:
  [VOICE_AGENT.md](../agents/VOICE_AGENT.md#websocket-events)). A call is keyed on the
  connection. Its scope is the connection's account, or the local admin's scope for a connection
  without one. `voice_call_start` (`{ ui_lang?, sessionId? }`) answers `voice_call_started`
  (`{ ok, lang, exclusive, reason, server_endpoint }`); it may push `model_state` while a local
  model loads, and when the lane is ready it sends a greeting `voice_call_reply`
  (`greeting: true`). The language is the account's preferred language, then
  `default_language`, then `ui_lang`; `sessionId` only feeds a digest of the open chat, built
  only when the caller owns that chat. `voice_call_turn` (`{ audio, format: "wav", sessionId?,
  main_busy?, pending_task?, timings? }`) answers `voice_call_reply` or `voice_call_error`
  (`error` is a token: `no_call` with `code: "not_found"`, `bad_format` with `invalid_command`,
  `busy` with `busy`, an outcome of the turn engine (`busy_local` with `busy` while the chat or
  a sub-agent holds the local model, `no_speech` and `llm_failed` with `failed`), or
  `session_not_owned` with `access_denied` when a delegation would be queued into a chat the
  caller does not own). `voice_call_chunk`
  (`{ pcm }`) feeds the semantic endpointer and answers only `voice_turn_end`
  (`{ reason: "semantic" }`); it is ignored with no call or with that lane off.
  `voice_call_reset` (no payload, no reply) clears the endpointer state. `voice_call_speak`
  (`{ text }`) speaks a delegated result with its reasoning stripped, adds it to the call
  history and answers `speaker_enroll_tts` (`{ audio }`, null when TTS failed or ran out of
  time). `voice_call_end` (no payload) drops the call and its transcript and always answers
  `voice_call_ended`.
- **Speaker enrollment and profile** (see
  [SPEECH_FEATURES.md](SPEECH_FEATURES.md#speaker-identification-and-the-confirmation-flow)):
  `speaker_enroll_start` (`{ ui_lang? }`, default `"en"`) answers `speaker_enroll_started`
  (`{ target_seconds, max_rounds, lang, lines }`); `speaker_enroll_round`
  (`{ audio, format: "wav" }`) answers `speaker_enroll_round_result` (`ok: false,
  quality: "bad_format"` without a WAV); `speaker_enroll_finalize` (`{ display_name? }`)
  answers `speaker_profile` (`{ profile, saved }`); `speaker_enroll_abort` answers
  `speaker_enroll_aborted`; `speaker_enroll_speak` (`{ text }`) answers `speaker_enroll_tts`
  (`{ audio }`, null on failure); `speaker_profile_get` answers `speaker_profile`
  (`{ profile, enabled }`); `speaker_profile_delete` deletes the profile, abandons a running
  enrollment and answers `speaker_profile` (`{ profile: null }`). All of these act on the
  connection's own scope, or the local admin's for a connection without an account; the
  payload never names a scope.
- Two more optional fields of `chat`, for a terminal attached to the service;
  neither is stored, in the chat or as its goal, and `content` stays the line as typed:

  | Field | Shape | Meaning |
  |---|---|---|
  | `workFolder` | text | the absolute folder the message was typed in. The agent works there for this one turn: relative paths, commands, the coder, the project's `VAF.md`, the folder a confirmation trusts. It is a claim of the client, judged for the connection's account when the turn starts ([USER_ISOLATION.md](../security/USER_ISOLATION.md)); a folder that cannot be used is said in the chat (`new_log`), and the turn runs without it. Empty says that the terminal's folder is gone: the agent is told to use full paths. From another machine it is ignored. |
  | `atFiles` | `[{ path, content }]` | the texts of the files `content` names as `@path`, by the path as typed. The agent reads them in place of the tokens; one that no token names is dropped, and the server opens no path. |

  A field of the wrong type, or files that would make a message of more than 16,777,216
  characters, answers `invalid_command` with `command: "chat"`, and nothing is queued.
- An example `chat` frame, with the optional fields of the Document Editor:

  ```json
  {
    "type": "chat",
    "content": "User message text",
    "sessionId": "web-chat-1",
    "sidebarDocuments": [],
    "editorDocument": { "name": "Document title", "content": "Plain text of editor body" },
    "editorSelections": [{ "start": 0, "end": 10, "text": "selected text" }]
  }
  ```

### Server → Client

- `app_room_changed` (no payload): the user's Veyllo App room changed (a line written on VAF,
  a line of the app's agent, a delivery, a task of the VAF agent, a device paired or removed,
  the room read). Announced with `vaf.announce_change(scope, "app_room_changed")` in
  `vaf/core/app_link/room.py`, and sent by the web listener to that account's connections
  only (`push_update_to_user`). A signal, not the room: the browser answers with
  `get_sessions` (the row's count) and, while the room is open, `open_app_room`.

- `rooms_changed` (no payload): the user's room list changed outside a socket command
  (the agent opened or joined a room in a tool call). A signal, not the list: the browser
  answers with `get_sessions`. Announced with `vaf.announce_change(scope, "rooms_changed")`
  (an event on the port, `vaf/core/agent_events.py`); the web listener
  (`_deliver_agent_event` in `vaf/harness/web_interface.py`) sends it to that account's
  connections only, and nothing without an account. The four signals of this kind
  (`app_room_changed`, `rooms_changed`, `calendar_changed`, `inbox_changed`) go the same way.

- `calendar_changed` (no payload): the user's calendar changed (a tool, a route, or a sync
  sweep that changed rows). The page bumps `calendarVersion`, and the open calendar window
  and the Calendar Dashboard refetch what they show. Announced with
  `vaf.announce_change(scope, "calendar_changed")`, the same primitive; see
  [CALENDAR_INTEGRATION.md](../integrations/CALENDAR_INTEGRATION.md).

- `inbox_changed` (no payload): a conversation list of the user changed (a stored message,
  a read or done mark, a mail sync that saw new mail, flag updates or vanished messages, a
  read-flag change from the mail window). A signal, not the rows: the inbox window, the
  footer badge and the channel windows refetch what they show. Announced with
  `vaf.announce_change(scope, "inbox_changed")`, the same primitive, throttled per scope in
  the message store;
  see [INBOX.md](../integrations/INBOX.md).

- `outbound_held` (no payload): the agent prepared an outward message on THIS session's chat
  turn and it is parked for the person instead of sent (a mail draft in the mail outbox, or a
  parked WhatsApp call in `held_sends`; see
  [`vaf/core/outbound_hold.py`](../../vaf/core/outbound_hold.py)). A signal, not the draft,
  for the same reason as `inbox_changed` and one more: the two lanes park in different stores
  and neither id belongs in a chat event, so the cards read `GET /api/outbox?session_id=&settled=true`
  (every draft of the chat, decided ones included) and cannot disagree with the store. The
  turn that parked the draft ends right after it, and a Send from the card queues a wake turn
  for the chat whose trigger arrives as `agent_message_append` with `kind="draft"`, drawn as a
  wake row like a timer's. Published as a chat event by the agent's post-dispatch hook
  whenever a tool result carries the held marker (the web listener pushes it to the session,
  without one to the room of a room turn, else to the account's connections, and nowhere
  without an account), so mail and messenger need one line between
  them. The same moment also publishes `session_unread` for that chat, so a person who has moved to another
  conversation sees the chat list's red dot on the one that is waiting; the browser ignores
  that dot for the chat it is showing, which makes it exactly the "somewhere else" signal.

- `browser_interactive_state` (`{ sessionId, status, reason, saving, streamPath, viewerConnected?, resumable? }`):
  the interactive-browser lease verdict and lifecycle, every state built by `lease_state`
  (`vaf/core/browser_interactive.py`) in that key order. `status` is one of `active`
  (streamPath set, the window's iframe loads it), `stopped` (with `reason`: `user`,
  `superseded` by the same user's newer window, `agent_takeover`, `agent_done`,
  `viewer_gone` after the 120s grace, `browser_restarted`, `account_revoked` when the
  holder's account was deactivated or deleted), `busy` (deliberately without saying who:
  `other_user`, a different user holds the lease; `in_use`, another VAF process holds the
  shared browser; `transfer_running`, the previous holder's files are still moving;
  `not_owner`, a stop by someone who does not hold the lease; `pool_exhausted`, the strict
  per-user pool has no instance left), `agent_active` (`agent_run`), or `error`
  (`browser_unavailable`, `handover_failed` when the profile could not be handed over
  safely). `viewerConnected` rides on `active`, `agent_active` and `error`, and turns true
  once the stream viewer has drawn its first real frame. An `agent_active` sent to the
  session that OWNS the run carries a streamPath of its own: the run's watch-only live view
  (the URL carries the viewer's `view_only` setting); to every other session the field stays
  empty - the ticket is the capability. A `stopped`/`agent_done` at a run's end carries
  `resumable`: `true` when the run evicted that session's own interactive lease at its
  start, `false` when it only tells the last window the browser is free; on `true` the
  frontend re-sends `browser_interactive_start` instead of letting the window close, which
  is how a person's hand-opened browser survives an agent run that only borrowed it. A state
  that changes the lease (`active`, a `stopped` of a lease that existed, `superseded` to the
  older window, the run's watch grant and its end) is broadcast to the session it concerns;
  a start or a stop also answers the requesting connection directly. A refusal (every
  `busy` and `error`, the `agent_active` and `account_revoked` answers of a start, a stop
  with no lease) is only that direct reply, so no other window sees it. Declared in
  `VAF_LIVE_VIEW_TYPES` and `VAF_LIVE_VIEW_FIELDS` (`vaf/core/progress.py`), so
  `tests/test_live_view_wire_types.py` pins the page.tsx handler, the fields it reads and
  the builder to it.

- `room_transcript`: answers `open_room`. The frontend adopts it into the view ONLY
  when it answers the room click the person just made (a pending mark set at the
  click, cleared on any session switch) or refreshes the room already on screen -
  the 3-second poll's last in-flight answer otherwise lands AFTER a switch to a
  chat and re-opens the room the person just left (measured live: on a slow server
  every attempt to leave the room bounced back within seconds).
  Payload: `{ room, messages, ack }`, where `ack` is set only on the answer to a write and
  names it (the write's `client_id`, see `room_say`), `room`
  carries `{ id, roomId, title, topic, mission, roomKind, role, closed, createdAt,
  members, members_list, me, agentPeer, agentMode, agentWorkers, canManage, canInvite,
  shared, invitations, typing, readPositions, tasks, votes }` (and `invited` for the door,
  `appRoom` for the Veyllo App room, see `open_app_room`) and each message
  is `{ id, peer, label, role, kind, text, ts, lamport, to, files, verdict, reply_to }`.
  These objects are declared shapes (`vaf/harness/ws_protocol.py`, `PAYLOAD_SHAPES`):
  `room_view` the room, `room_line` a message, `room_member` a member, `room_invited` the
  door's invitation, `room_typing`, `room_read_position`, `room_worker`, `room_task`,
  `room_vote` with its `room_ballot`s and `room_invitation_entry`. A value the room passes on
  as its store or its folds hold it is a plain field, not a shape: a message's `to` and
  `files`, a member's `card` and `can`, a task's `progress`, a vote's `tally`, `options` and
  `waitingFor`.
  `reply_to` is the message a line answers or reacts to; a `reaction` frame is never
  drawn as a line of its own but as an emoji chip under that message.
  `files` names entries in the room's shared folder the message points at, a
  reference and never the bytes. `verdict` is what a reader may conclude about who
  WROTE the message: `unsigned` (nobody claimed, the ordinary case and not a
  complaint), `valid`, `foreign_key` (a real signature by a key that peer never
  published here), `invalid` (the only one that accuses anybody), or `unreadable` (a
  claim this version cannot parse). The VERDICT travels and never the signature - the
  browser has no use for key material, and this payload is rebuilt field by field, so
  what is not named here does not arrive. **Already in canonical order** - the server sorts by `(lamport, sender, seq)` so every surface shows the same
  sequence, and a frontend that re-sorted by `ts` would undo it, because the wall clocks
  of two machines in one room do not agree. `label` is the speaker's name, with a number
  when two names collide ("Codex1", "Bob.2"), resolved by the room so that four renderers cannot disagree about what
  to call the same peer; `me` names the peer that is this user's own agent, which is
  how the view tells it apart from the strangers.
  `room.members_list` names everyone in the room (`peer`, `label`, `role`), sorted by
  label, so the header can list them rather than only counting them. Each member also
  carries its self-description `card`, `stale` (its lease lapsed), `lease` (the raw lease
  time, so a reader can say when), `can` (what its role may send, from the table that
  enforces it), `protected` (a host handle, which offers no remove button), and
  `kind` (`human` / `agent` / `unknown`), `partner` and `partnerLabel`: who
  belongs to whom, DERIVED by the room from the account each handle was built from and
  never read from a member's own record - a member could otherwise name itself somebody
  else's partner. A guest that arrived on an invitation and named no account is paired
  only when its join carries its owner's attestation, which the room checks against the
  log the same way (A2A_PROTOCOL.md, Signing); otherwise `unknown` is the honest answer,
  and a surface must not draw it as one of the other two.
  `room.typing` holds who is composing, each `{ peer, label, kind }` (`turn` for the host
  agent's running turn, `keys` for a person pressing keys), and `room.readPositions` every
  other member's read receipt, `{ peer, label, readTo, readAt }`. `room.agentWorkers` holds
  the viewer's own agent's workers, each `{ type, status, task, done, total, started }`.
  `room.tasks` and `room.votes` are DERIVED server-side from the same frames (the task
  board and the vote fold), never stored: two surfaces cannot then disagree about what
  "working" means or who abstained. A task carries `{ id, title, status, requester,
  assignee, reports, ts, quiet, silentFor, result, progress }`. A vote carries
  `{ id, question, options, askedBy, tally, voted, waitingFor, closed, deadline,
  everyoneVoted, mine, ballots }`, each ballot `{ label, choice }`. `deadline` is an epoch second and the browser runs
  its countdown off it, rather than off a seconds-left recomputed each poll - a clock
  that only moves when a poll lands stutters. A vote LEAVES this list when the room has
  written its result (a `tally` frame, which arrives as an ordinary message), so the
  card and the result change places instead of both being absent for a moment.
  `room.invitations` is every invitation the room handed out - accounts and agents in
  ONE list, as `Room.invitations` answers it - each `{ id, kind, display, status,
  invitedBy, mintedAt, expiresAt, decidedAt, acceptedAs }` with `status` one of
  `pending`, `accepted`, `declined`, `revoked`, `expired`; the browser runs the
  "expires in" line off `expiresAt` on a slow tick of its own. `canInvite` is the
  room's own rule (host or leader) so the panel offers the invite tab only where the
  room would say yes; `shared` says whether the room is open to other accounts.
  For an INVITED viewer the same message type carries the DOOR instead: `room.invited`
  (`{ by, expiresAt, invitationId }`), `role` empty, `members_list` by label only and
  `messages` EMPTY - nothing said in the room reaches an account that has not
  accepted, not a line and not a file name (`_send_room_door`). The page stores `room` and
  `messages` whole, typed with `DeclaredShape` against these shapes, so a field added here is
  declared in its shape and named in the page's type in the same change, or the web build
  fails.
- `room_invite_candidates` (`{ roomId, accounts, directory }`): the accounts on this
  machine a member could invite, NAMES ONLY (`username`, `online`, `state` of
  `member` / `invited` / `open`, `expiresAt`; the shape `room_invite_account`), never the
  admin's user table. With `a2a_room_invite_directory` off a non-admin gets
  `directory: false` and an empty list, and the panel offers a name field instead.
- `room_invitation` (`{ roomId, invitation: { id, display, role, expiresAt,
  briefing } }`): the briefing of one agent invitation, freshly minted or shown again
  (`invitation` is the shape `room_invitation_brief`).

- `sidebar_documents_set`: sent after processing `set_sidebar_documents`. Payload: `{ contents: Array<{ id, name, content, data?, mimeType?, htmlContent?, path?, previewSha256?, kept? }>, sessionId?, error? }`. Each entry has an `id`, the same for as long as the document is in the chat (a document stored before there were ids gets one that is the same at every load), and `name` and `content` (extracted text for the LLM); `data` (base64) and `mimeType` for display; `path` is the file the server saved in the chat's attachments folder, or a sentence when it saved none ("Hochgeladen über Web-UI (kein lokaler Pfad)", never a fake path); for a report and for a file opened by the agent's `document_viewer` it is the file itself, for a cloud file the copy saved with the chat ("Cloud (provider): name" when that failed). When Gotenberg is available, Office docs (.docx, .xlsx, .pptx, .odt, .ods, .odp) are converted to PDF on the backend and returned as `mimeType: application/pdf` with `data` (PDF base64), so the frontend uses the PDF viewer for original layout; `previewSha256` is then that PDF's digest. `kept: true` marks a document the chat already had: the entry has its stored fields and no `data`, so a client keeps the bytes it holds (the one exception: bytes an older version stored in the chat that could not be saved as a file are in the entry). An entry without `data` and without `kept` for a document the client just sent was refused or could not be converted. With `error` nothing was stored. A client that knows no ids and sends the list again (`set_sidebar_documents`) sends such a document as it was answered, the PDF under the Office name: the server knows it by name and digest among the chat's stored documents and answers with the stored `content` and `path`, converting and saving nothing. A PDF under an Office name that matches none is read, saved and shown as the PDF it is. Without Gotenberg, the backend provides `htmlContent` or the frontend falls back to client-side mammoth.js for DOCX. A file the package checks refuse (`checked_office_bytes`: too large unpacked, or not a valid file of its kind) is converted by neither: its entry has no `data` and no `mimeType`, `htmlContent` says why, and for OpenDocument so does `content` (`[ERROR] <name>: <reason>`). The `content` of an OpenDocument file is read from the PDF made of it; without one it is an `[ERROR]` sentence that says the converter gave no result or is busy. An Excel workbook (.xlsx, .xlsm) with a saved `path` is NOT converted: it keeps its own `data` and `mimeType`, and the Document Viewer draws it with the spreadsheet grid from `GET /api/file/xlsx-model?path=...` (WEB_UI.md section 7b). `web/lib/sidebarDocuments.ts` builds the page's documents from this frame and from `sidebar_documents_restored`, field by field and by `id` alone; an unforwarded `path` (a string only) would show an attached workbook as its extracted text after a reload. The agent's `document_viewer` and `cloud_storage` (`show_in_viewer`) publish the same frame on the event port (`{ contents }`: the chat's attachment list as stored, with `data` for the document that is new and for no other), and the web listener sends it with `_push_session_update`; masked like every port event, and never sent when the masking withheld `contents`, because a frame without it clears the panel. The masking reaches the text fields only: an entry's `content` shows a password typed in the chat as `[redacted]`, while `data` (the file's bytes in base64, from which the viewer draws a PDF, an Office file or a workbook) is sent as stored, and so is `sidebar_documents_restored` after a reload, which sends the stored `content` to the chat's own browser.
- `document_preview_wait` (`{ sessionId, name, position, eta_ms, waited_ms }`): an Office document's conversion waits in the `gotenberg` fair queue. Sent only after it has waited half a second (`PREVIEW_WAIT_GRACE_S`), then on each change of place, and with `position: 0` when its turn comes; a conversion granted within the grace sends nothing. It goes to the uploading socket (`set_sidebar_documents`, the chat inject), or for a report opened in the viewer to that session's subscribers through `broadcast_to_session`, never through `_push_session_update`. `page.tsx` forwards `sessionId`, `name`, `position` and `eta_ms` into a place kept per chat and shows it in the viewer's header (`previewNotice`) for the chat on screen; `waited_ms` stays on the wire, and the page does not show it. Both preview events are in `crossSessionAllowed`, so the grant or busy of a chat switched away from still clears its entry. A socket that closes clears every place (its grants and busies would go to the dead socket and the notice would stay forever); the `live_replay` after the reconnect brings back the places the server still holds, recorded on both lanes.
- `document_preview_busy` (`{ sessionId, name, reason }`, `reason` `timeout` or `full`): the queue turned the conversion away. Comes before the `sidebar_documents_set` that carries the document in the simpler layout; `page.tsx` shows it as a neutral toast (`docPreviewBusy`, the toast's `notice` variant) in the chat on screen only. A place still held back in its grace when the refusal comes is never sent (`still_waiting`).
- `editor_apply_edit`: sent when the agent calls `replace_editor_selection` or when `replace_editor_text` resolves an exact text match in the current editor document. Payload: `{ sessionId, selectionIndex, newText, start, end }`. The frontend replaces the character range `[start, end]` in the Document Editor with `newText` and removes that selection chip when `selectionIndex >= 0`. For native DOCX sessions, this is applied to the native document model; for legacy editor sessions it is applied to HTML/text content. Both tools publish it on the event port and the web listener sends it with `_push_session_update`. It is masked like every port event: a password typed in the chat that `newText` repeats lands in the editor as `[redacted]`. The tools answer that they SENT the edit, which a web interface with the chat open applies, and, when `newText` holds a credential of the chat, that the editor shows it masked.
- `document_ready`: opens a newly created/generated file in the right panel. Payload: `{ sessionId, filePath, title, openMode }`, `openMode` `editor` or `viewer`. A tool announces it with `vaf.announce_document()` (`vaf/core/agent_events.py`), and VAF's web listener (`_deliver_agent_event` in `vaf/harness/web_interface.py`) sends it: in the server process via WebSocket, from a sub-agent or `vaf workflow` process via HTTP POST `/api/workflow/update`, where `openMode: "viewer"` goes to the Document Viewer (`_open_report_in_viewer`: sidebar and RAG index) and anything else to the session's sockets. The request names no account: the report is read for the account of its chat (the local admin's when the chat records none) and stored there. Without a chat that loads, and still belongs to that account when the preview is made, nothing is sent or stored: a missing chat is not created, and one that cannot be read is left as it is. The CLI lanes install that listener before their first tool (`vaf/cli/web_listener.py`). Routing in the frontend: document extensions (`.md`, `.mdx`, `.html`, `.htm`, `.docx`, `.pptx`, `.txt`, `.rtf`, `.xlsx`, `.xlsm`) open in the Document Editor through `openInEditor` (native DOCX editor path for `.docx`, the grid editor for a workbook); genuine code files open in the CodeViewer. The document-extension check runs BEFORE `isCodeFile()` - Markdown and HTML count as CodeViewer languages, so research/document reports would otherwise land in the code view. The handler reads the active session from `currentSessionIdRef` (not the closure variable, which is stale/null on the first connect).
- **MCP servers:** `mcp_servers` (`servers: Array<{ name, command, transport, url, enabled, permission_level, env, token_set, auth, oauth_client_id, oauth_client_secret_set, accounts_signed_in, sign_in_required, connected, tool_count, error }>`, where `env` carries the variable names with empty values, `token_set` and `oauth_client_secret_set` say whether a secret is stored, `accounts_signed_in` counts the accounts signed in to a server with a sign-in per account and `sign_in_required` says its tools wait for the first one; no stored secret is ever sent; an account that is no administrator gets `name`, `enabled`, `connected`, `tool_count`, `sign_in_required`, `auth` and `permission_level` only, since a command, an address and an error text can hold a token) in response to `get_mcp_servers`; `mcp_server_saved` / `mcp_server_deleted` (`name`) on success (the frontend re-fetches `get_mcp_servers` to refresh status); `mcp_server_error` (`error`) on failure; `mcp_server_test_result` (`connected`, `tool_count`, `tools`, `error`, `sign_in_required` - the server answered and asks every account to sign in; `page.tsx` rebuilds this object field by field and forwards it) in response to `test_mcp_server`.
- **Speech:** `stt_result` (`{ text }`) and `stt_error` (`{ error, code }`: `invalid_command` without audio, `unavailable` when speech-to-text is off, not usable or no provider answered, `failed` when the transcription failed; `code: "busy"` with `reason` and `waited_ms` when the STT queue turned the dictation away, shown by `page.tsx` as a toast instead of an alert) answer `process_audio` (per-connection, exactly once and in order; the page matches each answer to the view the dictation was spoken in and sends a transcript on its own only into that same chat and room, see the web section of [SPEECH_FEATURES.md](SPEECH_FEATURES.md)). While the dictation waits for the recognizer, `stt_wait` (`{ position, eta_ms, waited_ms }`, `eta_ms` null until the queue can estimate, `position: 0` when its turn comes) reports its place; `page.tsx` forwards `position` and `eta_ms` into the mic button's waiting text; `waited_ms` stays on the wire, and the page does not show it. With speaker identification enabled, `stt_result` additionally carries `speaker_label` / `speaker_score` and the `text` is prefixed with the speaker label. `tts_audio` (`{ audio: base64, format: "wav" }`) answers `speak`, always WAV regardless of the configured voice provider. `tts_state` (`{ status: "loading" | "playing" | "stopped", text?, reason? }`) drives the loading/playing indicators; `reason: "busy"` on a stop means the TTS queue turned the read-aloud away (a toast); note that the host-speech playback callbacks currently broadcast `tts_state` to ALL connections (pre-existing; host speech itself is CLI-only since the host-audio gate).
- `workflow_run_state`: `{ workflowId, sessionId, state }` where state is `running`,
  `paused`, `ended` or `unknown`. **`ended` is NEUTRAL**: it means nothing is running any
  more, NOT that the run succeeded or failed. The panel must never turn it into either -
  it does not know the outcome, and the real result is in the chat message. `unknown`
  means the question could not be answered for this connection and nothing is changed.
- `workflow_error`: `{ error, code }`, the server's own answer to `create_workflow`,
  `update_workflow` and `delete_workflow` for a non-admin or a refused or failed write, on the
  asking socket only; `code` is one of the codes in
  [Version, registry and errors](#version-registry-and-errors).
- **Live call (voice agent):** client sends `voice_call_start` / `voice_call_turn` / `voice_call_end` / `voice_call_speak`; server answers `voice_call_reply` / `voice_call_error` / `speaker_enroll_tts`, and sends `voice_call_wait` (`{ resource, position, eta_ms, waited_ms }`) while a turn or its TTS waits in a speech queue; `VoiceCallLayer.tsx` shows `resource`, `position` and `eta_ms`, and `waited_ms` stays on the wire without being shown. `voice_call_error` with `error: "busy"` (plus `resource`, `reason`, `waited_ms`, `text`, `audio`) is the honest busy; `voice_call_reply.delegatedTurnId` is the turn a handed-over task (`delegated`) became, present with it; `voice_call_reply.tts_busy` marks a reply sent without audio (no TTS slot, or no audio within the line's budget). These are read by `VoiceCallLayer.tsx` on its own listener, not through `page.tsx`. Enrollment uses the `speaker_enroll_*` / `speaker_profile_*` family. Payloads, guards and the delegation protocol are documented in [VOICE_AGENT.md](../agents/VOICE_AGENT.md). With `voice_semantic_endpoint_enabled` on, the client additionally streams `voice_call_chunk` (16 kHz mono int16 PCM, base64, ~100 ms frames, ~43 kB/s while actively listening, never while muted) and `voice_call_reset` (mute toggled - drop server stream state); the server may push `voice_turn_end {reason}` proposing the endpoint, which triggers the same stop the browser's silence timer would - the timer always remains the fallback. `voice_call_turn` and `voice_call_reply` carry a `timings` object (per-stage latency in ms: browser `endpoint_wait`/`encode`, server `gate`/`stt`/`speaker`/`policy`/`llm`/`tts`).

- `session_list`: available sessions. The Veyllo App room's row comes first while a device is
  paired: `{ id: "app:veyllo_app", kind: "app_room", title: "Veyllo App", unread, appRoom:
  { devices, connected, canWrite, reason } }` (`session_list_payload`); a chat row has
  `{ id, title, date, messageCount, source, kind: "chat" }`, `source` null for a chat of the web
  interface.
- `session_delete_result`: the answer to `delete_session` / `hide_session`. `{ id, deleted, needsConfirm }`, and after `delete_session` `recoverable_until`: until when the chat can be brought back (ISO 8601, UTC), null when it cannot be, cannot be read or lies in the archive. When the chat is being saved or the deleted chats are in use, `deleted` is false and the answer carries `error` and `code: "busy"`: nothing was changed, also not when a copy was asked for, and the same request can work in a moment. `needsConfirm: true` means the server refused because the chat is not untouched and nobody confirmed - the browser opens the delete dialog and asks again with `confirmed: true`. `deleted: true` means it is gone (a successful archive counts, the file moved) and the browser switches away from it. Both false means nothing was removed. Addressed by `id`, deliberately NOT `sessionId`: the cross-session filter above drops events stamped with a session that is not the open one, and the chat being deleted usually is not.
- `history_update`: session history as `messages` (also sets active session). A connection
  receives the events of one chat at a time, and the frames it sends are handled in the order
  they arrive. `load_session`, `new_session`, `chat` and `regenerate_last_reply` each move it to
  their chat, and every `history_update` it gets is of the chat it receives at that moment. So a
  `chat` sent after a `load_session` moves the connection back to its own chat, whenever the
  load's answer is read. The answers carry no request id. The answer to `new_session` is never
  the frame with `autoLoad: true`, which comes first on every connection: when the newest chat
  cannot be shown, the server opens the next one of the list, and after three of them a new one,
  without an `error`. A load that is refused (`access_denied`, `not_found`, `failed`) moves
  nothing: the connection goes on receiving the chat it had. A stored text with half a surrogate
  pair in it, which no text frame can carry, is sent with escapes (`_frame_text`). Each element
  of `messages` is the declared shape `history_message`: `role`, `content`, `timestamp`,
  `kind` (a proactive bubble's tag), `images` (`[{url, name}]`, the shape `history_image`),
  `turnId`, `toolName`, `toolId` and `toolStatus` (a tool card), `round` and `roundAnswer` (a
  round of a turn stored per round) and `files` (`[{path, name, purpose?, toolId?}]`, the
  shape `history_file`); every key but `role`, `content` and `timestamp` is sent only when it
  applies. `isActive`
  answers "is a turn running or queued in THIS chat", beyond the turns `messages` holds
  already, and is read from the queue
  (`TaskQueue.is_busy_for_session`), never from process-global agent state: only worker 1
  is ever registered on the interface manager and `latest_state.status` is one field for
  the whole process (unwritten on the headless product path), so the former construction
  was wrong under parallel workers. `currentStatus` carries the registered agent's status
  text only when that agent is provably on this session, otherwise the neutral `working`.
  `chatWait` (`{ position, eta_ms, more }` or null) is the place of this chat's first queued turn
  (`TaskQueue.wait_for_session`), so a reload or a chat switch shows it at once; `page.tsx`
  reads the three fields explicitly. The history_update builders from the stored transcript
  share one helper (`_session_activity` in `web_server.py`): `load_session` and the
  connect-time auto-load through `_live_history_update`, the forget repaint directly; the
  regenerate repaint keeps its literal `isActive: true`, and its queued turn reports through
  `chat_wait`.
  The `load_session` and auto-load builds also carry `live` (bool: a running turn of this
  chat is on record and not in `messages`, so the `live_replay` right behind brings its streamed
  text and cards)
  and, while a web turn of the chat is queued or running, its prompt as the LAST message
  (`{role: "user", content, timestamp, turnId, images?}`, the text as typed; the regenerate repaint's
  precedent), because the runner stores the prompt only with the answer. The auto-load build
  adds `autoLoad: true`. The regenerate and forget repaints carry neither: their viewers are
  subscribed. Every question and answer entry stored with its turn id carries `turnId` (round
  entries included), so a client finds the message it sent by its turn while it waits, while it
  runs and once it is stored; and an answer that came with files carries `files`
  (`[{path, name, purpose?, toolId?}]`, see `file_created`). `page.tsx` rebuilds each message
  field by field in ONE helper, `historyMessage` in `web/components/chat/liveView.ts`, which
  forwards `turnId` and turns `files` into the bubble's chips; a running chat's transcript
  (`live: true`) is held and drawn together with its `live_replay` (within 1.5 s at most), so
  the view is never swapped for one without the running reply in between.
  A stored assistant reply and each stored round text are sent as stored (`_stored_reply_text`
  in `web_server.py`), so a reload shows what the live chat showed, brackets included
  (`arr[i]`, a task list's `[x]`, `*[Generation stopped]*`). Three things are done to them,
  all for chats saved before the stored copies were cleaned at write time: a leading
  `[ASYNC_ACK]` or `[SYSTEM_LOG_ONLY]` head is taken off (a copy of the turn's return value
  kept it until `returned_turn_copy` took it off when the reply is stored); VAF's own file link
  shows as its path (`own_links_as_labels`); and in a message dated before 2026-02-01, each
  balanced `[dim]...[/dim]` or `[white dim]...[/]` pair becomes a `<think>` block (the engine
  streamed reasoning that way until 2026-01-29; a later `[dim]` is text the model wrote).
  Nothing else is removed, escaped or converted. Named boundary: the channel dashboards'
  history endpoints (Telegram, WhatsApp, Discord routes in `vaf/api/`) return the stored
  content as stored, so a channel chat saved before the heads were taken off at write time
  still shows its head there; new copies carry none.
- `live_replay`: a chat's recorded live events, sent right after the `history_update` of
  `load_session` and of the connect-time auto-load, exactly once and empty when nothing is on
  record. Payload: `{ sessionId, events: [...] }`, each event as it was sent (`sessionId`
  included). The page hands each one to the same dispatch a live frame takes (`handleFrame`),
  marked `replay: true`, and only for the chat that is open. A replayed frame is quiet: no
  avatar reaction, no `agent-cursor` event, no minimum hold of the tool animation, no
  workspace refetch, no learning walk; a replayed running tool still sets the avatar's tool
  mode, because that tool is running. When the replay carries worker events, the page first
  resets the specialist's window to idle (the server's picture replaces the kept one, which
  would otherwise show every console line twice), and closes it again when the last
  `subagent_update` said idle or error (the window's duplicate filters are reset with it, or
  every console line this page showed once would be refused), keeps a workflow's panel
  closed when the replay holds its `workflow_done`, marks every replayed row as already
  shown (no enter animation) and, when the chat was left at its bottom, follows the bottom
  for 1.5 s while the restored content lays itself out (`bottomPinUntilRef`; a touch ends
  it). A replayed `message_complete` (a turn that ended and is not stored yet) plays no
  sound, reads nothing aloud and fires no reaction. Not in `crossSessionAllowed`: it is
  addressed to the open chat. After a reconnect the page first reads the connection's
  `auth_state` (always its first frame): when its `accountId` differs from the one of this
  page load's first connect, or is missing after one that had it, the page reloads before
  it applies any other frame (`web/lib/socketAccount.ts`): it hides the document at once and
  clears the workflow panel it keeps in `sessionStorage` first, so nothing of one account's
  chats, drafts, viewers or workflow stays on screen or comes back for another; it also
  closes its socket at once, so no timer of the old document (an autosuggest ask carrying the
  typed text, a run-state ask) reaches the new account's connection. A page whose first
  socket closed before its `auth_state` reloads once on the next socket (it has no account
  to compare with), marked in `sessionStorage` so it cannot repeat; when that mark cannot be
  written (storage blocked), the page takes the account without that reload, because a
  reload it cannot mark could repeat forever. With the same account it asks for its own
  chat again; if the server refuses (`error`: the chat was deleted meanwhile), the page takes
  the chat the server auto-loaded and says so above the message box (`chatOpenMoved`). Any other
  refused load ends the placeholder at once and says why there, in the refused chat only: the
  page keeps its open requests in order (`LoadAsks` in `web/components/chat/liveView.ts`), since
  the refusal names no chat.
  A chat turn stored per generation round (its answer's metadata carries `rounds`, see
  `agent_message_update` below) is projected the way it streamed (`_history_projection`):
  one assistant entry per round with text, carrying `round` and `roundAnswer`, each followed
  by the tool entries of the calls that round made; the stored tool-call messages those
  rounds stand in for are not sent, and the round entries' timestamps are the answer's plus
  `round - 1` ms. `page.tsx` forwards `round` and `roundAnswer` field by field; in the cache
  merge of an active chat a round entry matches only a cached bubble of the same round with
  the same text. A message without `rounds` projects as it always did.
  The frontend does not clear document-panel attachment state for that session, so per-session attachment documents persist across repeated switches. Tool messages now include `toolName`, `toolId`, and `toolStatus` (either from `metadata.*` or from top-level keys `name`/`tool_call_id`; status defaults to `"completed"` if content is present). The frontend extracts these fields when parsing server messages to ensure tool cards display correctly after reload.
- `chat_queued`: the answer to `chat`, on the sending connection only. Payload: `{ sessionId,
  turnId, client_id }`: the turn the message became (the `turnId` every frame of that turn
  carries) and the `client_id` the `chat` frame named, `""` when it named none or something
  that is no UUID. Sent before any frame of that turn. A `chat` that becomes no turn gets an
  `error` instead, and `regenerate_last_reply` gets no such answer. The page (`ChatTurns` in
  `components/chat/liveView.ts`) and the attached terminal tell their own messages' turns by it.
- `turn_left_queue`: a turn left the task queue. Payload: `{ sessionId, turnId, dropped }`, to
  the connections showing that chat only (`CHAT_ONLY_EVENTS`), exactly once per chat turn that
  was queued. `dropped: true`: the turn was taken out of the line before it ran, and no other
  frame says so: by a Stop of any client, which takes every waiting turn of the chat, or
  because the app device or the request it came from is gone, which leaves the chat's other
  turns alone. `page.tsx` clears that chat's place (a turn that still waits reports its next
  one) and says for a moment that waiting messages were dropped. The text of a message this tab
  sent goes back into an empty message box, because the server stores a message only with its
  answer; images that went with it do not, and the notice says so as long as it stands, also
  when a message without images is dropped after it. The loader and the stop button go only
  when no turn of the chat is seen running (`agent_message_update`, `tool_update`) and no
  other message of this tab waits. No bubble, no sound, no unread mark. The live call (`VoiceCallLayer.tsx`)
  acts on the turn of the task it handed over (`voice_call_reply.delegatedTurnId`) alone: it
  stops waiting and says that the task was dropped. `dropped: false`: a turn that ran; its
  `message_complete` came first, so nothing changes on screen, and a client that still waits
  for that turn (the end named no turn, or none came) stops waiting. A connection that showed
  another chat hears no drop: when it opens the chat again with nothing running, the page treats
  its message whose turn the `history_update` does not name as dropped (while something of the
  chat still runs, on the next such opening). Only the answer to its own load, which carries
  `live`, settles that: the server handles one connection's frames in order, while a repaint for
  every tab can be older than a message this tab has seen answered. A message refused with an
  `error` is given back the same way, since no turn will end it.
  Named boundary: a running turn that has shown nothing yet is not seen, so a drop that spares
  it takes its stop button until its first frame.
- `chat_wait`: a web chat turn (or a regenerate) waits in the TaskQueue. Payload: `{ sessionId,
  position, more, eta_ms, waited_ms }`; `eta_ms` is null until three turns ran in the last 15
  minutes, `position: 0` when a worker takes it. One chat reports one place (its first queued
  turn). Places are counted up to `PLACES_COUNTED` (20): `more: true` with `position` 21 means
  place 21 or later, at least 20 ahead (the page shows "at least 20 ahead"), without an ETA. Sent with `broadcast_to_session` to that chat's subscribers
  only, never through `_push_session_update` (which reroutes a frame to a room's account during a room turn),
  and only after the turn waited `CHAT_WAIT_GRACE_S` (0.5 s): a turn taken at once sends nothing,
  and position 0 goes out only when a place did; a turn dropped by Stop within the grace sends
  nothing (the sender asks `TaskQueue.has_queued` first). The session id is bound when the turn
  is queued. `page.tsx` forwards `sessionId`, `position`, `more` and `eta_ms` field by field
  and shows the place in the loading bubble's status line (`waited_ms` stays on the wire, and
  the page does not show it); it clears on position 0, `agent_message_update`,
  `message_complete`, `generation_stopped`, a dropped `turn_left_queue` and every `history_update` (which brings `chatWait`).
- `agent_message_update`: streaming assistant text (full content so far). Carries `turnId` (see below). An assistant's `content` carries VAF's own file link (`[link=file:///path]/path[/link]`, which a reply repeats from the coding agent's result) as its path: `WebInterface` passes it through `own_links_as_labels`, which keeps every other character (see "VAF's own file link in a reply" in [WEB_UI.md](WEB_UI.md)). A credential of the chat is shown as `[redacted]` (a value the person typed in a credential phrase, `forget_secrets.hold_typed`) or as its name `[VAF_SECRET_<NAME>]` (a value the agent stored): both are known before the turn's first token, so nothing already shown changes. While a value is being streamed, its start is held back (`forget_secrets.open_tail`, applied by `forget_secrets.settled_length` in the runner's throttled emit, its sub-agent drain and the terminal's stream; a start longer than 256 characters is found by its first 256) until the rest arrives and the whole value is replaced, and a held plain word that ends the text waits for the next character, which shows whether it is that word or the start of a longer one; what an update already showed is never taken back, and a round's close sends everything. `agent_message_append` and `message_complete` hide the same values (one helper, `_chat_text`). The Veyllo App's reply stream (`app_link.bridge`) is a second listener of the same events and sends the account's own devices the same masked text as increments (see [VEYLLO_APP.md](../integrations/VEYLLO_APP.md) for its `done`).
  - **The turn on the event port.** The headless runner does not call this interface for a chat turn's display: it publishes `agent_message_update`, `agent_message_append`, `message_complete`, `stats` and `model_state` as events of the turn's agent (`agent_events.publish`, each with the turn's chat named explicitly; the three machine frames, `stats` at an agent's start and after RELOAD_CONFIG and `model_state`, with neither chat nor account), and the engine publishes `clear_last_assistant`. The web interface's listener (`_deliver_agent_event`) turns each into the frame below with the manager method the runner used to call and the same arguments, so every frame is byte for byte what it was; the `turnId` is the publishing thread's, which is the stamp's. A frame whose text the masking withheld is not sent, except `message_complete`, which always closes the turn (with empty `content`). The runner's sub-agent drain publishes the same way: its summary stream (`agent_message_update` without `round`), its final message and deterministic fallback (`agent_message_update` + `message_complete`) and the notice when the summary failed, each for the chat the summary turn was bound to. The stored copy and the messenger send stay direct calls of the drain, before and after: a listener that raises cannot stop the delivery (`publish` never raises), and a slow one delays it, because listeners run synchronously on the drain's thread (Rule 4.3). While the summary streams, a text that ends in the first characters of a credential of the chat holds them back until the next chunk (`forget_secrets.settled_length`, as the chat lane does); the final message sends everything. The terminal publishes its turn the same way (`_process_agent_message` in `vaf/cli/cmd/run.py`: the prompt interfaces and the terminal app with an agent of its own): `status_update` (`thinking`, then `idle` at the end or on a failure), `agent_message_update` without `round` per streamed chunk (holding back the start of a credential of the chat until the next chunk, `forget_secrets.settled_length`, the rule of the runner's two streams, cut on the reply as streamed, which only grows, and never on the browser's copy, which gets shorter when VAF's own file link closes; the rest is sent once the stream is over, and when `chat_step` raises the held tail is not shown: the turn closes with `idle` and an empty `message_complete` as before) and for a delegation's acknowledgement, `message_complete` and `stats`, each for the turn's chat; the frames are the ones its direct calls sent, except: `stats` now carries the runner's figures (`percent` 0 to 100 instead of a fraction, the percentage in API mode too); the classic lane (`--classic`) publishes `stats` only while its agent serves a chat, which it never opens, so today it sends none, where it sent an unserializable backend to every connection; and a turn without a chat (its session could not be opened) sends its state and its end to nobody, where the direct calls sent them to every connection. An automation's result and a thinking pass's question and reminder are `agent_message_append` events (`kind` `automation`, `thinking`, `nudge`) published after the message was stored, for the chat it was stored in; the automation asks the attached UI which chat the account has open (`agent_events.chat_in_view`, answered by this interface's `_chat_in_view`: among the account's connections whose chat the account owns, by `_session_owner_scope`, the one subscribed last, `connection_subscribed`), else the newest web chat the account owns (`SessionManager.newest_web_chat`, the same owner rule, `is_owned_web_chat`; the thinking lane's fallback reads it too, and the chat a thinking question, its reminder and its re-ask are anchored to is checked against the same rule under the chat's lock before anything is written or published for it). No terminal calls this interface: its turns, like the log lines of the runner and the terminal (`new_log`, below), are events.
  - **With `round`** (the chat lane, every update of a turn): `content` is the full text so far of that generation round alone, never of the turn. The runner (`_ChatTurnStream` in `headless_runner.py`) switches rounds on the agent's `round_start`, which it hears as a listener of the turn's agent, added before `chat_step` and removed in the turn's `finally` (the agent's sink slot stays free); it sends a round's text in full when its first tool starts, ahead of the tool's card, so nobody decides about a tool on half a sentence, and each closed round once more unthrottled when the next one starts, and after the turn every round with text once more with `answer` (bool: the round passed the final-answer path, from `last_turn.rounds`). The browser places the update by its round (`components/chat/turnRounds.ts`, `placeRoundUpdate`): the round's bubble in the current turn (after the last user message, same `turnId`, never a `kind` message) is updated in place even when tool cards stand after it, otherwise a new bubble goes in front of the first bubble of a later round, or at the end. No prefix is cut off. So a re-run's reasoning is a thinking block of its own, and text written before a tool call stays above that call's card.
  - The turn's answer is stored as before (the joined stream, cleaned, byte-identical), and when two or more rounds streamed text or called a tool its metadata gets `rounds` (`TURN_ROUNDS_KEY`): `[{round, text, tool_call_ids, answer}]`, which a reload projects (see `history_update`). A turn that ends at a draft, a delegation (`[ASYNC_ACK]`) or a system-log-only reply shows and stores one message, as before. A stop is shown in the round it hit: that round's bubble gets its own text plus the stop notice, tagged with the round and without a `clear_last_assistant`, so earlier rounds keep their bubbles. The engine ends the turn at its own check (AGENT_LOOP.md, "A turn that is stopped"), so a stop shows one notice: the engine's `[Generation stopped by user]` at the end of the round it cut mid-stream, or `*[Generation stopped]*`, which the runner puts into the round on screen when the stop came between two rounds or at a tool call. Wherever it lands, also before the turn started, the turn is stored per round like any other, the person's message and the notice included, so a reload shows what the live chat showed. A stop that finds the answer finished changes nothing: the whole answer is stored, without a notice.
  - **Without `round`** (the sub-agent drain, the room lane, and the draft and delegation emits): the old rule. The frontend shows a **separate** assistant bubble when the last message is a tool card: only the text after the previous assistant content is shown in the new bubble, so tool use and the follow-up answer appear distinctly.
- `agent_message_append`: a complete, **standalone** assistant message that is always appended as its own new bubble - never streamed or merged in-place. Used for proactive messages (e.g. automation results) where there is no live agent turn to attach to; the streaming `agent_message_update` path would otherwise overwrite the previous reply or drop the text. If it targets the active session the frontend appends it; if it targets another session the frontend shows an unread badge instead; if no session is active yet the frontend adopts and loads the target session. **"Standalone" has to hold in the transcript too, not only on arrival:** the chat groups a turn's assistant messages into one actions timeline (a turn being the span between two USER messages, its last assistant supplying the answer), so a proactive message it cannot recognise lands inside the preceding turn and replaces its answer bubble. `kind` is that recognition mark, which is why every proactive lane passes one and persists it on the stored message - see the **Actions Timeline** and **Wake / system-activity messages** sections of [WEB_UI.md](WEB_UI.md), pinned by `tests/test_proactive_bubbles_stand_alone.py`. An assistant message carries VAF's own file link as its path, as `agent_message_update` does; a wake (`role: "user"`) keeps its text.
- `file_created`: a file the agent (or an upload) produced, shown as a chip inside an assistant bubble. Payload: `sessionId`, `filePath`, `title`, `turnId`, `toolId` (the tool call that produced it, or `null`) and, only when known, `purpose`. One purpose exists, `"check"`: a picture a tool took to check its own work (`render_check`, `sandbox_preview`), which the chat draws inside its step and not as a chip (see Working screenshots in [WEB_UI.md](WEB_UI.md)). A tool announces the file with `vaf.announce_file()` (`vaf/core/agent_events.py`), which sends only a value from `agent_events.FILE_PURPOSES` and drops any other, so an unknown purpose leaves the file an attachment; VAF's web listener turns the event into this frame. The announcement also stores the file on the chat, from the path as written and before the event is masked for its observers: `announce_file` itself in the announcing process, and `/api/workflow/update` for the `file_record` a sub-agent or `vaf workflow` process relays instead of writing its parent's session (`record_created_file`: `runtime_state["created_files"]`, `{path, name, turnId, purpose, toolId, ts}`, deduplicated by path and turn, at most 300, also for a folder that is not a safe project folder), and the runner stores the turn's id on its answer (`metadata["turn_id"]`, `TURN_ID_KEY`), so `history_update` brings every chip back on its answer after a switch or a reload. A subprocess posts the same dict to `/api/workflow/update` for the browsers (recorded nowhere: the record came separately as its `file_record`, which the endpoint writes and sends to no browser), and the `WorkflowUpdate` model keeps undeclared fields (`extra="allow"`). The page copies both fields into the chip in the `file_created` branch (`newChip`) and keeps them in `withChips`; a chip rebuilt from `path` and `name` alone would put every check picture back among the attachments. For a workbook the same branch reloads a viewer showing that path, and a grid editor on that path of the chat is flagged (`externalChange`) when it holds unsaved cells, otherwise loaded again (`loadNonce`, its draft and revision dropped, the note of a save that went to a copy kept): `edit_spreadsheet` announces its save only with `file_created`, never with `document_ready`.
- `maintenance_progress`: machine-level maintenance job progress (the memory re-embed migration today; generic by `kind` for later jobs such as DB backups). Payload: `kind` (str), `active` (bool), `done` (int), `total` (int), `pct` (float), `phase` (str, code-authored), `error` (str). Carries NO `sessionId` on purpose - the job is machine-wide and every connected client shows the banner (model-download precedent). Driven by `vaf/core/maintenance_state.MAINTENANCE` through the polling broadcaster `start_maintenance_broadcast` in `web_interface.py` (the poll interval is the throttle); NOT a `StatePublisher` lane (that publisher is per-session by design) and NOT in `VAF_LIVE_VIEW_TYPES` (banner event, not a live view - same as `model_download_progress`). Late joiners request the current snapshot with `get_maintenance_status` in `socket.onopen`; an inactive frame with an empty `kind` means "no job", not "job finished". Only a running job is replayed (`maintenance_snapshot_frame`): a client connecting after the end gets the "no job" frame, because the snapshot keeps the last job's kind and error, and a reload or reconnect replayed the finished banner (the red "aborted" one for 15 s) long after the job. The end is pushed to the clients that were connected; the result stays readable where the job reports it (Settings, the TUI).
- `maintenance_progress` with `kind = "vllm_engine"`: a switch of the local engine (`local_engine.apply`, [VLLM_ENGINE.md](../llm/VLLM_ENGINE.md)). `phase` is one of `local_engine.PHASES` (the page translates it, `localEngine.phase.*`), `done`/`total` are finished steps of 7 with the vLLM install and 4 without (the last is `first_start`, one start of vLLM with a test completion before the engine changes), and `error` on the closing frame is the failure's code (`local_engine.FAILURE_CODES`); the banner shows its line `localEngine.banner.<code>` under the title and, for an admin, a Details button that opens Settings on AI & Model. No field is added for that: the code is the frame's `error`. The banner shows no "Please do nothing and wait." for this kind: llama.cpp keeps answering until the switch is done.
- `model_download_progress` / `model_download_done` for every download that runs through `model_download_state.downloading` (the automatic GGUF download in `backend.ensure_model_available` and a vLLM model in `vllm_server.ensure_model`): the engine publishes both as events on the port, with neither chat nor account, and the web interface's listener pushes each to every connection as `{"type", ...fields}` (`push_update`), the frame it always was; the closing `model_download_done` carries `models` (the new GGUF list) only for a GGUF; a vLLM model's carries none, and the page then keeps its GGUF list (`Array.isArray(data.models)`).
- `cancel_model_download` (client to server): ends the socket's own download through its event; a download the socket did not start (the automatic one, a vLLM model) is the machine's, so it is ended only for an admin socket (`web_server.cancel_model_download`, `is_admin_identity` of the socket, then `MODEL_DOWNLOAD.request_cancel`); a non-admin's request is ignored.
- **Not a frame: the Whare Wananga active-run indicator.** The Available Tools modal header names the tool currently being trained, and it gets that from `GET /api/whare_wananga/active_runs` on a 2 s poll while that modal is open - deliberately a polled HTTP route, not a live-view frame. `maintenance_progress` above is the existing shape for a machine-wide progress banner and was deliberately NOT followed: this indicator is not machine-wide UI, it lives inside a modal the reader has to open on purpose, so it is invisible almost all of the time, and a new frame type would still cost a late-joiner snapshot request (the `get_maintenance_status` half above) plus the wire-type guards, for a view nobody is usually looking at. Revisit that choice under one condition: if the indicator ever leaves the modal and becomes a global banner, every connected client needs it without having opened anything, which IS the `maintenance_progress` shape, and the poll should become a frame then rather than being widened.
- `learn_state`: batched document learning progress for the learning banner and the per-document learn button. Payload: `docId` (str, the `id` of the `sidebar_documents` entry it was started for, empty when it was started for a file that is not one; two attachments can have the same name, so a client finds the document by this), `docName` (str, the title, without the file extension), `docTag` (str, terminal frames), `batch` (int), `batchesTotal` (int), `phase` (`learning` | `done` | `stopped` | `capped` | `failed`). Emitted session-scoped by the `learn_agent` child through the subprocess bridge; keys are ints and plain strings ONLY and deliberately none of `SubAgentStreamUpdate`'s typed field names (`progress` there is `Optional[int]` - a "3/100" string would be a silently swallowed ValidationError that kills the run's whole bridge stream). Registered in `VAF_LIVE_VIEW_TYPES` (CI-pinned against the frontend switch).
- **`turnId` - which exchange an event belongs to.** A session says WHO is talking, a turn says WHICH exchange, and message identity in this protocol is otherwise purely positional. `agent_message_update`, `agent_message_append`, `message_complete` and `file_created` all carry it; the source is `AgentTask.turn_id`, published by the headless runner through `subagent_ipc.set_current_turn_id()` and read back by the emitters, so any tool that writes a file is addressed without being passed anything. It crosses the fork into the async coder as `VAF_TURN_ID`, and the upload lane passes it explicitly because an attached image is announced *before* its turn begins. The frontend stores it on the assistant bubble and holds a chip in a waiting room until the bubble with that id exists. **Without it the browser had to bind a file to "the newest assistant message that exists right now"** - which, for the whole duration of a tool call, is the PREVIOUS turn's answer. `null` for events that belong to no turn (proactive messages, automations); such a chip falls back to the newest answer. **`toolId` is the same idea one level finer: WHICH STEP of the turn.** The agent loop declares the tool-call id around each call (`Agent._execute_tool_and_spawns` enters `subagent_ipc.tool_call_context(tc.get('id'))`; an empty or missing id declares no step), `announce_file` reads it back with `get_current_tool_call_id()`, and the async coder inherits it as `VAF_TOOL_CALL_ID`, so a coder child's check pictures name the `coding_agent` step that started it. It is the id `tool_update` carries, so the browser matches it against the tool cards of the turn.
- `message_complete`: the turn is over. Payload: `content` (the final answer, empty for a system-log-only reply, VAF's own file link shown as its path as in `agent_message_update`) and `turnId`. Published by the runner on the event port at every turn end (above). For the OPEN chat the frontend settles the loader and stop button, plays the completion sound and, when enabled, starts Auto-TTS (it sends `speak` itself when Auto-read and TTS are both on, the reply is not a replay and nothing is playing or loading); for any other chat it only records the per-session state and marks that chat unread in the sidebar (the pulsing red dot). Delivery is the terminal-event rule above: session subscribers plus the owner's other connections, so a chat that finishes while the user is elsewhere is what raises the dot - the sound stays with the open chat.
  - **The frame handler reads live state.** `handleFrame` in `page.tsx` is built once per connect, inside the socket effect, so every React state it names is frozen at the render that opened the socket: `ws` is `null` there and `config` is `{}` on the first connect. It therefore reads state through refs (`configRef`, `currentSessionIdRef`, `subAgentStateRef`, `playingMessageIdRef`, `loadingMessageIdRef`, ...), sends through `wsSocketRef` (set before `onopen`) and calls `sendMessage` through `sendLatest` (`useLatestCallback`: one function that always runs the newest `sendMessage`). `tests/test_ws_frame_handler_live_state.py` refuses a bare state read or a `ws.send` inside the handler.
- `session_unread`: marks a session as having a new unread agent message (e.g. an automation result delivered to a session that is not currently open). Published as a chat event on the port and sent by the web listener to every connection of the account that owns the stored chat (`_session_owner_scope`), whatever chat each shows; the event's own account is not asked, because a publisher may leave it empty. When the owner cannot be proven (the chat is gone or its file cannot be read) nobody gets it. The frontend shows an unread badge on that session in the sidebar when it is not the active one.
- `clear_last_assistant`: request to remove the last assistant message (used before empty-response retries only, so only the retry response is shown; no other guard retracts a reply: the model-health re-run and result grounding keep it and append below it). The engine publishes it as an event (`CoreAgent._clear_last_assistant_ui`, never in a context that declares a thinking run or an automation (`_emit_to_web_ui()`), and never from an agent that is itself a background run, a thinking or automation agent or one marked `_background_run` (`agent_events.runs_in_background`)), and the web listener sends no frame for one stamped `background` or one whose `round` the masking withheld: shown text is kept rather than erased by a guess. With `round` (the retraction in `chat_step` sends the newest round's number) only that round's bubble of the current turn is removed, and nothing when it has none (`removeRoundBubble`): an earlier round's bubble is text the user already read. Without `round` (a stop outside the chat lane's stream) the rule below applies. **Guard:** the frontend only removes the message if its timestamp is from the current turn (≥ the user's last send time). This prevents repeated retries from eating completed assistant messages from earlier turns.
  `regenerate_last_reply` does NOT use this event, and cannot: that guard refuses any bubble older than the user's last send, which is every regenerate target. Regenerate repaints through `context_checkpoint` plus a fresh `history_update` instead. The same pair follows a save that replaced a credential the agent stored from the chat (`_refresh_after_forget` in `web_server.py`, listening to `vaf/core/forget_secrets.py`): the browser drops its cached copy of the chat, and every view of it shows the stored transcript with the value replaced. Both go with `broadcast_to_session` to the chat's subscribers only, never through `_push_session_update`, whose room reroute for a direct call follows the room turn of the agent the server registered (worker 1) and would hand the transcript to that room's account.
- **The room lane follows the event's stamp.** `_push_session_update` sends a frame per USER with `roomId` while a room turn runs, so the person watching the room sees it. For every frame the web listener makes from an agent event, that room turn is the event's own (`AgentEvent.room_id` and `user_scope_id`, held in `_LISTENER_ROUTE` for the delivery and reset after it): with `parallel_main_workers` above 1, worker 1 may run one account's room turn while worker 2 answers another account, and worker 2's turn text, tool cards, live views and files stay in its own chat. `room_audience` reads the same stamp. A listener frame without a chat whose room has no provable tenant (`room_audience` answers None: a deleted or unreadable room) reaches nobody instead of every connection, and a chat's text (`agent_message_update`, `agent_message_append`, `clear_last_assistant`, `message_complete`) with neither chat nor room is not sent at all, nor is a `status_update` without a chat. The same holds for a `tool_update` and a `context_checkpoint` with neither, also when the event names an account: the page takes a frame without `sessionId` for the chat on screen. An `outbound_held` with neither goes to the connections of the account it names, else nowhere. `WebInterfaceManager.broadcast`, where every global lane ends, sends only what describes the machine all accounts share (`_EVERY_CONNECTION` in `web_interface.py`: `model_state`, `stats`, `model_download_progress`, `model_download_done`, `maintenance_progress`, `tts_state`). It drops every other type, one nobody listed there included, also from a direct call and from a post without an address to `/api/subagent/stream` or `/api/workflow/update`, and writes one `[DROP]` line with the type to the `webui` log. Named boundary: a direct call, which carries no stamp (the terminal's session list), still follows the agent the server registered. The narration lines (`new_log`) are events now and follow their own stamp.
- `new_log`: system/status timeline entries (`entry`: `timestamp`, `message`, `level`, `source`). VAF's narration (`vaf/core/narration.py`: the router, the context, the runner's steps, a tool's progress) is published on the event port as a `new_log` event, stamped with the producing tool call's agent or with what the publishing thread declared for its turn, and masked like every event; the web listener turns it into this frame. It goes to the event's chat (`_push_session_update`, with its room lanes), else to the browsers of its room's proven tenant, else to every connection of its account, else nowhere: a line names search queries, file names and tool output, so a line that belongs to no person is never broadcast. At most one line per `LOG_PUSH_THROTTLE_SEC` (0.35 s) is sent per audience (`_admit_step_line` in `web_interface.py`, a monotonic clock read when the line is admitted): the room's view of the account a line is sent to (a room turn's line with a chat counts there too, as `_push_session_update` sends it to that view), else the chat, else the account. So one busy chat does not silence another chat's, room's or account's step line, and two accounts in one room have a window each. A line inside its audience's window is dropped and never replayed; a line that reaches nobody, or cannot leave its process (no server loop, and for a chat line the post to the server paused after a failed connect), takes no window. Named boundary: the window is per process. A line another process posts to `/api/subagent/stream` (a sub-agent child, `vaf run`) was admitted there and is not admitted again by the server, because admitting twice drops lines that passed the first time (the server's own post while its loop is gone, a child's lines that arrive a few milliseconds closer than they were admitted); so a chat fed by the server and by a child can get one line per window from each. A posted line with no address is dropped at the endpoint, never sent to every connection. The page shows a line in the chat's live step line when its `source` contains one of the registered step-list words (`STEP_LIST_SOURCE_WORDS` in `vaf/harness/ws_protocol.py`: `Agent`, `Info`, `Router`, `Step`, `System`, `Whare Wananga`), labelled with that speaker (`stepLineParts` in `web/lib/stepLine.ts`: the head before the first `:` or `|` when it has a speaker's shape, letters, digits, spaces, `/` and `-` starting with a letter, at most 14 characters, else `System` with the whole line); every other speaker (the CLI commands' `Error`, `Warning` and `Success`, `Debug`, `Context` and the like) is terminal narration the step list leaves out. The step line shows only while the chat's turn runs; a line that arrives after the turn is kept as a hidden row and never shown. No line is kept on the server: `state_full`, the first frame of a new connection, carries no log lines (it once carried the last 1000 lines of every account). The two command replies of `web_server.py` (a handoff decision) are `new_log` frames sent on the requesting socket only. When the agent gives up after API empty-response delayed retries, it sends the final message only via `new_log` (return value `[SYSTEM_LOG_ONLY]...`); the headless runner does **not** send `agent_message_update` for that response, so the UI shows a system timeline entry only. The stored chat keeps the notice as the turn's answer, without its head and marked as a failed turn (`returned_turn_copy`), so a reload shows it as a message and no model reads it back.
- `tool_update` (`{ subType, toolId, name, data, turnId, timestamp, aborted? }`, `subType` one of `start`, `end`, `error`): tool start/end/error. The engine publishes it as an agent event (`vaf/core/agent_events.py`) and the web interface's listener `_deliver_agent_event` (registered at import of `web_interface.py` through `vaf.add_event_listener`) turns it into this frame with `emit_tool_update`, the same arguments the engine passed when it called the manager itself; `context_status`, `context_checkpoint`, `real_context_payload` and `cross_chat_hints` arrive the same way, and every frame is byte for byte what it was. On `start`, `data` is the call arguments as a JSON string (`json.dumps(arguments)`), with every credential masked as `[redacted]` - the arguments a tool declares in `secret_args` and any key named like one, and in the calls a `multi_tool_use.parallel` wraps those of each wrapped tool (`arg_preview.mask_secret_args`), because the browser caches these arguments and the tool card renders it as the **input** line; on `end`/`error`, `data` is the result. `ToolMessage.extractMainInput` shows the first human-readable string value (a curated key such as `query`/`content`/`text`, then any string field); when the arguments carry no string value - structured tools such as `update_working_memory`, whose args are arrays/numbers/booleans (`tasks`, `mark_task_done`, `mark_all_done`) - it falls back to a compact `key: value` summary (arrays as `[N items]`, long strings truncated) so the input line is never blank. An `end` whose call was stopped or ran out of time carries `aborted: "stopped" | "timeout"`: the call was abandoned, not finished, so the bubble shows **Outcome unknown** (`main.toolOutcomeUnknown`) instead of a check, and a reloaded chat projects such a message as `toolStatus: "unknown"`. **Note:** Tool events are NOT gated by `_emit_to_web_ui()`; they go out for every agent except a scheduled automation's. The one deliberate suppression is per agent: an automation run's agent carries `_background_run = True` (set in `run_task`, `vaf/core/automation.py`), and both tool-card publish sites in `agent.py` skip it (a listener still hears its `tool_start`/`tool_end`, stamped `background=True`), because it has no web session of its own and the session fallback would paint its tool bubbles into whichever user's chat is active (see USER_ISOLATION.md, Background-run live-emit isolation). An automation's tool cards missing from a chat are that rule, not a delivery failure. `_emit_to_web_ui()` reads the call's own context and is `False` in a thinking run too, whose tool cards belong in its own chat, so tool events stay ungated. Tool events use `broadcast_to_session(session_id)` for safe, session-scoped delivery.
- `stats`: token/usage metrics (used/total, percent 0 to 100; can include input/output from API). Filtered by session when `sessionId` is set. Published by the runner and the terminal on the event port (one builder, `agent_events.context_stats`); the runner's copies at an agent's start and after RELOAD_CONFIG name no chat and reach every connection, and the terminal sends none without a chat. Figures of an event that names an account but neither chat nor room go to that account's connections. After RELOAD_CONFIG `used` is 0, because the agent still holds the chat it answered last. A new connection is sent the last figures that belong to no chat, no room and no account. **For an interface of your own:** a frame without `sessionId` and `roomId` whose `used` is 0 tells the size of the window (`total`) and `api` alone; keep the figures of the open chat and set them against the new `total`, as VAF's page does (`gaugeAfterStats` in `web/lib/contextGauge.ts`), or the gauge falls to 0 until the chat's next turn. The estimate that answers `load_session` names its chat, so 0 there is an empty chat.
- `status_update`: `status` (`thinking` or `idle`) of the chat of `sessionId`, and `latest_state["status"]` on the server, which a `history_update` of the registered agent's chat carries as `currentStatus`. Published by the terminal on the event port (above); the listener sends none without a chat. No component reads the frame itself.
- `context_status`: detailed context stats (tokens, max_tokens, percent, system/history/tools breakdown, compaction progress), and what the agent noted about the chat: `intent_goal` (a line, cut at 200 characters, empty without one), `files_touched` and `errors` (counts). A server older than these three leaves them out. Published by the agent as an event; the web listener sends it only to connections subscribed to that session, so the context bar stays correct per tab, and drops one without a session.
- `subagent_update`: sub-agent window payload: `agentName`, `status`, `presence`, `provider`, `model`, `steps` and `taskId` (when the line belongs to a task) for a window's status line, `file` and `code` for the coding agent's live editor (below). One step per task: `steps: [{id, title, description, status: "pending"|"running"|"completed"|"failed"|"timeout", actions}]`; `failed` is a sub-agent process that exited with an error, `timeout` a task the person stopped, and `actions` is always empty. Besides the sub-agents' own live view (below), the runner's drain publishes the window of each chat with a running sub-agent on the port: per finished result its status line (Completed, Stopped/Cancelled, Failed, Timed out), stamped with the account of the chat it loaded, and once a second the running tasks with their heartbeat age, then "Completed" for 15 s, then "Idle", stamped with no account (outside a turn the agent's account is the last turn's). The same window's lines also come from VAF's spawn in the parent of a piped child (running, completed, an exit with an error), from the research agent's progress and from `vaf subagent run` (its completion and its error), each published on the port; in a sub-agent child the web listener relays them like every live view.
- `subagent_output`: final sub-agent output block (`taskId`, `agentType`, `status`, `output`, the helper's answer in its version for a person (`person_text`), cut at 8000 characters; a credential of the chat that the cut would split is cut off whole, so no first part of it shows). Published by the runner's drain on the port when it delivers a result, for the chat the result's record names; the web listener sends it to that chat with `_push_session_update` (the `memory_learning` branch), never without a chat and never when the masking withheld its `output`. Like every port event it is masked: a password typed in the chat that the sub-agent repeats shows as `[redacted]`. It is not a live view: a block is appended, never merged, and no sub-agent child publishes one.
- `subagent_output_stream`: live stdout/stderr lines from headless sub-agents (`taskId` and `agentType` only when known, `line`). Published on the port by VAF's spawn in the parent, from its stream thread, which runs in a copy of the spawning context so the lines of a room turn without a chat keep the producer's room; the web listener sends them to the chat with `_push_session_update`, or without a chat to the room's proven tenant, else to nobody.
- `workflow_start` (`{ workflowId, name, steps }`), `workflow_update` (`{ stepId, status,
  progress }`), `workflow_output_stream` (`{ workflowId, line }`), `workflow_done`
  (`{ workflowId, success, error }`) and `workflow_created` (`{ workflow_id }`): the Workflow
  Runtime panel of the chat (a run opens it, each step and output line updates it, the end
  closes it; a saved workflow is announced). Port events, with the fields of the table in
  [EMBEDDING.md](../EMBEDDING.md); how they travel is the bullet "The session view commands
  travel in order" below.
- `cursor_animation` (`{ phase, total? }`): the reading cursor of the document panel while
  `learn_attached_knowledge` learns the chat's attachments; a port event like the ones above.
- **The session view commands travel in order.** The Workflow Runtime panel's frames (`workflow_start`, `workflow_update`, `workflow_output_stream`, `workflow_done`, and after a saved workflow `workflow_created` and `workflows_list`), the document panel's (`sidebar_documents_set`, `editor_apply_edit`, `cursor_animation`) and `subagent_output_stream` are published on the event port by `execute_workflow`, `create_agent_workflow`, `vaf workflow run`, the document tools and the spawn, and the web listener sends each with `_push_session_update`. A process without the server loop (a sub-agent child, `vaf workflow`, the terminal) reaches the server through that method's synchronous fallback, a POST to `/api/subagent/stream` paused while the local API is down; never through the relay, whose two workers can swap two posts and a workflow's end would then arrive before its last line. For a chat whose running task was ordered by a room, the in-server send goes to the chat's owner with the room stamped on; the fallback posts the frame without that stamp, so the endpoint resolves the same task route (`room_route_for_session`) and reaches the same account, and never the room's audience, which can be another account. Masked like every port event, in the process that publishes it: a child holds none of the values typed in the chat (`vaf.core.forget_secrets`, named boundaries). One whose shown field was withheld is not sent.
- **Mirrored output is rate-capped at the emit site** (`vaf/core/web_ticker.py`). Every lane
  that mirrors a stream into the browser - the in-chat workflow executor, the workflow
  builder, the separate workflow terminal and the piped sub-agent drain - feeds the ONE
  shared ticker: ANSI stripped, repeats dropped, at most 15 lines per 0.25 s, a per-run
  ceiling, and suppressed volume surfaced as `[... N lines skipped]` rather than hidden.
  This is not cosmetic. Rich draws its Live panels by redrawing them 15 times a second, and
  an unfiltered mirror turns that into one WebSocket frame, one React render and one HTTP
  POST per redraw. It has caused two incidents: 2026-07-16 the tray browser froze, and
  2026-07-20 the in-chat lane pushed 48,359 frames in 181 s and the socket died mid-run,
  after which every event that would have closed the Workflow Runtime panel was broadcast to
  zero subscribers. The mirrors used in-process also report `isatty()` as false, so Rich
  never starts the animation in the first place; the separate-terminal lane keeps the real
  stream's value, because that window exists to be watched.
  An in-process mirror replaces the stream of the whole server process but shows only its own
  run's lines: the run is a context variable that `bounded_run` hands to the threads of a step,
  so what another chat prints meanwhile goes to the log and to no panel but its own, and is no
  sign of life for the run's silence watchdog. Overlapping runs may end in any order.
- **SubAgent window vs. running workflow:** while a workflow is running, the SubAgent window
  never opens - the Workflow Runtime panel's terminal is the single display for embedded
  sub-agent steps. The stream/output handlers route their lines into the workflow terminal
  (`isWorkflowRunningRef`), `openSubAgentWindow(false)` is a no-op, and the `subagent_update`
  heartbeat handler's direct `isOpen` set carries the same guard (it used to bypass it, so the
  coder heartbeat opened a duplicate window next to the runtime panel - live incident). A
  MANUAL open by the user still works.
- `subagent_update.status` may include heartbeat age (`Running sub-agent tasks... (heartbeat Ns ago)`) even when no new stdout line is emitted.
- `coder_state`: live project state from the coding agent, enables the VS-Code view in the SubAgent window. Payload: `{ fileTree: [{name, size, status: "W"|"A"|"M"|""}], git: {branch, dirty, commits: [{sha, when, msg}]}, tasks: [{title, status: "pending"|"running"|"completed"|"failed"|"skipped"}], loop, taskProgress, linterOk, projectName, projectPath, diffs: { "<path>": "<unified git diff vs the run-start snapshot>" }, activity: "<current action, e.g. 'Loop 26'>", guards: [{kind: "gate"|"loop"|"note", label, detail, loop}], phases: [{name: "plan"|"build"|"audit"|"document"|"commit", status: "pending"|"running"|"done"|"skipped"}] }`. `phases` is the run lifecycle for the stepper above the Tasks section - the Tasks list shows WHAT is being built, the stepper shows WHERE the run is (the documentation pass and the final commit used to be invisible as steps). `audit` is present while the coder's code audit rounds may run ([CODE_AUDIT.md](../agents/CODE_AUDIT.md)); build and audit alternate while findings are fixed, and an audit that never ran (the run ended with open tasks) is `skipped`, which the window draws like `pending`. The window renders any phase name it is sent, so the frontend needed no change for it. `guards` is the deterministic-intervention feed (newest last, capped at 30): every time a gate blocks an action (verify-before-done, read-before-edit, linter, plan-first, meta-file), the loop machinery fires (stuck detection, context reset, inactivity auto-complete) or a non-blocking hint lands (sibling-file note), one row is appended and a fresh frame is emitted immediately; the SubAgent window renders it in the bottom panel's Guards tab with a count badge. Published as an event on the agent event port (`StatePublisher` in `vaf/core/progress.py`, then `agent_events.publish`) from the coder loop (run start, every loop iteration, after each `write_file`, after the final commit); duplicate-throttled by `StatePublisher` with no time floor, so unchanged states are not resent and the terminal frame after the final commit can never be swallowed by a window. `diffs` carries the per-file unified diff (vs the run-start snapshot, so a previous run's changes are not shown) that the editor renders red/green for the file currently being edited, taking priority over the streamed/read buffer; `activity` is the agent's current action, surfaced as a live phase signal (Planning / Building / Finalizing) so file-less phases (docs, verify) do not look stuck. The editor is multi-tab: a persistent Live tab always follows the agent, and files opened from the Explorer each get their own closable read-only tab. `tasks` is the coder's REAL plan from its TaskManager with live per-task status - the Tasks section renders it directly; the generic heartbeat steps are only the fallback. The window renders: left column with file tabs, live code editor (line numbers, lightweight syntax highlighting, blinking cursor while presence is online, dark-theme toggle) and console; right sidebar with Explorer (file status badges: W=writing, A=added, M=modified), Tasks and Source Control (branch, dirty count, recent commits, rollback hint); bottom status bar (branch, head commit, linter, task progress, loop). Without `coder_state` data the window keeps the classic layout - browser/research/document agents are unaffected.
- `research_state`: live state from the research agent, enables the paper-style research view in the SubAgent window. Payload: `{ topic, stage, sections: [{title, status: "planned"|"searching"|"writing"|"done"|"error", words, targetWords}], sectionsHtml: [..], sources: [{url, title, domain}], wordsTarget, loop }`. Published on the agent event port (`StatePublisher`) from the research loop (plan ready, per-section transitions, the word count of the section being written, retries, finalize, and a final `Stopped` stage for a run that ended early); throttled by `StatePublisher` to one post per 0.4s plus a duplicate check, with `force` (every stage and section-status change) bypassing the clock only. The window renders: a paper-like document viewer where the report grows section by section (the newest section types out client-side, then swaps to the rendered HTML), a sidebar with outline progress (per-section word bars), clickable source citations and the activity feed, plus a status bar (stage, sections done/total, words, sources, loop). Coder, browser and research agents use the wide dock window (max 1400px), derived from the presence of custom data (coder/research state or a browser frame) so the width never flips mid-run; other sub-agents keep the classic width. For these custom-view agents the window stays CLOSED until their first custom data arrives - the generic window never flashes first; agents without a custom view open the classic narrow window immediately at task start.
- `document_state`: live state from the document agent, enables the paper-style document view in the SubAgent window. Payload: `{ title, format: "docx"|"pdf"|"md"|"txt", docType, stage: "Planning"|"Writing"|"Writing <i>/<n>"|"Done", sections: [{title, status: "planned"|"writing"|"done", words, targetWords}], sectionsHtml: [..], placeholders: [{name, value, source: "chat"|"memory"|"open"}], wordsTarget, savePath, loop }`. Every `title` and `docType` is text, whatever the model's plan wrote. `savePath` is set when the document is saved; `loop` is always 0 today. Published on the agent event port (`StatePublisher("document_state")` in `vaf/tools/document_agent.py`, the whole `_doc_state` dict) at the plan, per section and at the end; throttled to one post per 0.4s plus a duplicate check, `force` bypassing the clock only.
- `librarian_state`: read-only state from the librarian, enables the explorer view in the SubAgent window. Payload: `{ root: "~", stage: "scanning"|"done", readOnly: true, totalSize, totalFiles, totalFolders, entries: [{name, type, sizeBytes, items}], topFolders: [{name, sizeBytes}], drives: [{name, kind: "disk"|"home"|"cloud", usedBytes, totalBytes, connected}], search: {query, hits} | null, activity: [{cls, text}], currentFolder: {path, name, fileCount, folderCount, totalSize, types: [{type, count}], entries: [{name, type, isDir, sizeBytes, modified, match}]} | null }`. `connected` is there only on the cloud drive; a folder's entries carry no item count (the window's own idle workspace listing does). Built by `_build_librarian_state` in `vaf/tools/librarian.py`, which adds `stage` in `_emit_librarian_state`; sent at the start of a task (`scanning`) and at its end (`done`), with no throttle.
- `browser_frame_update`: the browser agent's screenshot, about every 1.5 seconds. Payload: `{ frame, url, timestamp }`: `frame` is a JPEG as base64, `url` the page's address, `timestamp` an ISO time the page does not read. Published by the screenshot loop in `vaf/tools/browser_agent.py`; a frame without its `frame` is not sent.
- `browser_step_update`: one log line of the browser agent's step for the Sub-Agent console. Payload: `{ line }`, the text of a log record of the run. Published by the same screenshot loop, which drains the run's step log; a frame without its `line` is not sent.
- `browser_state`: the browser agent's dock state, beside the screenshot (`browser_frame_update`). Payload: `{ task, url, status: "running", step, maxSteps, vision: "aus"|"auto"|"aktiv", actions: [{verb: "nav"|"click"|"type"|"read"|"scroll", text, status: "active"|"done"}], history: [<visited URLs, at most 20>] }`. Built by `_build_browser_state` in `vaf/tools/browser_agent.py` from the browser-use history (the last 30 steps) and published with every screenshot of the run.
- **The live views are events on the port.** `coder_state`, `subagent_update`, `research_state`, `document_state`, `librarian_state`, `learn_state`, `browser_state`, `browser_frame_update`, `browser_step_update` and `browser_interactive_state` (`progress.VAF_LIVE_VIEW_TYPES`) are published with `agent_events.publish` (by `StatePublisher`, the browser agent's screenshot loop and the interactive browser), so every listener hears them. VAF's web listener (`_deliver_live_view` in `vaf/harness/web_interface.py`) sends `{type, ...state}` to the chat with `_push_session_update`, byte for byte as the views always went. In a sub-agent child it relays the same payload, stamped with `sessionId` and with the child's `VAF_ROOM_ID` (or, inside the server under a workflow step's child flag, the event's own room) as `roomId` when the state carries none, to `/api/subagent/stream` (`vaf.core.parent_relay.relay`, off-thread, timeout 1.5 s, never through an environment proxy). A view with neither a chat nor a room goes nowhere: locally it reaches a room only when the event's room proves a tenant (`room_audience`), and never every connection; from a child it is not posted at all. The endpoint routes a room-stamped post to the room's proven tenant; a room it cannot prove (deleted, unreadable) loses its stamp, and a post that has no `sessionId` either is dropped, for every type, never broadcast. Both ends read the address the same way (`parent_relay.address`): a `sessionId` or `roomId` of spaces is no address, a post that came with such a stamp and nothing usable is dropped, and only a post that names neither keeps the global lane. Like every port event, a live view is masked for its observers: a password typed in the chat that the coder writes into a file shows as `[redacted]` in the live editor, while the file on disk keeps the real value. A `browser_frame_update` without its `frame` or a `browser_step_update` without its `line` is not sent.
- **Coder live code feed:** while the model streams a `write_file` call, the coder publishes the partial file content as a minimal `subagent_update` carrying only `file` + `code` (all other window state keeps its previous values). Time-throttled by `StatePublisher("subagent_update", min_interval=0.35)`, content tail-capped at 6 KB at the call site; a **forced** post with the full content fires when `write_file` dispatches, bypassing the clock. This is what makes the editor pane type live instead of showing "Waiting for code". The same feed also mirrors a file the agent *reads* (so reads are visible in the editor during orientation/verify) and is cleared after an `edit_file` so the editor falls through to that file's `diffs`. Telemetry: `live_code_emitted` events in `logs/debug/coding_agent/<run>/events.jsonl`.
- **Console fragment merging:** Rich-TUI redraws of streaming text arrive as progressively longer versions of the same line. `appendSubAgentLine` (`web/app/page.tsx`) replaces the previous console line in place when the new content extends it (prefix match, min. 4 chars), instead of stacking fragments. The console also stays pinned to the bottom during the typewriter animation (per-tick scroll unless the user scrolled up).
- `model_state`: status of the local model (`loaded`, `persistent`, `provider`). Published by the runner on the event port after it loaded the local model for a turn; the web listener sends it to every connection.
- `config_saved`: confirmation that the settings were saved, or `status: "error"` with an `error` text when the save was refused (a `config` that is not a JSON object, nests too deep or holds text UTF-8 cannot encode, a credential the key ring refused, or a `config.json` that cannot be read or written now); on a provider change the response includes `requires_refresh: true`, after which the Web UI shows the "Changing model" overlay and reloads after 5 seconds (see [MODEL_AND_PROVIDER_SWITCHING.md](../llm/MODEL_AND_PROVIDER_SWITCHING.md)).
- **Automations:** `automations_list` - response to `get_automations`. Payload: `{ automations: [] }`. Each item has `id`, `name`, `description`, `prompt`, `frequency`, `time`, `weekday?`, `day?`, `enabled`, `foreign_record` (true: the task is off because its file names another account; `vaf automation enable <id>` makes it the owner's), `next_run`, `last_run`, `schedule` (the rule as a person reads it, `daily at 07:15` or `on message containing 'deploy' in room ...`) and `trigger?`. One projection serves the list and the create/update replies.
- **Thinking workspace handoffs:** `thinking_workspace_handoffs_list` - response to `get_thinking_workspace_handoffs`. Payload: `{ handoffs: [] }` (pending items for current user). `thinking_workspace_handoff_result` - response to approve/reject actions. Payload: `{ ok, action: "approve" | "reject", task_id?, handoff_id?, automation_action_result?, error? }`. For approve, `automation_action_result` contains the optional bridge result (`{ ok, operation, task_id?, error? }`) when the handoff requested an automation create/update action.
- **Automation planner responses:** `automation_notes_list` (`notes: []`), `automation_todos_list` (`todos: []`); `create_automation_note_result` (`ok`, `note?`, `client_id`), `create_automation_todo_result` (`ok`, `todo?`, `client_id`), `update_automation_todo_result` (`ok`, `todo?`), `delete_automation_note_result` (`ok`, `id?`), `delete_automation_todo_result` (`ok`, `id?`). A refusal carries `error` and `code`: `busy` when another process holds the store, `not_found` for an entry that is gone, `old_copy_left` when changing or deleting an entry would be undone by an old copy that cannot be removed, `failed` when the stored file cannot be read or written (also on the two lists, whose empty list then means nothing). `client_id` is the UUID the create frame named, `""` when it named none or something else: with it a page knows which of its entries an answer is for, also when it comes late. The page keeps the list it shows then and says the refusal (`web/lib/plannerAnswer.ts`). The frontend updates lists optimistically using returned `note`/`todo`/`id` when present.
- **Notifications:** `notification` - live push of a single notification (thinking run, automation result, workspace handoff decision, or channel reply). Payload: `{ notification: { id, kind, title, status, timestamp, summary?, sessionId?, channel?, task_name?, run_id?, action?, task_id?, handoff_id?, automation_action_result? } }`. For workspace handoff notifications, `action` is typically `approve`/`reject`, and `automation_action_result` may include `{ ok, operation, task_id?, error? }` when approval triggered automation create/update. Published as an account event on the port (`agent_events.announce_to_account`) and sent by the web listener to that account's connections only. `notifications_list` - response to `get_notifications`. Payload: `{ notifications: [] }`. Items are scoped to the user; the Notifications popup loads via `GET /api/notifications` or `get_notifications` and appends on `notification`.
- `contact_reply_pending`: nothing in VAF sends it (`vaf/core/contact_reply_pending.store_pending` has no caller; messenger replies are sent directly, see [FRONT_OFFICE.md](../agents/FRONT_OFFICE.md)), so it is not registered, and the web interface no longer handles it.
- `contact_reply_result`: response to `contact_reply_decision`. Payload: `{ ok, decision?, replyId, error?, code? }`, `code` beside every `error`. The web interface does not handle it; the branch stays on the wire until a protocol version removes it.
- `speaker_confirm_pending`: a voice segment scored "unsure" and the owner should confirm (web fallback lane; the primary lane is the main messenger). Payload: `{ confirmId, question, audioPath, score }` - no `sessionId`, so it passes the session filter globally. Published as an account event on the port and sent per user by the web listener via `push_update_to_user` (never broadcast). The UI shows an audio player + yes/no buttons + an optional name field and replies with `speaker_confirm_reply`.
- `speaker_confirm_result`: response to `speaker_confirm_reply`. Payload: `{ ok, outcome ("self"|"other"|"named"|"expired"), ack, confirmId, error? }`. Removes the card.

- **Models:** `models_list` (`{ models }`) answers `get_models` with the selectable `.gguf`
  file names in the installation's `models/` folder; `model_preview` (`{ repo_id,
  card_content?, gguf_files, error? }`, each file `{ filename, size_bytes }`) answers
  `get_model_preview` from Hugging Face; `api_models_list` (`{ provider, models }`) answers
  `get_api_models`, empty when no key is stored or the listing failed (logged, not sent).
  All three go to the asking socket; the page fills the Settings model pickers and the
  download preview.
- `config_update` (`{ config }`): answers `get_config` on the asking socket with the
  account's own view (`Config.config_for_user`; a non-admin sees only its own connections).
  The page replaces its settings state.
- `tools_list` (`{ tools, error? }`, each `{ name, description, category, account_opt_in,
  is_custom?, can_manage?, shared_with?, created_by?, updated_at?, learned_state?,
  requires_config?, configured? }`): the account's own list, without the custom tools shared
  with others and without what `account_allows_tool` refuses. Sent on connect and in answer to
  `get_tools`, to the asking socket; after a custom tool or MCP server change and when the
  server's agent becomes ready, to every connection its own (`_broadcast_tools_update`). A
  connection opened before the agent was ready has the list of the tool modules until then. While
  the account's permissions cannot be read the list is empty, and the right one is sent as soon as
  they can. The page replaces its tool list (Settings, the `/` suggestions, the sub-agent hotbar).
- **Custom tools (admin only):** `custom_tool_created`, `custom_tool_updated` and
  `custom_tool_deleted` (`{ name }`) and `custom_tool_permissions_updated` (`{ name,
  shared_with }`) confirm the matching command to the asking socket, followed by the
  per-connection `tools_list` refresh; `custom_tool_source` (`{ name, source }`) answers
  `get_custom_tool_source`, `custom_tool_users` (`{ users }`, each `{ id, username,
  user_scope_id, role }`, active non-admin accounts) answers `get_custom_tool_users`. A
  non-admin or a failed operation gets `custom_tool_error` (`{ error }`). The page clears the
  editor's saving state or shows the error, fills the share picker, and passes the source on as
  the DOM event `vaf:custom_tool_source`.
- **Workflows (admin only):** `workflow_updated` and `workflow_deleted` (`{ workflow_id }`)
  confirm `update_workflow` and `delete_workflow` (as `workflow_created` does for
  `create_workflow`), each followed by a fresh `workflows_list`; `workflow_error`
  (`{ error, code }`) answers a non-admin or a refused save (a bad id, a built-in workflow).
  Asking socket only; the page clears the editor's saving state or shows the error.
- **Skills:** `skills_list` (`{ skills, error? }`) answers `get_skills` filtered by the
  account (admins also get invalid skills, `can_manage` and each skill's `source`); after
  every skill change each connection gets its own list (`_broadcast_skills_update`).
  `skill_created` (`create_skill`, `upload_skill`), `skill_updated`, `skill_deleted`
  (`{ skill_id }`) and `skill_permissions_updated` (`{ skill_id, shared_with }`) confirm an
  admin's change to the asking socket; `skill_error` (`{ error, scan?, can_override? }`)
  answers a non-admin, a failure, or a HIGH security-scan block (`scan` is `{ score, level,
  findings }`, with `can_override: true`). `skill_source` (`{ skill_id, source }`) answers
  `get_skill_source`; the web UI does not handle it (admins read `source` from
  `skills_list`). The page refreshes the grid, closes the editor on success, and shows
  `error` (not `scan`).
- **Trusted sources:** `trusted_sources_list` (`{ categories, error? }`, each category
  `{ id, name, description, is_custom, sources }`) answers `get_trusted_sources`;
  `trusted_source_updated` (`{ ok, categories?, error?, code? }`) answers `add_trusted_source`,
  `remove_trusted_source`, `create_trusted_category` and `delete_trusted_category` with the
  new list. Asking socket only; the page replaces the Settings list or shows the error.
- **Automations:** `create_automation_result` and `update_automation_result` (`{ ok,
  automation?, error? }`, `automation` as `_automation_wire` builds it) and
  `delete_automation_result` (`{ ok, error? }`) answer their commands on the asking socket;
  see **Automations** above. The page resolves the pending create or update form and
  refetches `get_automations` after a successful update or delete.
- `artifact_update` (`{ file, code, updatedAt, source, sessionId? }`): the chat's stored
  artifact, sent with `sessionId` to the socket that connects or runs `load_session` when
  the chat has one, and without it to every subscriber of the chat after an `artifact_edit`
  (`broadcast_to_session`). The page puts file and code into the sub-agent window's
  artifact editor, unless the person has unsaved edits there.
- `autosuggest_result` (`{ text, suggestion }`): answers `get_autosuggest` on the asking socket,
  suggested from what this account typed; there is no answer for an empty text, an account
  without a suggester, an ask of more than 100,000 characters, an ask a newer one replaced, or a
  lookup that took longer than 1 s. `text` is the text of the ask, unchanged and whole: the page
  drops an answer whose text is no longer the one in the box, and shows any other as the chat
  input's completion.
- **Attachment index:** `attachment_indexing` (`{ sessionId, count }`) when indexing of the
  chat's attachments starts (`set_sidebar_documents`, a report opened in the viewer; only
  with `attachment_rag_enabled`), then `attachment_indexed` (`{ sessionId, count }`),
  `attachment_index_error` or `attachment_index_cancelled` (Stop cancelled the task), both
  `{ sessionId }`. Sent to the chat's subscribers (`broadcast_to_session`); the page drives
  the Document Viewer's indexing banner and the learn button's ready state.
- `sidebar_documents_denied` (`{ sessionId, reason: "access_denied" | "unreadable" |
  "not_owned" }`): answers `set_sidebar_documents` on the asking socket when the documents
  are not kept. `access_denied` is the ownership gate's refusal (another account's chat, a
  session file that cannot be read, an id the account may not claim, an id that cannot name a
  session file), and it names no cause on purpose: if those cases answered differently, an
  account could test which `telegram_<id>` or `whatsapp_<user>_<jid>` chats exist and
  whether another account has a default chat. The owner of a chat whose file cannot be read
  is refused here too, because ownership of an unreadable file cannot be established. The
  two other reasons are measured only after the gate let the caller through. An admin, whom
  the gate lets through for a file that cannot be read, gets `unreadable` before any
  document is converted: the chat is opened with `load_or_new`, which creates a missing
  chat for the connection's account and raises for one it cannot read. The chat is opened
  again for the save, after the conversion. Both times its owner is checked on the chat as
  loaded, by the ownership rule (`session_access_allowed`, handed the loaded chat; a chat
  with no file yet is judged as a missing id): a connection without an account gets
  `not_owned` there, whatever owner the chat records. A file that became unreadable
  meanwhile gets `unreadable`, and, for an account, a free id another account took meanwhile
  gets `not_owned`, also when that chat's file cannot be read (an account is told
  `unreadable` only when the ownership gate loaded a chat under the id, else it could tell
  whether another account's new chat is intact; the account's own chat removed during the
  conversion with another account's appearing under the id is answered by that file's state,
  because it cannot be told apart from its own chat damaged meanwhile); the uploads this
  attempt saved in the chat's attachments folder are removed. Either way nothing is stored
  or indexed, and the chat's file stays as it was. The page ends that chat's indexing
  banner (attaching set it before the send, and a refused list is never indexed, so no
  indexing event follows), also for a chat switched away from, and shows a passing notice
  in the neutral toast for the chat on screen: `main.sidebarDocumentsUnreadable` for `unreadable`,
  `main.sidebarDocumentsNotOwned` for `not_owned`, and `main.sidebarDocumentsDenied`, which
  names no cause, for `access_denied` and any other reason.
- `learn_started` (`{ sessionId, id, name, taskId }`) and `learn_denied` (`{ sessionId, id, name,
  reason, message? }`) answer `learn_document_start` on the asking socket; see that command
  above for the reasons. The page sets the document's learn button state and says a refusal in
  the shared passing toast, in the person's language and only while that chat is on screen: a
  sentence of its own for `already_learned`, `already_learning`, `tool_not_allowed` and
  `permission_unreadable`, otherwise `main.learnDenied`, which names no cause.
- `rag_results` (`{ sources }`, each `{ text, full_text, score, metadata }`, `text` cut at
  200 characters): the memory search's hits (`vaf/memory/rag.py`), without the query. An
  account frame (`announce_to_account`): to that account's connections only, nothing
  without an account. The page shows the top ten by score in the RAG hits panel.
- `gate_required` (`{ gate_id, sessionId, tool, reason, ... }`: the full set, with the
  argument preview and `command_categories` for a shell command, is built in
  `vaf/core/tool_dispatch.py`), `gate_decision` (`{ gate_id, sessionId, tool, decision }`)
  and `gate_expired` (`{ gate_id, sessionId }`): see `gate_response` above. The page opens the
  confirmation dialog, and closes only the dialog of that `gate_id`.
- `context_restore` (`{ sessionId, status, reason? }`, `status` `queued` or `refused`, `reason` `busy`
  or `error`): see `restore_context` above. VAF's own page never asks and ignores it.
- `regenerate_refused` (`{ sessionId, reason }`): see `regenerate_last_reply` above. The
  page drops the armed regenerate action and shows a four-second notice for the reason.
- `room_task_history` (`{ roomId, tasks }`): see `room_task_history` among the room
  commands above. The page fills the room's task record view, kept apart from the polled
  room view.
- **Speaker enrollment:** answers to the `speaker_enroll_*` and `speaker_profile_*`
  commands, on the asking socket, for the connection's account (the local admin scope
  without one). `speaker_enroll_started` (`{ target_seconds, max_rounds, lang, lines }`);
  `speaker_enroll_round_result` (`{ ok, quality, gained_seconds, net_seconds, rounds,
  confidence, done, target_seconds?, max_rounds? }`, only `{ ok, quality }` for a bad
  format); `speaker_profile` (`{ profile, saved }` after `speaker_enroll_finalize`,
  `{ profile, enabled }` for `speaker_profile_get`, `{ profile: null }` after
  `speaker_profile_delete`); `speaker_enroll_aborted` (no payload) after
  `speaker_enroll_abort`, which the web UI does not handle. `VoiceEnrollmentCall.tsx` reads
  the first three on its own listener; `page.tsx` keeps `speaker_profile` for Settings.
- **Live call:** `voice_call_started` (`{ ok, lang, exclusive, reason, server_endpoint }`,
  `reason` null, `model_loading` or `no_model`) answers `voice_call_start`;
  `VoiceCallLayer.tsx` shows the muted or loading state and the time-sharing flag, and arms
  the PCM stream when `server_endpoint` is true. `voice_call_ended` (no payload) answers
  `voice_call_end`; the web UI does not handle it. `voice_turn_end` (`{ reason: "semantic"
  }`): see **Live call (voice agent)** above. All go to the asking socket.
- `auth_state` (`{ authenticated, accountId, username, role, protocolVersion, chatFields }`): the first
  frame of every connection, before anything else; see the connection sequence and
  [Version, registry and errors](#version-registry-and-errors). The page decides the protocol
  version and the account on it before it applies any other frame. `chatFields` is a list of
  the optional fields of `chat` this connection may use beyond the page's own: `atFiles`, and
  `workFolder` for a connection from this machine. A server from before it sends none, and a
  client then sends neither, because an unknown field is dropped without an answer. The web UI
  uses neither.
- `state_full` (`{ data }`, `data` = `{ status, last_message, tasks, system_metrics }`): sent by
  `WebInterfaceManager.connect` right after `auth_state`. It carries no log lines and no chat
  content, and `status` is always `idle`: a turn's status goes to its chat. The web UI does not
  handle it.
- `error` (`{ code, message, command }`, plus `client_id` for `room_rate` and `sessionId` for
  the two `artifact_edit` answers; no `command` on the gate's two answers): a refused command
  or a frame the gate refused, to the asking socket only; the codes are in
  [Version, registry and errors](#version-registry-and-errors). The page reads `room_rate`,
  says that a deleted room's shared folder could not be removed completely (`room_files_left`),
  turns the artifact editor's "Saving…" of the chat named by an `artifact_edit` answer into "Not saved" (that
  frame passes its filter of other chats' frames, and for a chat that is not open nothing else
  runs), and runs its reconnect fallback for a chat it asked for again; it shows no other error
  text. Of the answer frames' codes, the page reads `busy` on `stt_error`, compared through
  `WsErrorCode`.
- `generation_stopped` (`{ sessionId, subagentsKept }`): answers `stop_generation` on the
  asking socket. The page ends the chat's loading state and its queue line. The other
  connections of the chat hear of the waiting turns it dropped by `turn_left_queue`.
- `sidebar_documents_restored` (`{ contents, sessionId }`, each entry as in `sidebar_documents_set`,
  with `id` and `htmlContent`, but without its `data`):
  the attachment list stored for a chat, sent with the connect-time auto-load and with
  `load_session` when the chat has one. The page restores it only into an empty Document
  Viewer. A client that wants to show a document's pages loads them from its `path` when that is
  an absolute path (a sentence means there is no file) and there is no `htmlContent`: by its
  suffix, a `.pdf` from `GET /api/file`, a `.docx`, `.pptx`, `.odt`, `.ods` or `.odp` from
  `GET /api/file/as-pdf`, a workbook from `GET /api/file/xlsx-model`. The `id` says which
  document the answer belongs to. A document whose `path` is a report or a file the agent opened
  shows that file as it is now, while `content` stays the text from when it was opened.
- `real_context_payload` (`{ system, rag_preview, history }`) and `memory_learning`
  (`{ status, session_id, memories_saved?, message }`): port events (fields in the table of
  [EMBEDDING.md](../EMBEDDING.md)); the first goes to the account's connections only, the
  second to the chat. The page shows the exact prompt in the context panel and the learning
  banner (cleared after 90 s if no end arrives).
- `tasks_update` (`{ tasks, sessionId? }`): `WebInterfaceManager.set_tasks` would send it
  through `_push_session_update`, but nothing calls that method, so it is never sent. The web
  UI does not handle it.
- More about frames described above, kept from the web UI guide: a `session_list` room row
  carries more than a chat row (`roomId`, `roomKind`, `role`, `unread`, `members`, `closed`),
  and `kind` is what keeps a room out of the session loader; every row comes from the one
  projection (`session_list_payload` in `vaf/core/session.py`), and a hand-built row that
  dropped these fields once made every chat in the sidebar look empty. A
  `browser_interactive_state` of `busy` with the reason `transfer_running` means the previous
  holder's file transfer or sign-off on the shared browser is still running; the window says
  so (`main.browserTransferRunning`) and the person tries again in a moment. `new_log`'s
  `level` takes the seven values of `vaf.core.narration.LEVELS`; the page does not read it and
  shows a line as a system step by its `source` alone.
- `cross_chat_hints` (`{ hints }`, each `{ session_id, session_name, age, score, text }`):
  pointers into the person's OTHER chats
  that were added to this turn's prompt below the retrieved memories; the page shows them as a
  section of their own in the RAG snippets panel rather than inside `rag_results`' `sources`,
  which is sorted by score and cut at ten. They are sent on every turn the lane runs, with an
  empty list when nothing matched so the panel stops showing the previous turn's hints, and
  routed to the account only (dropped when the scope is unknown): they carry text out of
  another conversation.

## An Office File as PDF

- `GET /api/file/as-pdf?path=...` answers a `.docx`, `.pptx`, `.xlsx`, `.odt`, `.ods` or `.odp` as
  `application/pdf`, a download with `Cache-Control: no-store`. Who may ask is decided as for
  `GET /api/file`. The PDF is made for each request and not stored. The request waits
  under the caller's account, before the file is read, in the `attachment-page` queue and then for
  the converter in the `gotenberg` queue (at most 15 s each), and for a `.docx` a LibreOffice on
  the server is the second chance when the converter gives nothing.
  - 400 for another kind of file, 403 and 404 as for `GET /api/file`, 413 for a file over 100 MB,
    422 with the reason for one the package checks refuse.
  - 503 with `detail` `{"code": "preview_busy" | "preview_unavailable", "message": ...}` says
    nothing about the file: the queue gave no turn (ask again), or no converter gave a PDF.
  - One account may have three requests waiting, so a client asks for one after the other.

## Native DOCX Editor Endpoints

The native DOCX editor uses dedicated backend endpoints instead of the legacy HTML roundtrip:

- `GET /api/file/docx-model`
  - Loads `.docx` into VAF's native DOCX model. `source` in it is the opened file (base64) and
    `source_revision` its SHA-256. A merged cell comes once, with its `column_span` and `row_span`;
    `grid_before` of a row is the number of columns free before it.
  - 503 with a sentence as `detail` while the document reader is busy or cannot start (also
    `GET /api/file/as-html`), which says nothing about the file; 500 with the reason for a file
    that cannot be opened.
- `POST /api/file/save-docx-native`
  - Saves the native DOCX model back to `.docx`: the edited places are changed in the file it was
    opened from. Send back the model as it came, with your edits: `source`, `source_revision`,
    `path` and the `id` of every block, row, cell, paragraph and run. A block without a known `id`
    is new, one that is missing is deleted.
  - `lost` in the answer names what went with a deleted block and was not shown (`comments`,
    `content_left_out`, `tracked_changes`, `unsupported_block`). It comes with `redirected`: the
    document was written to the copy named in `path`, the original is as it was.
  - 409 with `detail` `{"code": "copy_exists", "path", "current_revision", "message", "lost",
    "other_file"}` when such a copy is there already: nothing was saved. Without the deletion the same
    save goes into the file. With `"other_file": true` the model was not opened from this file (see
    below), and undoing a deletion does not change the answer. `lost` and `other_file` are missing
    when the copy was asked for with `as_copy`.
  - A model without `source` is written as a new document. After that first save, load the model
    of the new file and go on with it: the one you sent still has no `source`. Over a file that
    exists, a copy included, a model without `source` goes to that file's copy, as does a save to
    another file than the one named by the model's `path`. One exception: the opened file's own
    edit copy, where an earlier save may have gone, is saved in place by a model with its `source`.
  - 422 with `detail` `{"code", "message"}` when `source` does not match `source_revision`, or the
    document cannot be saved here (it would be too large to open again, is damaged or is not a Word
    file). 503 with `detail`
    `{"code": "reader_busy" | "reader_unavailable", "message": ...}` while the document reader is
    busy or cannot start (also `POST /api/file/save-pptx`), with `as_copy` too: nothing was
    written, and the same request can be sent again.

These endpoints are used only for the native DOCX editor path. The legacy HTML editor endpoints remain available for non-DOCX editor flows.

## Troubleshooting Checklist

### 0) Log Locations (Debug Builds)

WebUI debug traces are written to the first writable location in this order:

1. `VAF_LOG_DIR` (if set)
2. Repo `logs/` (preferred, so WebUI debug files sit next to `queue.log` etc.)
3. `Platform.data_dir()/logs` (OS-specific app data dir)
4. `Platform.vaf_dir()/logs` (user home)
5. Package `vaf/logs` (last resort; the current working directory if none is writable)

Useful files when debugging WebUI / LLM / queue (all under the log dir above):

| File | Contents |
|------|----------|
| `queue.log` | **QUEUE_ADD**, **QUEUE_GET**, **QUEUE_CHAT_START** / **QUEUE_CHAT_END**, **QUEUE_CHAT_FAIL**, **QUEUE_DONE**, **[METRICS]** (class depths, inflight, oldest wait, policy) |
| `backend.log` | Backend per chat_step `[api(...)` / `server(8080)` / `library(...)]`, **503 model_loading retry**, **unavailable_after_retries**, **calling_8080**, **read_timeout no_data_60s** / **heartbeat_timeout no_data_30s** / **read_timeout_during_stream**, **\[CHUNK\]** / **\[CONTENT\]** (API stream) |
| `webui.log` | **\[WARNING\]** only when a message is dropped (no server loop). Stream/emit logging is disabled to avoid UI lag. |
| `rag.log` | RAG timing, search debug, embed calls, snippet count, user scope, failures |
| `memory.log` | **\[COMPACTION\]**, **\[USAGE\]** RSS, **\[EMBED\]** load, **\[PROFILER\]**, **\[WHISPER\]** (all timestamped) |
| `headless.log` | **\[STARTUP\]** Headless PID, log dir, Memory Profiler status; **\[LIFECYCLE\]** checkpoints from IPC cleanup through Agent init to main loop entry (always written, independent of `debug_logs_enabled`); **\[FATAL\]** full traceback if the worker thread crashes before entering the main loop |
| `prompt.log` | **\[SOUL\]** persona block, **\[SYSTEM_FULL\]** full prompt dump (multi-line) |

### 1) WebSocket Connected, But No Answer

**Expected logs in WebUI timeline:**
- `Queued input for session ...`
- `Processing task for session ...`
- `Starting chat_step for session ...`

If `Queued input...` is present but no further logs appear:
- **Headless agent is not consuming the queue.**
- Open `headless.log` and check `[LIFECYCLE]` entries - they trace every startup phase (IPC cleanup → Agent init → TaskQueue → SessionManager → main loop). The last `[LIFECYCLE]` entry shows where the worker stalled or crashed.
- If `[FATAL]` appears, it contains the full traceback of an unhandled exception that killed the worker thread.
- If no `[LIFECYCLE]` entries appear at all, `headless_runner.py` was never called - verify the tray starts the `HeadlessAgent` thread.
- On startup the headless runner calls `tq.reset_runtime_state()` to clear orphaned in-flight session locks from a previous crash. If tasks are queued but the worker loops without picking them up, check for stale `session_inflight` entries via `tq.get_queue_stats()`.

If enqueue is accepted but task appears in a messenger session unexpectedly:
- Check for routing guard logs: `[ROUTING_WARN]` / `[ROUTING_BLOCK]` in `headless.log`/`backend.log`.
- Ensure frontend sends explicit `sessionId` and connection subscription is correct.

If `Starting chat_step...` appears but no response:
- **chat_step crashed or hung**.
- Check if the error mentions encoding (`charmap`); fix with UTF-8 output.
- For local backend: if `backend.log` shows `calling_8080 attempt=1` and nothing after, the server may have stopped sending data. The agent now applies a 5‑minute read timeout; after that it ends the step and the queue continues. Check `server.log` and machine load if timeouts repeat.

If the agent replies with "I cannot see/open the attachment" even though files were uploaded:
- Confirm attachment indexing exists in `rag.log` (`ATTACH_INDEX session=... indexed=...`).
- Check the session file (`~/.vaf/sessions/<session>.json`) and verify `runtime_state.sidebar_documents` is not empty.
- Root cause seen in production: `SessionManager.save(sync_state=True)` overwrote `runtime_state` with provider snapshot data and dropped non-provider keys such as `sidebar_documents` and `editor_selections`.
- Fix: merge snapshot keys into existing `runtime_state` instead of replacing it; preserve non-provider runtime keys.

### 1b) Local Backend Not Reachable

If you see `LLM Call Failed: HTTPConnectionPool(127.0.0.1:8080)`:
- The local HTTP backend is not running or was stopped.
- Ensure the tray is running and the backend is reused instead of starting a second process.
- If multiple `llama-server.exe` instances appear, close all of them and restart the tray.

### 1c) 503 "Loading model" on first prompt / local model no thinking / RAM 15–20 GB

- **503 on first prompt**: Headless now waits for `http://127.0.0.1:8080/v1/models` to return 200 (up to 2 min) before the first chat when using the server backend; the WebUI shows "Model is loading, please wait..." during that time.
- **Local model thinking**: Once the first request no longer hits 503, the server path streams `reasoning_content` (thinking) correctly. Tool calls emitted inside `<think>` are still parsed (agent searches `full_response` + `full_reasoning` for `<tool_call>...</tool_call>`); the system prompt instructs the model to place tool calls in the main response.
- **RAM spike (double model)**: On Windows, `force_server` defaults to **true** so the agent uses the HTTP backend (8080) only and does not load the library in-process. If the server block was skipped (e.g. server failed to start), the agent checks 8080 again before loading the library and reuses the server if reachable.

### 2) Messages Filtered on Frontend

If `agent_message_update` appears in WS frames but UI is empty:
- Check `currentSessionId` in `web/app/page.tsx`.
- Ensure `history_update` was received after connect.

### 3) No `agent_message_update` in WS Frames

If only `stats` or `new_log` arrives:
- The agent likely failed before streaming.
- Check the timeline for "An unexpected error ended this turn" and the service log for
  `Error during chat step`, which names the chat and the error. `crash_<date>.log` holds the
  same error with its trace (`chat turn failed, chat <id>`), also where the service log does not
  exist (VAF started from the Windows shortcut).

### 3b) A reply followed by "Model health: no tool ran ..."

The model announced work and called no tool, and the chat's model-health score reached mid (`vaf/core/model_health.py`, [AGENT_LOOP.md](../agents/AGENT_LOOP.md#model-health-a-stuck-model-or-a-normal-error)). The reply stays in its bubble (no `clear_last_assistant`), a `new_log` entry says the turn is re-run once, and the re-run's tool call or answer streams below it. No new event or payload field exists for it. Check `backend.log` for the `[MODEL_HEALTH] score= level= signals= reaction=` line of each scored generation.

### 4) Sub-Agent Panel Does Not Open

Expected triggers for the docked panel:
- a `subagent_update` frame (preferred)
- `subagent_output` / `subagent_output_stream`
- `tool_update` with sub-agent tool name (e.g., `librarian_agent`)
- `new_log` with source/message containing "Sub-Agent"

If the tool card expands but the panel does not open:
- Confirm the WebSocket payloads include `sessionId` matching `currentSessionId`.

## Known Failure Modes and Fixes

| Symptom | Likely Cause | Fix |
|---|---|---|
| `Error during chat step ... charmap` in the service log | Windows console encoding | Set `PYTHONIOENCODING=utf-8` and reconfigure stdout/stderr |
| `LLM Call Failed: HTTPConnectionPool(127.0.0.1:8080)` | Backend not running or duplicate server start | Restart tray; ensure only one `llama-server` is running |
| Chat stuck after `calling_8080` (no `QUEUE_CHAT_END`) | Local server stopped sending stream data | Agent now times out after 5 min and ends the step. If it keeps happening, check model load and RAM; see **Local Server: Request Timeouts** in `docs/llm/API_INTEGRATION.md`. |
| Prompt is processed (`QUEUE_CHAT_END`) but Web UI shows only loader/no live answer | Stale `_server_loop` in `web_interface` (pushes are dropped with `PUSH_DROP _server_loop is NOT RUNNING`) | `WebInterfaceManager.connect()` re-binds to the active loop, invalid loop refs are auto-cleared, and a HTTP fallback push path is used when no loop is available. Subprocess bridge events are also posted to the internal non-SSL API channel (`127.0.0.1:8005`) when TLS is enabled. When that fallback's connect fails (no web server), the local API counts as down for 10 s (the instance `LOCAL_API_DOWN` in `vaf/harness/web_interface.py`, an `OutageMemory` from `vaf/core/outage.py`) and events are dropped without a dial, logged `PUSH_DROP local API down, not dialed`. The CLI heartbeat still dials every 5 s and reports what it finds, so a heartbeat that gets through ends the pause early. Only the live view is affected: results arrive through the runner's queue drain. |
| Messages appear in CLI only | Headless agent not running | Ensure the tray starts the runner thread: every start goes through `web_server._ensure_headless_agent_runner`, which logs `Headless agent runner started (tray)` |
| `QUEUE_ADD` in queue.log but no `QUEUE_GET` | Worker thread crashed during startup (e.g. `UnboundLocalError` from local re-import shadowing a module-level import) | Check `headless.log` for `[FATAL]` traceback; avoid `from ... import X` inside `run_headless_agent()` when `X` is already imported at module level |
| Attachments are indexed (`ATTACH_INDEX`) but agent says it cannot see document | `runtime_state` overwrite during `SessionManager.save(sync_state=True)` dropped `sidebar_documents` | Preserve non-provider runtime keys when syncing provider snapshot (merge instead of replace) |
| WebUI shows only system logs | `agent_message_update` filtered by session | Fix session sync and auto-load `history_update` |
| Sub-agent window never appears | No `subagent_update` emitted | Send periodic sub-agent status updates from headless loop |
| Tool cards stuck on "Executing..." | `_emit_to_web_ui()` gated by the process-wide `VAF_THINKING_MODE` env var (no longer set; the gate reads the call's own context), blocking tool events for active sessions during background thinking | Removed `_emit_to_web_ui()` gate from tool start/end in `agent.py`; events emit via `broadcast_to_session` for every agent except a scheduled automation's (`_background_run`, suppressed on purpose) |
| Tool cards show "Executing..." after reload | Backend `history_update` did not include `toolName`/`toolId`/`toolStatus` for tool messages | Fixed `web_server.py` to read top-level `name`/`tool_call_id` keys and default `toolStatus` to `"completed"` |
| Messages in wrong order after reload | Timestamp sort mixed client/server times; orphan cache messages misplaced | Removed timestamp sort; added turn-based role sort as safety net |
| Automation result not shown in WebUI (only created files appear) | Result delivered via streaming `agent_message_update`, which overwrote/dropped the bubble when no live turn was active; the `session_unread` fallback was filtered out by the cross-session guard | Deliver results via `agent_message_append` (always appends a new bubble); allow `session_unread` and `agent_message_append` through the cross-session filter |
| Chat empty after app start until switching sessions and back | The socket frame handler is built once per connect and sent `load_session` through the `ws` STATE variable, which its closure holds as `null` on every connect: the send silently did nothing. The same class froze every other state the handler read | The handler sends through `wsSocketRef.current` (set before `onopen`) and reads state through refs; `tests/test_ws_frame_handler_live_state.py` guards the whole handler |
| Reply not read aloud automatically although Auto-read is on | The frame handler read `config` and `ws` from its connect-time closure (`{}` and `null`), so the `speak` frame was never sent; the server log never shows `[WebSocket] speak request received` for a reply nobody clicked | `configRef` and `playingMessageIdRef` for the condition, the send through `wsSocketRef`; the same guard test |
| LAN WebUI keeps reconnecting / connection lost on a heavy session | Oversized `history_update` frame (inline base64 images) exceeded the proxy relay's default 1 MB per-frame cap (`PayloadTooBig`), tearing down the relay | Proxy relay connects to the backend with `max_size=None`; every uvicorn passes `WS_MAX_SIZE_BYTES` (200 MB) explicitly - see WebSocket Frame Sizing below |
| Coming back to a busy chat: the streamed reply, the specialist's window, tool cards or file chips missing until the next live event, or a sentence typed in one chat sitting in the next one's box | The browser receives nothing for a chat it left (one subscription), the running turn is stored only when it ends, chips were browser state only, and the composer was one global field | The server's per-chat record and `live_replay` after every `history_update` of a load (`vaf/harness/live_view.py`), chips stored on the session, the composer kept per chat in memory |
| Stop button / loader from chat A visible in chat B, or stuck forever after switching back | Per-turn state was process-global (sub-agent window, workflow store, stop-press feedback, tool avatar) and the terminal events that clear the per-session flags were dropped by the cross-session filter, so a stale "generating" could never heal | Sub-agent window snapshots are swapped per session on switch, the workflow store records its run's `sessionId`, transient stop/tool state is cleared on switch, `message_complete`/`generation_stopped` pass the filter for bookkeeping, and `history_update.isActive` (queue-answered, per session) is the truth on a genuine switch |

## Message Ordering (history_update)

When the frontend receives `history_update`, it applies a multi-step pipeline to produce correct message order:

1. **Idle reload fast path (source of truth)**: If the session is not active (`isActive=false`), the frontend uses backend `history_update` as-is and skips cache/orphan merge. This avoids stale client fragments and improves reload stability.
2. **Server order (`_order`)**: For active-session merge paths, server messages are indexed by response order.
3. **Restricted orphan merge**: Only the browser's own system log lines are re-added from its kept copy (`keepCachedOrphan`). A kept assistant bubble, tool card or user prompt is never re-added: the server sends the running turn's prompt with the `history_update` and its cards and streamed text with the `live_replay`, so a kept copy could only be a stale one.
4. **Reorder + dedup**: System/tool messages are normalized into turn order and duplicates are removed.
5. **Thinking merge (parser-based)**: Thinking-only assistant orphans are detected via `parseContent()` (works for complete and incomplete think blocks) and merged into adjacent answer assistant messages.
6. **Turn-based role sort (safety net)**: Within each turn (between user messages), messages are sorted by role weight: `system (0) → tool (1) → assistant (2)`, using stable ordering within the same role.

**Important**: The pipeline does NOT sort by timestamp. Timestamp-based sorting was removed because network clients have different client-side vs. server-side timestamps, causing messages to appear in the wrong order (e.g., system messages above user prompts).

## WebSocket Connection Role Storage

When a WebSocket connection is established, the user's role from the JWT token is stored via `manager.set_connection_user(websocket, user_id, username=..., role=...)`. The `get_config` and `save_config` handlers use `manager.get_connection_user_role(websocket)` to determine admin status, in addition to the legacy scope-based check. `save_config` refuses a `config` that is not a JSON object (null included), nests deeper than `Config.MAX_SAVE_DEPTH`, is larger than `Config.MAX_SAVE_BYTES` (4 MB, for an ordinary account 512 KB) or holds text UTF-8 cannot encode with `config_saved` and `status: "error"`, as `PATCH /api/config` answers 422 (`Config.require_save_body`). `tts_auto_speak` in `config_update` is the connection's own account's value, and a save stores it for that account only. This ensures that the admin role from the JWT is respected even if the scope ID does not match the local admin scope. The session ownership gate also reads this stored role, treating role `admin` (or a connection scope equal to the local-admin scope) as admin, so the desktop/admin connection is not locked out of session commands even when its connection scope is `None`.

## WebSocket Frame Sizing

The proxy WS relay (`vaf/network/https_proxy.py`) connects to the backend with `max_size=None`.
A `history_update` frame can embed inline base64 images, which pushes a single frame past the
`websockets` library default of 1 MB per frame. Without `max_size=None`, the relay raises
`PayloadTooBig` and tears down the connection, so a LAN client reconnect-loops with "connection
lost" on a heavy session. The bound is `WS_MAX_SIZE_BYTES` (200 MB,
`vaf/core/log_helper.py`), passed explicitly by EVERY uvicorn the product starts:
both tray lanes (main port and the internal 8005 channel the proxy relays
into) and the proxy's own front listener; a pin test walks all `uvicorn.Config` sites.
Until this was shared, the desktop/tray path capped at
uvicorn's 16 MB default, and an attachment above ~12 MB raw died mid-upload with
nothing but the reconnect banner. Chat attachments carry an additional named 100 MB
per-file gate on both sides (client before base64, server after decoding).

## Key Files

- `vaf/harness/web_server.py` (WebSocket server & routing)
- `vaf/harness/web_interface.py` (broadcast manager)
- `vaf/core/headless_runner.py` (WebUI agent loop)
- `vaf/network/https_proxy.py` (integrated HTTPS reverse proxy: streaming relay, WebSocket relay that asks the backend first)
- `web/app/page.tsx` (frontend session filtering, message ordering & render)
- `vaf/harness/ws_protocol.py` (the `/ws` registry: version, types, error codes, the gate) + `web/lib/wsProtocol.ts` (its generated TypeScript)
- `scripts/wire_contract.py` + `tests/fixtures/wire_contract/` (the snapshot of the HTTP routes and the `/ws` message types; see Message Types)

*Last updated: 2026-12-18*
