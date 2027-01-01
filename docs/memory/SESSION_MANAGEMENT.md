# VAF Session Management & Chat Synchronization

This document describes how VAF manages user sessions across TUI (Text UI), WebUI, and persistent storage.

---

## Architecture Overview

```mermaid
flowchart TB
    subgraph Frontend["WebUI (Next.js)"]
        FE_State[currentSessionId State]
        FE_WS[WebSocket Client]
    end
    
    subgraph Backend["Python Backend"]
        WS_Server[WebSocket Server]
        TaskQueue[Task Queue]
        Agent[Agent Instance]
        SessionMgr[Session Manager]
    end
    
    subgraph Storage["Persistent Storage"]
        Sessions[(~/.vaf/sessions/*.json)]
    end
    
    FE_WS -->|"chat + sessionId"| WS_Server
    WS_Server -->|"add(session_id, input)"| TaskQueue
    TaskQueue -->|"get()"| Agent
    Agent -->|"load/save"| SessionMgr
    SessionMgr -->|"read/write"| Sessions
    Agent -->|"emit updates"| WS_Server
    WS_Server -->|"filter by sessionId"| FE_WS
```

---

## Session ID Flow

### 1. Frontend → Backend (Sending Messages)

When user sends a chat message:

```typescript
// web/app/page.tsx (line 645-650)
ws.send(JSON.stringify({
    type: 'chat',
    content: textToSend,
    files: filesData,
    sessionId: currentSessionId  // CRITICAL: Must include session ID
}));
```

### 2. Backend Processing

```python
# vaf/harness/web_server.py
# Priority: explicit message sessionId > connection sessionId > user-scoped fallback.
requested_session_id = cmd.get("sessionId")
connection_session_id = manager.get_session_for_connection(websocket)
session_id = requested_session_id or connection_session_id

# Safety: prevent implicit WebUI fallback into messenger sessions.
if (not requested_session_id) and isinstance(connection_session_id, str) and connection_session_id.startswith(("telegram_", "discord_", "whatsapp_")):
    session_id = None

if not session_id:
    session_id = default_session_id(manager.get_connection_user(websocket))

# Ownership gate before the first side effect (session_access_allowed).
allowed, _ = _ws_session_owner_ok(websocket, session_id, allow_missing=True)
```

The gate refuses an id that cannot name a session file for everyone (`check_session_id`: a path separator, `.` or `..`, a leading dot, a control character, a drive prefix, surrounding spaces, more than 250 bytes). For an id with no file yet, a non-admin passes only with an id the server hands out: a minted `<colour><6 digits>` (the New chat button saves one before the first message) or their own default chat. The admin passes every missing id.

### 3. Task Queue → Agent

For each task (chat or command), the runner calls `agent.load_session_context(task.session_id)` so the agent’s history and context match the task’s session. The queue now supports class-aware scheduling (`interactive`, `automation`, `background`) with optional weighted fairness; legacy single-queue behavior remains available by config. Example (conceptually):

```python
# vaf/core/headless_runner.py (chat task path)
task = tq.get()
agent.load_session_context(task.session_id)
# ... then process task.input_text (chat) or _handle_command (system command)
```

For channel-origin tasks (Telegram/WhatsApp/Discord), the queue task metadata is authoritative for user identity (`user_scope_id`, `username`, `role`). After loading session context, the runner re-applies these metadata fields to avoid stale session metadata overriding channel routing or user-scoped tools. The `username` and channel ids are re-applied unconditionally, but `user_scope_id` is now re-stamped onto the session only when the session has no scope yet - an already-owned session is never relabeled, so a queued chat cannot take it over (takeover hardening). A system command (`task_queue.is_system_command`) stamps nothing: its session is the shared command id `system`, which names no chat of the account that queued it, and the session commands carry the sender's scope, so a chat a web client named `system` would otherwise belong to the first account that started, switched or renamed a chat.

For channel-origin tasks, the runtime prompt context is additionally bounded to a recent history window (default: `15`, configurable via `channel_history_window_messages`):

- The window applies to **history elements** (e.g., `user`, `assistant`, and any replayed tool/system entries), not only user prompts.
- The effective in-memory prompt is `system prompt + last N elements` (when a system prompt exists at index 0).
- This is a sliding window: when a new element arrives, the oldest element in the window drops out.
- Older messages are **not deleted** from session storage; they remain in the session file for persistence/debugging.
- This window is independent from tool-loop protection. The separate two-stage tool-turn limit (soft at 50, hard at 75) controls recursion depth in one generation step, not session replay size.

When the session is loaded, `load_session_context` first declares it (the agent's `current_session_id`, the session context variable and the per-session persistence store), so the system prompt it builds names this chat's workspace and carries this chat's working memory, never the chat being left. It then clears the ContextManager's per-chat state and lets `SessionManager.load(session_id, restore_state=True)` restore `runtime_state` (including ContextManager: intent, state, narrative summary) from the session file, so the agent has the correct high-level context for that session. A rebuild of the session the agent is already on (`force=True`, a background append) is the same conversation: the loader keeps its live provider state (the context state and any other registered provider) and does not restore the saved snapshot over it. The context broadcast that ends every load and every turn (`_broadcast_context_status`) reads the session file only for its turn count, without restoring anything (`restore_state=False, repoint=False`), so it cannot roll back a summary the turn just wrote. A restore never sets the context window either: `max_tokens` and `trigger_threshold` stay in the snapshot for readers of the file, while the window comes from the running engine, re-synced every turn. If the load raises after the session was declared, the agent fails closed: no history, no context state, no current session in the attribute or the context variable, no working memory bound, and the identity the caller bound; a caller that catches the failure and goes on gets a fresh conversation at its next turn (`chat_step` runs `init_chat()` on an empty history). The runner then answers that turn like a turn that raised (the error in the web UI's timeline, the usual failure reply on a messenger) and does not run it, so nothing is stored into a chat whose file did not load. One agent serves every chat of a worker, and the restore only touches what a snapshot carries, so without the clear a chat with nothing saved (a contact's first message, a new web chat, a file holding only sidebar documents) kept the previous chat's summary, decisions and goal, and the runner's next save stored them as that chat's own. Session files that already stored such a copy are repaired once by the start-up sweep (`vaf/core/at_rest_migration.py`, `repair_context_copies_once`), which the runner waits for before its first task and which never overlaps the other start-up rewrites of the chats (the claim of unscoped chats, the at-rest migration; `session.CHAT_REWRITE_LOCK`): every chat whose saved context state is identical to another chat's loses that entry, and nothing else.

**An agent already on the session does not re-read its file** - the in-memory history is authoritative, and `load_session_context` returns early. Two things override that: `force=True` (a rewind, an edit made out of band), and a note that a background lane appended to the file behind the agent. A thinking-mode question and its nudge, an automation result, and a message the router delivered on the user's messenger all write into a chat while the agent serving it may hold the transcript in memory; they do so through `SessionManager.append_background_message(session_id, content, kind=...)`, the one way a lane that is not the live turn appends to a session. It persists the message with its `kind`, and leaves the note (`note_transcript_changed`) that `load_session_context` consumes (`take_transcript_changed`) to rebuild from the file even when it is already on that session. Without it, the user answered a question the agent could see in its own chat file and not in its own context. The note is process-local: every background lane of the product runs inside the one server process. A second process on the same store (a terminal session next to the running app) reads the file once when it opens the session, as it always did.

### 3b. Session switch (Web UI)

When the user clicks a different session in the Web UI, the frontend sends `load_session` with the session id. The server loads the session from disk, sends `history_update` to the client, and enqueues a system command:

- **Command:** `__CMD__:LOAD_SESSION:{sid}`, queued by `enqueue_system_command` (`vaf/core/task_queue.py`) under `session_id="system"` with a mark only VAF sets. The runner runs a task as a command only when `is_system_command` sees all three (session, mark, prefix): the text alone is anyone's to write, and a contact's message reading `__CMD__:RELOAD_CONFIG` used to run as one.
- **Handler:** In `vaf/core/headless_runner.py`, `_handle_command()` handles `LOAD_SESSION` by parsing the session id from the command and calling `agent.load_session_context(sid)`.

As a result, the agent’s context (history + ContextManager) is switched to the selected session immediately, even if the user does not send a new message: the session's own saved context state, or an empty one when it has none (a chat just created with New chat), never the state of the chat open before. The next message in that session then runs with the correct session context already loaded.

`load_session_context` also re-points the **per-session persistence store** (`Agent._bind_session_persistence`): the agent's intent, plan, tasks, notes, and team state live in `~/.vaf/main/sessions/<folder>/`, one folder per session id (the id itself when it is a plain name, otherwise `_` plus 40 hex digits of its SHA-256; `MainPersistenceManager._safe_session_dir`), so one chat's working memory never leaks into another, and a chat has the same one whichever folder VAF was started in. When no session is known the store is `~/.vaf/main/folders/<hash of the start folder and the account>/`. An agent room's turn loads no session: the runner's turn binding starts a conversation of its own and binds its store under `~/.vaf/main/conversations/<room_id>.<peer_id>/` (`vaf/core/turn_binding.py`), apart from the chats' folder. See [CONTEXT_GLUE.md](CONTEXT_GLUE.md).

### 4. Agent → Frontend (Broadcasting Updates)

```python
# vaf/harness/web_interface.py
def _push_session_update(self, session_id: str, data: dict):
    if session_id:
        data['sessionId'] = session_id  # Tag message with session
    # ... broadcast via WebSocket
```

### 5. User isolation (multi-user)

- **Session list:** The sidebar is `SessionManager.list_ui(..., user_scope_id=...)` with the connection's `user_scope_id`, built on `list_conversations` and the owner rule `is_session_owner`. Users only see their own sessions; a session with no scope is the machine owner's and is listed for the machine owner only.
- **An empty chat, defined once.** `is_untouched(session)` in `vaf/core/session.py` answers "did anybody put anything in here": no message with role `user` or `assistant`, no stored `sidebar_documents`, no file in the chat's workspace folder. System and tool rows are scaffolding and do not count, which is what makes an abandoned chat collectable at all. Every surface that can remove a chat asks THIS: the husk sweep (`SessionManager.cleanup_empty`), the terminal app on leaving and on quitting, and the Web UI's delete and hide commands, which use it to decide whether they may skip the confirmation dialog. There used to be four separate versions of the question and they disagreed - most consequentially the browser's, which read a cached message count that nothing refreshes after a turn and so deleted a full conversation without asking. An assistant message counts on its own because automation results and proactive questions are delivered into chats nobody has answered yet; the older rule read those as husks and collected them.
- **Session-command ownership:** A single shared gate verifies ownership before the first side effect of every Web UI session command - chat (before subscribing), load, delete, rename, hide, and artifact edit. The session's `metadata.user_scope_id` must match the current user, or the connection must be admin (connection role `admin` or local-admin scope). A session with no recorded scope is treated as admin-only, and the session list agrees: it lists them for the machine owner only. On denial the server replies `Access denied` and keeps the connection open.
- **Default session:** When no session is selected, the fallback session ID is per-user (`web-default-<account key>`, made by `default_session_id` alone), not a single global `web-default`.
- **A first message with side context:** the first message into a fresh chat that carries side context (an editor document, a code viewer file, the browser context, the image viewer, a marked region, editor selections, sidebar documents) writes the chat file before its turn runs, and writes it with the connection's owner (`SessionManager.load_or_new`), so the account is not refused its own new chat while the turn waits in the queue, and a claim at boot does not take it.
- **New ids:** a non-admin can start a chat only under an id the server hands out (a minted `<colour><6 digits>` or their own default chat); any other id with no file yet is refused, so nobody claims a channel chat's id, another account's default chat or a variant of an existing id before its first message. An id that is not one plain file name is refused for everyone. Details in [USER_ISOLATION.md](../security/USER_ISOLATION.md).
- **Reading session CONTENT uses the strict rule, not the list rule.** `SessionManager.iter_owned_sessions()` / `list_owned()` require the caller's scope and the session's scope to both be non-empty and equal, so a no-scope session belongs to nobody and an admin is not widened. `SessionManager.search()` runs on that walker and takes a mandatory `user_scope_id`; it previously globbed the whole store unscoped, and its only caller is `vaf session search`, which now passes the machine owner's scope. Cross Chat Hint uses the same walker. Details in [USER_ISOLATION.md](../security/USER_ISOLATION.md).
- **A deleted chat takes its waiting drafts along.** `SessionManager.delete` and `delete_archived` discard what the chat wrote and still waits for the person's decision (a held mail, a parked messenger call with the kept copy of its file), after the record is gone and for the account the record names, on every surface (`outbound_hold.discard_chat_drafts`). A draft on its way is left alone, a record that cannot be read discards nothing, and no failure there keeps the chat. `archive` keeps the drafts; `vaf outbox list` lists them. A chat that is brought back does not get its discarded drafts back. The hourly cleanup of old thinking chats keeps a chat with an open draft (`has_waiting_drafts`), because nobody asked for that delete and a discard cannot be undone; a store it cannot read counts as holding one. A caller on an event loop passes `delete(..., later=...)`: the record is removed at once, and the step that discards the drafts is handed to it to run in a thread, so nothing can change the chat between the check and the removal. It discards what was written up to the removal; a new chat under the same id keeps its own drafts.
- **What counts as a still-existing chat:** the file is present in the sessions directory (deletion moves it out of there, see [Deleted chats](#deleted-chats); there is no paused state). There IS an archived state, and it is a MOVE rather than a flag: `SessionManager.archive` relocates the file to `<sessions>/archive/<scope>/` of the owner its record names, where an older chat of the same id stays beside it under a new id (`deleted_chats.give_way`; one that cannot be read refuses the move) (an administrator who archives another account's chat files it for that account; the start moves chats that were filed under the caller before), so an archived chat leaves every listing that globs the sessions directory while staying a fully readable session - which is what lets the memory lane retrieve from it (`iter_owned_sessions` reads the caller's own archive alongside the live chats). `list_archived` is the listing for it, and it re-checks the owner recorded inside each file, so isolation does not rest on the directory alone. `restore_archived` puts one back into the list. `delete_archived` moves it to the deleted chats and repeats that check before the move rather than trusting the path - a deleter that skipped it could remove what the listing refuses to show, `metadata.hidden_from_list` is not set, and - for surfaces that show chats - it is neither a channel session nor a thinking run (`list_ui`). Cross Chat Hint keeps channel sessions as sources but drops those whose endpoint belongs to a known contact.

### 6. Initial Session Bootstrap

On WebSocket connect, the backend sends a **user-filtered** `session_list` and immediately follows with
`history_update` for the first session in that list (or a newly created session for that user if the list is empty). The frontend should set
`currentSessionId` from that update so that `agent_message_update` is not filtered out.


```typescript
// web/app/page.tsx (conceptually - the real filter carries an exception list)
if (data.sessionId && activeSessionId && data.sessionId !== activeSessionId) {
    if (!crossSessionAllowed) {
        return;  // Reject messages for other sessions
    }
}
```

The `crossSessionAllowed` exception list (events that legitimately target other
sessions, plus terminal/bookkeeping events whose handlers scope themselves per
session) is documented in
[WEBUI_WEBSOCKET_FLOW.md](../web-ui/WEBUI_WEBSOCKET_FLOW.md) under *Session
Scoping Rules*.

---

## Session ID Sources

**The context variable is per-thread.** `set_current_session_id` writes a
ContextVar, and a value set on the main thread (boot) is invisible to
independently started threads - each begins with a fresh context. Every
thread that touches session-scoped state must stamp itself: a thread you OWN
declares once at start (`set_current_session_id`), a thread you only BORROW
for one read uses the `session_context(sid)` context manager - it restores
even the "never told" state, which save-and-restore from outside cannot
(told-None and never-told answer differently). The terminal app's bridge
stamps its worker lane permanently and its tasks poll and shutdown finalizer
scoped. The live failure this rule comes from:
tools executing on the un-stamped lane read `None`, working-memory writes
landed in the legacy GLOBAL store, and the plan gate - reading the empty
session store - bounced a fully-planned model until its loop-cap gave up.

| Location | Variable | Purpose |
|----------|----------|---------|
| Frontend State | `currentSessionId` | Currently selected session in UI |
| Frontend Ref | `currentSessionIdRef` | Stable reference for WebSocket callbacks |
| WebSocket Message | `data.sessionId` | Backend-specified session for each message |
| Connection Manager | `manager.get_session_for_connection()` | Per-WebSocket connection mapping |
| Agent Instance | `agent.current_session_id` | The chat the agent is on, set by `load_session_context` (which also declares it on the calling thread). Not `agent._session_id`: that is the process-tracking id this agent writes into `active_sessions.txt`, never a chat id |
| Session Manager | `current_session.id` | Active session being processed |

---

## Common Issues & Solutions

### Issue: WebUI Shows No Response

**Symptom:** TUI displays response, WebUI empty.

**Cause:** Session ID mismatch between frontend and backend.

**Fix:** Ensure frontend sends `sessionId` with every chat message.

---

### Issue: Messages Go to Wrong Session

**Symptom:** Response appears in different session than expected.

**Cause:** the agent was not moved onto the task's chat before its turn.

**Fix:** move the agent with `load_session_context`, which sets `current_session_id` and
declares the chat on the calling thread; the queue runner does it for every task through
`bind_turn`:
```python
agent.load_session_context(current_session.id)
```
Never write `agent._session_id`: it is the process-tracking id (`_register_session` draws a
fresh one), not a chat id, so writing a chat id there changes nothing.

---

### Issue: Telegram Uses Wrong User Context (stale data/date/email list)

**Symptom:** Web UI answers are current, but Telegram answers look stale (old date references, old inbox view, wrong user scope behavior).

**Cause:** The channel session file can contain legacy metadata from an older identity mapping. If this stale metadata is applied during session load, it can temporarily override the intended channel user mapping.

**Current Behavior / Fix:** In the headless queue path, channel task metadata is re-applied immediately after `load_session_context(...)`, so queued channel tasks keep the correct user identity. This prevents stale session metadata from overriding Telegram/WhatsApp/Discord task routing.

**Related behavior:** Channel sessions also use a bounded recent-history window for prompt construction, so stale long-tail chat entries are less likely to be reused instead of triggering fresh tool calls.

---

### Issue: Session Not Found

**Symptom:** Error loading session from storage.

**Cause:** A turn arrived for a chat that has no file yet: a contact's first message on a channel, or a fresh chat id whose empty file was swept before the first message.

**Behavior:** The runner creates the file at the end of the turn with the caller's username and scope (`new_session_for_task` in `vaf/core/headless_runner.py`):
```python
try:
    session = session_mgr.load(task.session_id)
except FileNotFoundError:
    session = new_session_for_task(task)
```

Before that, the web gate decides whether the id may be created at all: a non-admin only under an id the server hands out, and an id that cannot name a session file is refused for everyone (see Backend Processing). `load` answers such an id with `FileNotFoundError` and never looks outside the store.

---

## Session Names: the file is the source of truth

There is no auto-titling: every new session is named `Session YYYY-MM-DD
HH:MM` (`SessionManager.new`), and the only thing that changes a name is a
rename. The consistency contract across surfaces:

- **`SessionManager.rename(id, name)` writes the FILE and nothing else.** It
  reads with `load(restore_state=False, repoint=False)` and saves with
  `sync_state=False`, so renaming a session from a list can neither repoint
  what "current" means nor move another session's runtime state through the
  live state registry (a manager without a registry was safe here by
  accident; one with a registry - the terminal app binds one - was not). A
  caller that renames its own LIVE session updates its in-memory object
  itself.
- **Long-lived in-memory copies adopt the on-disk name before a full-object
  save.** The terminal app does this before its exit save; the headless
  runner repairs its copy on `__CMD__:RENAME_SESSION` (a branch it used to
  swallow silently); the interactive lanes carry the same repair. Without
  it, "last writer wins" resurrects the old name over a web rename.
- **`SessionManager.list_ui(limit, user_scope_id)` is the ONE surface list**:
  the account's rooms, then its conversations (`list_conversations`): no
  channel chats (`telegram_`/`whatsapp_`/`discord_` and the other prefixes
  of the channel registry, or a channel `source`), no thinking sessions,
  nothing hidden, and only chats the account owns under `is_session_owner`
  (a chat without an owner is the machine owner's). No scope is the machine
  owner. The web sidebar and the terminal app's panel both consume it, so the
  two lists cannot diverge again; `vaf run`'s and `vaf chat`'s session lists
  and the facade's `vaf.list_sessions` read `list_conversations` too.
  `vaf session list` stays the store listing (every stored session), beside
  export and delete by id. `vaf session deleted`, `restore` and `purge` know the machine
  owner's own deleted chats only.

The terminal app's create/rename/delete lives in the sessions panel (`n` /
`r` / `d`) and the `/session new` / `/session rename <name>` words; deleting
the live session is refused (switch first). A runtime session switch also
declares the new session on the lane's thread (the engine's
`load_session_context` does it) - boot always did, the switch once did not,
so session-scoped IPC reads answered for the previous session.

**Unscoped sessions are claimed at boot.** The list's old legacy rule
showed sessions WITHOUT a `user_scope_id` to every user (while the ownership
gate treats them as admin-only for actions) - so pre-scoping session names
leaked into other users' sidebars. `SessionManager.claim_unscoped(scope)`
stamps them with the machine owner's scope; both the terminal app's boot and
the web server's startup run it once, idempotently. The chat lists no longer
need it to stay correct: `list_conversations` gives an unscoped chat to the
machine owner only (`is_session_owner`), and the gate admits no non-admin
account to it. Unscoped chats are not only from before scoping. The lanes that
still save them on purpose all act for the machine owner: `vaf run`'s prompt
lane (`tui_mode` "modern": the terminal's own chat), `vaf prompt --save-session`, `vaf chat`,
a facade `vaf.Agent` built without `user_scope`, the result chat of an
automation task without an account, and `append_background_message` with
`create=True` and no scope. A lane that writes a chat for an account creates it
through `SessionManager.load_or_new(session_id, user_scope_id=...)` or
`new(user_scope_id=...)` with that owner named (`load_or_new` takes the owner
as a required keyword, loads an existing chat as it is, creates only when the
file is missing and raises for one it cannot read):
the web's first message into a fresh chat that carries side context, the
web's document panel (`set_sidebar_documents`) for a chat with no file yet, the
document tools, the messenger send tools, the router's outbound-first channel
chats, the runner's task chats and the prompt lane's task chats.
`tests/test_chat_creation_names_its_owner.py` scans `vaf/` and refuses a site
that builds a chat by name (`Session(...)`, or `Session.from_dict(...)` outside
the store) instead of going through those two, a `new` or `load_or_new` without
`user_scope_id`, and a new or loaded chat given another id; a construction
reached through `getattr` or `importlib` is its named boundary. The web's
report preview creates no chat at all: a report for a chat without a file is
shown live and not stored, and a chat it cannot read is left as it is. The
document panel refuses a chat it cannot read (`sidebar_documents_denied`)
before it converts anything and writes nothing, for the admin too, whom the
ownership gate lets through; it opens the chat again for the save and refuses
it then too if it became unreadable or another account took the id while the
documents were converted. The full-screen app stamps its owner when
it creates a chat; the web's chats that start without side context get theirs
from the runner, which writes one only into a chat that has none. So a claim
takes the machine owner's chats and no other account's. What the claim still
changes is the data: the strict readers (`iter_owned_sessions`, `list_owned`,
the Cross Chat Hint) see a chat only once it carries an owner, and plain
`list()`, which keeps its lenient rule for its other callers, stops showing it
to every account.

**The owner's chats under an earlier scope are claimed in the same pass**, live
and archived. Before the first account exists, the machine owner's scope is the
placeholder `LEGACY_LOCAL_ADMIN_SCOPE_ID`. The first account takes that scope
over, so its chats are never gone. An owner whose account has another scope (an
earlier version gave it a random one, or the database was lost) found them gone
from the list, though every file was there.
`config.former_owner_scopes()` names the earlier scopes: the placeholder, unless
it is the owner's own or an account ever got it, and the scopes recorded in
`local_admin_former`. `claimable_owner_scopes` leaves each of them out unless
the account directory answers, knows the owner and has no account with it, and no
deleted account had it (`ended_accounts.json`); the
web start asks once more when the database came up after it. One process claims
at a time (`owner_claim.lock` in the settings folder). The stored owner is
compared exactly; any other chat stays byte for byte as it is, and with settings
that cannot be read no chat is claimed at all. Only the owner field changes, in
one atomic write per chat, and the file keeps its time, so the list keeps its
order. The chat's folder is not moved, because its messages hold absolute paths
into it: `former_account_folder` finds it for `get_session_workspace_dir`, for
`get_session_attachments_dir`, for the coder and for the workflow engine. Named
boundary: the sandbox browser's copy of the workspace, the Data Explorer and the
clean-up of a workflow's scratch files look below the present scope's folder
only. The chats are the first step of the claim for everything the owner has under an earlier scope
([USER_ISOLATION.md](../security/USER_ISOLATION.md#what-the-owner-has-under-an-earlier-scope)).

The deleted chats are claimed in the same pass (`deleted_chats.claim`) and then lie among the owner's.

**A contact's chat keeps its id when the owner's name changes.** The ids of the WhatsApp and mail
chats contain the account's name. `chat_goes_on_in(present, earlier)` answers the chat under the
present id when there is one, else the one under an earlier id whose record names the machine owner,
else the present id. An earlier scope in the record counts only when `claimable_owner_scopes` answers it.
A chat of another account, also of a deleted one, or one that cannot be read, is never the answer.

**A chat file holds the chat its name says.** `load` and every listing refuse a
file whose `id` is missing or another one (`SessionIdMismatch`): a file copied or
renamed by hand was opened as the chat inside it, and saving it wrote into that
chat's file. It is left as it is and named in the log once. `vaf session export`
makes a copy to keep.

## Session Storage Format

One file per session, `~/.vaf/sessions/<session_id>.json`, holding the JSON
below. An id that is not a single plain file name is refused by every read and
write of the store (`check_session_id`), never rewritten. An older chat can also sit
in the legacy `<session_id>.json.gz`, whose name is 3 bytes longer; for an id of
248-250 bytes no such file can exist, so the session store's readers count that name
as absent (`existing_session_files`), and a missing chat of that length is created on
its first message like any other. A reader that opens one file stops at the plain one
and never looks at the gz name. The web server's delete and hide confirmation
(`_session_record_exists`) asks the same helper, so deleting a chat of that length that
is already gone asks nothing. **The file itself is encrypted at rest** (`VAFENC1:` ‖ 12-byte nonce ‖
AES-256-GCM, mode 0600), so `cat` shows ciphertext, not this structure - the
shape is what `SessionManager.load()` hands back after decrypting. Reading
tolerates both forms while the store is still mixed, so a plaintext file
written before encryption existed still opens and is re-written encrypted on
the next save; once the startup sweep has re-written everything and found
nothing plain left it sets `allow_plaintext_at_rest` to false, and from then
on a file without the header is refused as a downgrade. `file_encryption_enabled
= false` writes plaintext again and reopens that tolerance, because a store
that writes plaintext by choice has to be able to read it. Details, threat
model and the recovery path:
[ENCRYPTION_AT_REST.md](../security/ENCRYPTION_AT_REST.md).

```json
{
    "id": "green123456",
    "name": "Session 2026-01-27 05:30",
    "created_at": "2026-01-27T05:30:00.000Z",
    "updated_at": "2026-01-27T05:45:00.000Z",
    "model": "gpt-4o",
    "project_path": "/home/user/Documents/VAF_Projects/My Website",
    "messages": [
        {"role": "user", "content": "Hey", "timestamp": "..."},
        {"role": "assistant", "content": "Hello!", "timestamp": "..."}
    ],
    "runtime_state": {
        "last_project_path": "/home/user/Documents/VAF_Projects/My Website"
    }
}
```

Every listing of the store (`list`, `list_conversations`, `list_ui`,
`iter_owned_sessions`, `list_owned`, and with them `vaf.list_sessions`) skips an
entry it cannot stat or read: a dangling link, a damaged file, a file the key no
longer opens. It logs that entry once per process as a warning of the
`vaf.core.session` logger, by file name only, on one line (`_report_skipped_entry`).
The file itself is left as it is. The desktop app writes the warning to the tray's
debug log (`tray_debug_<date>.log`, see [DEBUGGING.md](../DEBUGGING.md), while
`debug_logs_enabled` is on, the default); a terminal command prints it on stderr. An
entry deleted between the listing and the read (another connection's delete, the
thinking GC) is skipped silently; "deleted" means `lstat` reports it missing, so an
entry that cannot even be inspected (no search permission on the folder, an I/O
error) still gets its warning. One bad entry therefore never empties a list or ends
a web connect; the other chats are listed, newest first, as before
(`_newest_first`). The archive listings (`list_archived`, `search_archived`) and the
GC sweep skip such an entry as well, without logging it.

### Per-turn persistence: tool calls & context summary

Besides plain `user`/`assistant` text, each turn also persists what the agent *did*, so it stays aware of its own tool calls and their errors across reloads:

- The `Message` model carries optional `tool_calls` (on assistant messages) and `tool_call_id` + `name` (on `role: "tool"` results). These are written to disk and restored on load, preserving valid `tool_use`/`tool_result` pairs (`load_session_context` keeps the linkage and no longer drops a tool-call assistant message just because its visible text is empty).
- After the turn-end squash (see [CONTEXT_MANAGEMENT.md](CONTEXT_MANAGEMENT.md) - *Per-Turn Intermediate-Step Squash*), the raw tool scaffolding is usually replaced by a single `role: "system"` summary that starts with `[Context: …]` and lists each tool's outcome (`OK`/`FAILED` + a short snippet). That summary is persisted and, unlike other operational system messages, is **kept** on reload (it is exempt from the system-message ignore filter). The runner finds the turn's steps after the turn's request in the agent's history (`turn_context_messages_since_last_user`); the compression inside a long turn keeps that request (CONTEXT_COMPRESSION_FLOW.md, 4.5), because without it a 37-round turn was saved with no steps at all. A failure while copying them is logged to the `headless` log, never swallowed.
- A turn that produced no answer (the backend failed, or loop protection stopped it) is stored for the transcript with `metadata.turn_failed` (`session.failed_turn_meta`, written from the agent's `last_turn` by every host that stores a turn: the queue runner's chat lane and its sub-agent result drain, the interactive CLI and the TUI, and `vaf run -p`). A turn that had answered before a later round failed is stored whole, as one message the way it was shown, with `metadata.turn_failure` holding the failure text in the form that copy holds it. The failure is the tail of the stream (the engine streams it last), so each host builds its copy and its metadata with `session.stored_turn_copy`: the answer and the failure go through the host's own cleanup apart and are joined by a blank line, and the cleaned failure is what is recorded, verbatim as the copy's tail by construction. A stream that does not end with its failure was changed after the engine's last chunk, and whether the cleanup kept failure text across the boundary cannot be told, so that copy is marked as a failed turn. The cleanups differ: the chat lane only drops redacted reasoning, collapses blank-line runs and trims; the drain also removes `<think>` blocks and leaked tool-call JSON; the interactive CLI and the TUI keep the reply as written and show only VAF's own file link as its path (`_reply_web_copy`). A copy that is the turn's return value (`vaf run -p`, or the chat lane when nothing streamed or the turn ended at a draft) records no failure: it is built with `session.returned_turn_copy`, which takes off a leading `[ASYNC_ACK]` or `[SYSTEM_LOG_ONLY]` (status for the host, never streamed) and stores a `[SYSTEM_LOG_ONLY]` notice with `metadata.turn_failed`. A loop-protection note is never streamed and is never recorded. A contact's answer that was written and then held back (a Stop, or the account lost its access, before it left: [FRONT_OFFICE.md](../agents/FRONT_OFFICE.md)) is stored whole with `metadata.not_sent` (`session.NOT_SENT_KEY`), and `model_text` leaves that message out. The web UI shows all of them like any message. Five readers ask `session.model_text` instead of reading the content (on the facade as `vaf.model_text`, beside `vaf.stored_turn_copy` and `Agent.last_turn`, for an application that keeps a transcript of its own): the replay in `load_session_context`, `Session.get_history()`, the chat compaction's transcript, the Cross Chat Hint scan and the Telegram and Discord message index (`channel_history._session_rows`, read by `contact_history`, the inbox and the find and read tools). It leaves a failed turn's text out and takes a recorded failure off an answer as its tail, `session.take_off_turn_failure`, the rule contact delivery uses too (and leaves the message out when nothing else is left, or when the content does not end with the recorded failure or holds it once more: an altered failure need carry no signature at all, and a failure as short as a `<think>` the answer holds too cannot be told from it), because `chat_step` never committed that text and no model may read it back as its own answer. An unmarked message from before the mark counts as failed when its text begins with the engine's `[Error] ` status, a provider's `[API Error from` sentinel, a loop-protection stop note or the `[SYSTEM_LOG_ONLY]` head, and an assistant message stored with a leading `[ASYNC_ACK]` before the head was taken off is read without it.

Example of a tool turn as stored:

```json
{"role": "user", "content": "Transcribe this video: https://…"},
{"role": "system", "content": "[Context: tools used this turn]\n- python_exec → FAILED: Object of type PosixPath is not JSON serializable\n- browser_agent → OK: no transcript/captions found"},
{"role": "assistant", "content": "No transcript available…"}
```

### Session Workspace (`project_path`)

`project_path` is the **stable workspace root** for a chat session. It is set automatically on the first `file_created` event for that session (in `vaf/harness/web_server.py`) and never overwritten afterward. This gives the session a permanent home directory even if the user creates multiple projects within the same chat.

Rules:
- Only set for paths inside `~/Documents/VAF_Projects/` - temporary files and one-off outputs are excluded.
- New projects are created per chat: `VAF_Projects/<uid[:8]>/<session_id>/<ProjectName>` (the session level applies whenever a session id is available). `<uid[:8]>` is the account's key and `<session_id>` the chat's folder name (`chat_folder_name`): the id itself when it is a plain name of up to 32 characters, otherwise its beginning and a hash, and for a chat stored before that rule the old cut name. See [USER_ISOLATION.md](../security/USER_ISOLATION.md).
- The system prompt names the chat's folder `VAF_Projects/<uid[:8]>/<session_id>/` from the first turn, even before it exists (`get_session_workspace_dir(..., planned=True)`, nothing is created), also on a messenger chat's first turn, whose session file is written only at the end of that turn (the caller's scope counts only while the chat has no record, `unsaved_scope_id`, and `write_file`'s workspace follows the same rule, so that turn's write lands in the named folder); the `[SESSION WORKSPACE]` note below appears only once the folder exists.
- `runtime_state["last_project_path"]` continues to track the **most recently created or edited** project and is updated on every `file_created` event - except for unsafe directories (home dir, `~/.vaf`, ...), which are never recorded or re-injected (`is_unsafe_project_dir` guard; legacy sessions holding such paths are corrected automatically on load).
- **Image attachments** uploaded in a chat are stored as files under `VAF_Projects/<uid[:8]>/<session_id>/attachments/` (`get_session_attachments_dir()`); `Message.metadata["images"]` holds only `{name, mime_type, path, base_description}`, not inline base64. The agent reads them by path (`analyze_image` / `read_file`); the Web UI serves them via `GET /api/file`. See the vision section in `docs/llm/API_INTEGRATION.md`.

At the start of each agent turn, `vaf/core/headless_runner.py` injects both values into the effective input:

```
[SESSION WORKSPACE] All files for this chat are stored in: /home/user/Documents/VAF_Projects/My Website
[ACTIVE PROJECT] Most recently created/edited: /home/user/Documents/VAF_Projects/My Website
To edit or modify: coding_agent(task="...", project_path="...")
```

Sessions created before this feature was introduced have `project_path = ""` and fall back to the older `[PROJECT CONTEXT]` injection format so backward compatibility is maintained.
```

---

## Debugging Session Issues

Enable debug logging:

```python
# vaf/harness/web_interface.py (line 208)
print(f"[WebUI] Update: {data.get('type')} (sess: {session_id})")
```

```typescript
// web/app/page.tsx (line 280)
console.log(`[FILTER] Rejecting ${data.type}: backend=${data.sessionId}, frontend=${activeSessionId}`);
```

---

## Key Files

| File | Responsibility |
|------|----------------|
| `vaf/core/session.py` | Session data model, SessionManager class |
| `vaf/harness/web_server.py` | WebSocket server, message routing |
| `vaf/harness/web_interface.py` | Agent → WebUI broadcast manager |
| `vaf/cli/cmd/run.py` | CLI loop, the terminal's own chat |
| `vaf/core/task_queue.py` | Queue policy, fairness, per-session in-flight guard |
| `web/app/page.tsx` | Frontend state, session filtering |

---

*Last updated: 2026-06-02*

## Deleted chats

`vaf/core/deleted_chats.py`. A chat a person deletes can be brought back for a while: by its owner, in
the archive window of the web page, with `vaf session restore`, or over the routes below.

- **The place.** `SessionManager.delete` and `delete_archived` move the chat's file to
  `<sessions>/trash/<account>/<entry>/<chat id>.json`. The entry is a folder named after the time
  (`20270101T120000000000Z-3fa9c1`), so nothing is rewritten and the file keeps the name every reader
  checks. After a stop the chat is in the list or among the deleted ones. No list, search, hint or
  memory lane reads that folder.
- **Whose.** The account folder comes from the owner in the record, never from who deleted the chat, and
  every function answers for one account alone. An administrator has no view of other accounts' deleted
  chats. A foreign and a missing entry get the same answer.
- **How long.** `deleted_chats_keep_days` (30; 0 keeps none; at most 365), set by an administrator. An
  entry past it is not offered any more, and the clean-up removes it. One function answers
  (`deleted_chats.keep_days`) for the list, the way back, every date, the settings page and the
  clean-up. It runs with the garbage collector at the
  service's start and every `gc_interval_hours`, with `gc_enabled` off too; the start of `vaf run` and
  of the terminal app; and a change of the setting at once.
- **Gone at once:** with `for_good`, with 0 days, a chat nobody put anything into, and what VAF cleans
  up by itself (old thinking runs, empty chats).
- **Bringing back** (`restore_deleted`, `restore_archived`) keeps the file, its time and so its place in
  the list, and never writes over a chat: it waits for a turn that is storing the same id. When another chat has the id by now, the chat gets a new one,
  keeps its name and its files, and a messenger's chat becomes an ordinary one. Its attachment index
  does not follow the new id. Its waiting drafts stay discarded and its working memory can have aged out.
- **For good** first renames the entry (`.gone`), which takes it off every list, and then removes the
  attachments, their index, the working memory, the copies the context kept from before the chat was
  shortened (`~/.vaf/context_archive`, those that name this chat and no other account) and last the chat.
  So a stop is only repeated, and so is a step the disk refused. Files the agent made stay, and so do
  what it memorised from the chat and existing backups; the dialogs say so. The attachments stay too,
  with a line in the log, when another stored chat uses the folder or one that cannot be read may use it,
  when VAF cannot say which folder is the account's, when the folder is a link, and in a folder several
  accounts have used.
- **A turn that runs while its chat is deleted or archived** stores nothing (`deleted_after`, asked by the
  runner before its save). What the person wrote, running or waiting, is stored first and goes with the
  chat with its pictures, also when the chat has no file yet, and such a chat is never an empty one.
  Only the owner's messages are. A message sent afterwards starts a new chat under the id, and the old
  answer does not get into it, whoever wrote a file there meanwhile. A copy deleted from the archive stops nothing: a chat of
  that id in the list is another one.
- **One at a time.** A chat leaves the list and comes back only while none of its turns is being saved
  (the chat's own lock, taken first), and whatever moves a deleted chat holds the lock `trash/.lock`, in
  every process. Who cannot have each within two seconds (0.2 for the message `delete_session`, which is
  handled on the server's event loop; ten for removing what already is among the deleted ones) changes
  nothing, also not in the chat's file, and says so: `ChatNotRemoved`
  or `DeletedChatError` in the code, `code: "busy"` over the message, 409 over the routes, exit code 1 in
  the terminal. The same request can work in a moment.

**Nothing goes for good because something could not be read.**

| What | What happens |
|---|---|
| The settings cannot be read, or the value is no whole number from 0 up | chats are kept and the clean-up removes nothing |
| A chat cannot be read when it is deleted | it is kept under `trash/_unreadable`, no day is promised, and it moves to its owner's deleted chats once it can be read. Until then it is on nobody's list: an administrator sees their number beside the setting and can remove them (`vaf session purge --unreadable`), and deleting an account names them under what is left |
| An expired chat cannot be read | it stays until it can be, or until its owner removes it; only 0 days empties everything |
| The disk refuses one entry | it is left out, with a line in the log, and the others go; the next clean-up tries it again |
| The settings say a shorter time than an administrator saved last (a broken file is written anew with the defaults) | everything goes by the longer time, and the settings page shows it, until an administrator saves one; the number that is in the file already counts too. A shorter number written into the file by hand counts only then as well |
| VAF has no key to read with | the chats that name nobody cannot be removed either, because they may be readable again with it |
| The clock jumped by more than a week ahead or an hour back, or nothing says what it was | the clean-up waits until the clock has run on for a day |
| The clock was in the past when the chat was deleted | the entry gets the time of the last clean-up, not the past one |
| The database does not answer | the chat goes, and the index of its attachments expires by itself |

Routes, each for the signed-in account: `GET /api/archive/deleted` (`keep_days`, `chats` with `entry`,
`name`, `deleted_at`, `until`, `message_count`, `readable`), `POST /api/archive/deleted/{entry}/restore`
and `POST /api/archive/chats/{id}/restore` (`restored`: the id in the list; 409 with the reason when the
chat is there and cannot come back now; ask for `get_sessions` afterwards), `DELETE
/api/archive/deleted/{entry}` and `DELETE /api/archive/deleted` (`removed`), and `DELETE
/api/archive/chats/{id}` with `for_good=true` for no way back (`recoverable_until` in the answer). For
administrators `GET /api/archive/deleted/preview?days=N` says how many deleted chats of the whole
installation would go (`count`), and `GET` and `DELETE /api/archive/unreadable` give the number of those
nobody can read and remove them (`count`, `removed`), without names, ids or owners.

Named boundaries: what one process deleted for good or archived is known to that process only, so a turn in
another one can store its chat again. The chat's own lock holds inside one process as well: a chat a
terminal brings back in the moment in which the service stores a first message under its id can be lost. What had to stay is named in the log alone, because the removal ends
after the answer. An unreadable chat that goes leaves its attachments, which nobody can tell apart. Backups
are not changed. The facade cannot delete a chat, so it
cannot bring one back either.
