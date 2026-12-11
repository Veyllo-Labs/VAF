# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
import asyncio
import contextlib
import json
import logging
import os
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

# Throttle log pushes to WebUI so typing and UI stay responsive (max ~3 log updates/sec)
LOG_PUSH_THROTTLE_SEC = 0.35

# Session-scoped events that must ALSO reach the session's owner when no
# connection is subscribed to the session any more. The live stream of a chat
# is display isolation and stays per subscription; the event that says "this
# chat's turn is over" is bookkeeping the owner's other views need - the sidebar
# unread mark and the per-chat loader state - and a person who switched chats
# mid-turn has, by definition, no subscription left to receive it on.
TERMINAL_SESSION_EVENTS = frozenset({"message_complete"})
from fastapi import WebSocket
from vaf.core.platform import Platform
from vaf.core.log_helper import append_domain_log
from vaf.core.outage import OutageMemory
from vaf import add_event_listener, own_links_as_labels
from pathlib import Path

import queue
from datetime import datetime as _dt
from concurrent.futures import ThreadPoolExecutor as _ThreadPoolExecutor


# Fire-and-forget pool for bridging sub-agent events (browser frames/steps) from a sub-agent
# subprocess to the main VAF process over HTTP, without blocking the caller's event loop.
_BRIDGE_POOL = _ThreadPoolExecutor(max_workers=2, thread_name_prefix="subagent-bridge")


def _shown(content: Any) -> Any:
    """An assistant's text as the browser shows it: VAF's own file link (`file_link`, which
    the coder and the workflow engine write and a model repeats) as the path it opens, every
    other character as written (`own_links_as_labels`). A plain path, not a web link: the
    link's shape does not prove VAF wrote it, the main one names a folder, and the files the
    coder writes arrive as download chips. Anything but a string (None, a list) passes
    unchanged, never coerced to text."""
    return own_links_as_labels(content) if isinstance(content, str) else content


def _chat_text(content: Any, session_id: Optional[str], role: str = "assistant") -> Any:
    """A chat message's text as every tab of the chat (and a room's watchers) gets it: the
    chat's credentials hidden (`forget_secrets.hide`: a value the agent stored as its name,
    a value the person typed in a credential phrase as `[redacted]`), and an assistant's text
    `_shown`. The one reading of the three frames that carry a reply: `agent_message_update`,
    `agent_message_append` and `message_complete` (which Auto-TTS speaks)."""
    from vaf.core.forget_secrets import hide
    content = hide(content, session_id)
    return _shown(content) if role == "assistant" else content


def _current_turn_id() -> Optional[str]:
    """The turn this emit belongs to, or None. Never raises, never hard-imports.

    Every event that describes what a turn produced carries this, so the UI can
    bind a file to the answer it came with instead of to whatever answer
    happens to be newest when the event arrives.
    """
    try:
        from vaf.core.subagent_ipc import get_current_turn_id
        return get_current_turn_id()
    except Exception:
        return None


def _current_tool_call_id() -> Optional[str]:
    """The tool call (step of the turn) this emit belongs to, or None. Never raises."""
    try:
        from vaf.core.subagent_ipc import get_current_tool_call_id
        return get_current_tool_call_id()
    except Exception:
        return None


# Why a created file exists, when it is not a result for the person. One value:
# "check", a picture a tool took to check its own work (render_check, sandbox_preview);
# the chat shows it inside its step instead of as an attachment. A closed set, so an
# unknown value is dropped and its file stays an ordinary attachment, never hidden.
FILE_PURPOSES = frozenset({"check"})


def _post_to_parent(data: dict) -> None:
    """POST one event to the main process's /api/subagent/stream (used from sub-agent subprocesses,
    which have no local WebSocket clients of their own)."""
    try:
        import requests as _req
        from vaf.core.config import Config
        port = 8005 if Config.get("local_network_tls_enabled", False) else 8001
        _req.post(f"http://127.0.0.1:{port}/api/subagent/stream", json=data, timeout=1.5)
    except Exception:
        pass


def _in_subagent_subprocess() -> bool:
    return os.environ.get("VAF_IN_SUBAGENT_TERMINAL", "").strip() in ("1", "true", "yes")


def _diag_log(msg: str) -> None:
    """Write one timestamped line to queue log (always enabled, not gated by debug_logs_enabled).
    Uses the same queue log as headless_runner so all events are in one chronological stream."""
    try:
        from vaf.core.log_helper import get_dated_log_path
        with open(get_dated_log_path("queue", "log"), "a", encoding="utf-8") as f:
            f.write(f"{_dt.now().isoformat()} {msg}\n")
    except Exception:
        pass


def _resolve_log_dir():
    """The shared resolver - this used to be a divergent copy.

    Its own candidate list had no source-checkout guard, so on a wheel
    install it created a logs/ directory inside site-packages.
    """
    from vaf.core.log_helper import get_app_log_dir
    return get_app_log_dir()


class WebInterfaceManager:
    """
    Manages WebSocket connections with session-scoped broadcasting.
    
    Each connection can subscribe to a specific session, and updates are only
    sent to connections subscribed to the relevant session. This prevents
    cross-contamination between chat windows.
    """
    _instance = None
    
    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(WebInterfaceManager, cls).__new__(cls)
            cls._instance.initialized = False
        return cls._instance
    
    def __init__(self):
        if self.initialized:
            return
        self.active_connections: List[WebSocket] = []
        self.connection_sessions: Dict[WebSocket, str] = {}  # ws -> session_id
        self.connection_users: Dict[WebSocket, str] = {}  # ws -> user_id (for RAG scope)
        self.connection_usernames: Dict[WebSocket, str] = {}  # ws -> username (for User identity block)
        self.connection_roles: Dict[WebSocket, str] = {}  # ws -> role (admin, user, guest)
        # ws -> hash of the access token the socket was opened with, so the end of exactly that
        # session (a logout) closes exactly its sockets (vaf/auth/sessions.py).
        self.connection_tokens: Dict[WebSocket, str] = {}
        self.agent_instance = None
        self.tools_cache: List[Dict[str, str]] = []
        # Queue for incoming chat messages from Web UI -> Main Loop
        self.input_queue = queue.Queue()
        self.log_dir = _resolve_log_dir()
        
        self.latest_state = {
            "status": "idle", # idle, thinking, tool_use
            "last_message": None,
            "logs": [],
            "tasks": [],
            "system_metrics": {}
        }
        self.last_stats = None
        self.initialized = True
        self.agent_instance = None  # Reference to the active Agent
        self._server_loop = None
        self._last_log_push_time = 0.0
        # An account whose access was taken away loses its open sockets: they carry the role
        # and identity of the token they were opened with (vaf.core.revocation).
        try:
            from vaf import add_revocation_listener
            add_revocation_listener(self._on_account_revoked)
        except Exception:
            pass
        # Open confirmations, one per session: session_id -> {"gate_id", "event", "decision",
        # "payload"}. The payload is the gate_required event, kept to show the dialog again to
        # a tab that loads the chat later.
        self._pending_gates: Dict[str, Dict] = {}
        self._gate_lock = threading.RLock()
        # What each chat is doing right now, for a browser that comes back to it: every
        # session-scoped event is recorded where it is delivered (vaf/core/live_view.py).
        # The record is stamped with the chat's owner when it is created, and a forgotten
        # credential is replaced in it like in every other place the chat is kept.
        from vaf.core.live_view import LiveViewLedger
        self.live_view = LiveViewLedger(owner_of=self._session_owner_scope)
        try:
            from vaf.core.forget_secrets import add_listener as _add_forget_listener
            _add_forget_listener(self._forget_in_live_view)
        except Exception:
            pass

    def open_gate(self, session_id: str, payload: Optional[dict] = None) -> str:
        """Open the confirmation a session is about to be asked, and return its id.

        Called BEFORE the dialog is pushed: an answer that arrives before the agent starts
        waiting is kept, not lost (it used to be dropped, and the turn waited its five
        minutes for an answer that had already been given)."""
        payload = dict(payload or {})
        gate_id = str(payload.get("gate_id") or "") or uuid.uuid4().hex
        payload.update(gate_id=gate_id, sessionId=session_id)
        with self._gate_lock:
            self._pending_gates[session_id] = {"gate_id": gate_id, "event": threading.Event(),
                                               "decision": [None], "payload": payload,
                                               "answered": False}
        return gate_id

    def wait_gate(self, session_id: str, gate_id: Optional[str] = None, *,
                  should_cancel=None, timeout: float = 300.0) -> str:
        """Wait for the answer to this session's open confirmation (opened here if nobody
        opened it). In half-second slices: ``should_cancel()`` (Stop, a revoked account) and
        the deadline answer "cancel" at once instead of at the end of the wait."""
        with self._gate_lock:
            gate = self._pending_gates.get(session_id)
            if gate is None or (gate_id and gate["gate_id"] != gate_id):
                self.open_gate(session_id, {"gate_id": gate_id} if gate_id else None)
                gate = self._pending_gates[session_id]
        deadline = time.monotonic() + max(1.0, float(timeout))
        while not gate["event"].wait(timeout=0.5):
            try:
                cancel = bool(should_cancel()) if should_cancel is not None else False
            except Exception:
                cancel = False
            if cancel or time.monotonic() >= deadline:
                # Whoever answered first wins: a click that raced the cancel is the answer.
                self.resolve_gate(session_id, "cancel", gate_id=gate["gate_id"])
                break
        with self._gate_lock:
            if self._pending_gates.get(session_id) is gate:
                self._pending_gates.pop(session_id, None)
        return gate["decision"][0] or "cancel"

    def resolve_gate(self, session_id: str, decision: str, gate_id: Optional[str] = None) -> bool:
        """Answer this session's open confirmation (one of ``vaf.core.trust.Decision``). True
        when it was open. With ``gate_id`` only THAT question is answered: an answer from a
        dialog that is no longer open - another tab answered, Stop, a later question - changes
        nothing. Every tab of the session is told, so each closes its dialog."""
        with self._gate_lock:
            gate = self._pending_gates.get(session_id)
            if (gate is None or gate["answered"]
                    or (gate_id is not None and gate["gate_id"] != gate_id)):
                return False
            # Kept until the waiter takes it: an answer faster than the wait is still there.
            gate["answered"] = True
            gate["decision"][0] = decision
        gate["event"].set()
        if self._get_dispatch_loop() is not None:
            try:
                self._push_session_update(session_id, {"type": "gate_decision",
                                                       "gate_id": gate["gate_id"],
                                                       "tool": gate["payload"].get("tool"),
                                                       "decision": decision})
            except Exception:
                pass
        return True

    def pending_gate(self, session_id: str) -> Optional[dict]:
        """The open confirmation of this session as its gate_required event, or None - for a
        tab that loads the chat after the dialog was pushed."""
        with self._gate_lock:
            gate = self._pending_gates.get(session_id)
            return dict(gate["payload"]) if gate and not gate["answered"] else None

    def cancel_gate(self, session_id: str) -> bool:
        """Answer a waiting confirmation of this session with "cancel" (Stop, a revoked
        account). True when one was waiting."""
        return self.resolve_gate(session_id, "cancel")

    def register_agent(self, agent):
        """Register the active agent instance to allow control from Web UI."""
        self.agent_instance = agent
        try:
            from vaf.core.tool_contract import tool_list_entry
            if agent and hasattr(agent, "tools"):
                self.tools_cache = [tool_list_entry(name, tool)
                                    for name, tool in agent.tools.items()]
                self.push_update({"type": "tools_list", "tools": self.tools_cache})
        except Exception:
            pass

    # ═══════════════════════════════════════════════════════════════════════════
    # CONNECTION MANAGEMENT (Session-Scoped)
    # ═══════════════════════════════════════════════════════════════════════════

    async def connect(self, websocket: WebSocket, hello: Optional[dict] = None):
        """Accept a new WebSocket connection.

        `hello` is sent right after the accept, before the connection joins any broadcast and
        before the initial state: the one frame a client can rely on being the first."""
        await websocket.accept()
        if hello:
            await websocket.send_text(json.dumps(hello))
        # Self-heal after restarts/reloads: always bind to the currently running
        # WebSocket event loop so thread-safe pushes use a live loop.
        try:
            current_loop = asyncio.get_running_loop()
            if (
                self._server_loop is None
                or self._server_loop.is_closed()
                or (not self._server_loop.is_running())
                or (self._server_loop is not current_loop)
            ):
                self.set_server_loop(current_loop)
        except Exception:
            pass
        self.active_connections.append(websocket)
        # Send initial state
        await websocket.send_text(json.dumps({
            "type": "state_full",
            "data": self.latest_state
        }))

    def disconnect(self, websocket: WebSocket):
        """Remove a WebSocket connection and its session subscription."""
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
        if websocket in self.connection_sessions:
            del self.connection_sessions[websocket]
        if websocket in self.connection_users:
            del self.connection_users[websocket]
        if websocket in self.connection_usernames:
            del self.connection_usernames[websocket]
        if websocket in self.connection_roles:
            del self.connection_roles[websocket]
        self.connection_tokens.pop(websocket, None)

    def set_connection_token(self, websocket: WebSocket, token_hash: str) -> None:
        """Remember which access token (its hash) opened this socket."""
        if token_hash:
            self.connection_tokens[websocket] = token_hash

    async def close_scope_connections(self, user_scope_id: str) -> int:
        """Close every socket of one account. Returns how many were closed."""
        key = str(user_scope_id or "").strip()
        targets = [ws for ws, scope in list(self.connection_users.items())
                   if key and str(scope or "").strip() == key]
        for ws in targets:
            try:
                await ws.close(code=4001, reason="Account access changed")
            except Exception:
                pass
            self.disconnect(ws)
        return len(targets)

    async def close_token_connections(self, token_hash: str) -> int:
        """Close every socket opened with one access token. Returns how many were closed."""
        targets = [ws for ws, opened_with in list(self.connection_tokens.items())
                   if token_hash and opened_with == token_hash]
        for ws in targets:
            try:
                await ws.close(code=4001, reason="Signed out")
            except Exception:
                pass
            self.disconnect(ws)
        return len(targets)

    def close_session_connections(self, token_hash: str) -> None:
        """`close_token_connections` from any thread, handed to the server's loop and not
        waited for: a logout ends one session, and the sockets it opened end with it."""
        loop = self._server_loop
        if loop is None or loop.is_closed() or not loop.is_running():
            return
        try:
            asyncio.run_coroutine_threadsafe(self.close_token_connections(token_hash), loop)
        except Exception:
            pass

    def close_account_connections(self, user_scope_id: str) -> None:
        """Close every socket of one account, from any thread: the close is handed to the
        server's loop and not waited for. For an account whose sessions ended (a password
        change, an admin's reset) or whose access was taken away: an open socket keeps the
        identity and role it was opened with."""
        loop = self._server_loop
        if loop is None or loop.is_closed() or not loop.is_running():
            return
        try:
            asyncio.run_coroutine_threadsafe(self.close_scope_connections(user_scope_id), loop)
        except Exception:
            pass

    def _on_account_revoked(self, user_scope_id: str) -> None:
        """Revocation listener; runs on whatever thread revoked."""
        self.close_account_connections(user_scope_id)

    def set_connection_user(self, websocket: WebSocket, user_id: str, username: Optional[str] = None, role: Optional[str] = None) -> None:
        """Store user id (and optionally username/role) for this connection (e.g. for RAG scope and User identity block)."""
        self.connection_users[websocket] = user_id
        if username is not None:
            self.connection_usernames[websocket] = username
        if role is not None:
            self.connection_roles[websocket] = role

    def get_connection_user(self, websocket: WebSocket) -> Optional[str]:
        """Get user id for this connection, or None."""
        return self.connection_users.get(websocket)

    def get_connection_username(self, websocket: WebSocket) -> Optional[str]:
        """Get username for this connection, or None."""
        return self.connection_usernames.get(websocket)
        
    def get_connection_user_role(self, websocket: WebSocket) -> Optional[str]:
        """Get user role for this connection, or None."""
        return self.connection_roles.get(websocket)

    def connection_is_admin(self, websocket: WebSocket) -> bool:
        """Whether this connection has admin rights: `is_admin_identity` over the role and the
        scope it was authenticated with, the question `caller_is_admin` answers for an HTTP
        request. NAMED BOUNDARY: the WebSocket handlers in web_server.py still spell this out by
        hand (27 sites when this was added, each `is_admin_identity(role, scope)` over the two
        getters above) - equivalent, and moving them is a mechanical change of its own. A new
        gate asks here rather than adding a 28th copy."""
        from vaf.core.config import is_admin_identity
        return is_admin_identity(self.get_connection_user_role(websocket),
                                 self.get_connection_user(websocket))

    def subscribe_to_session(self, websocket: WebSocket, session_id: str):
        """
        Subscribe a connection to receive updates for a specific session.
        
        This is called when a client loads or creates a session.
        """
        self.connection_sessions[websocket] = session_id

    def get_session_for_connection(self, websocket: WebSocket) -> Optional[str]:
        """Get the session ID a connection is subscribed to."""
        return self.connection_sessions.get(websocket)

    # ═══════════════════════════════════════════════════════════════════════════
    # BROADCASTING (Session-Scoped)
    # ═══════════════════════════════════════════════════════════════════════════

    async def broadcast(self, message: dict):
        """Broadcast a message to all connected clients (global)."""
        disconnected = []
        for connection in self.active_connections:
            try:
                await connection.send_text(json.dumps(message))
            except Exception:
                disconnected.append(connection)
        
        for conn in disconnected:
            self.disconnect(conn)

    async def broadcast_to_session(self, session_id: str, message: dict):
        """
        Broadcast a message only to clients subscribed to a specific session.
        """
        if not session_id:
            return await self.broadcast(message)

        message['sessionId'] = session_id  # Ensure sessionId is always present
        # Recorded BEFORE it is sent, on the loop that also builds the replay: a live frame
        # a viewer already got is then always contained in a replay sent after it.
        self.record_live(session_id, message)

        sent_count = 0
        disconnected = []
        for connection in self.active_connections:
            conn_session = self.connection_sessions.get(connection)
            # Send ONLY if connection is explicitly subscribed to this session.
            # This ensures privacy and prevents "message leakage" to new connections.
            if conn_session == session_id:
                try:
                    await connection.send_text(json.dumps(message))
                    sent_count += 1
                except Exception as send_err:
                    disconnected.append(connection)
                    # Log send failures so we can diagnose proxy relay issues
                    _diag_log(f"[SEND_FAIL] broadcast_to_session({session_id}) type={message.get('type')} err={send_err}")

        for conn in disconnected:
            self.disconnect(conn)

        # Diagnostic: log every broadcast attempt for key event types (always written, not gated by debug flag)
        msg_type = message.get('type', '')
        if msg_type in ('agent_message_update', 'tool_update', 'history_update', 'status_update',
                        'workflow_start', 'workflow_update', 'workflow_output_stream', 'workflow_done'):
            try:
                cur_loop = asyncio.get_running_loop()
                loop_id = id(cur_loop)
            except RuntimeError:
                loop_id = 'NO_LOOP'
            _diag_log(
                f"[BROADCAST] session={session_id} type={msg_type} "
                f"sent={sent_count} active={len(self.active_connections)} "
                f"subs={list(self.connection_sessions.values())} disconnected={len(disconnected)} "
                f"loop={loop_id}"
            )

    async def broadcast_to_session_and_owner(self, session_id: str,
                                             owner_scope: Optional[str],
                                             message: dict):
        """Deliver one event to the session's subscribers AND to every other
        connection of the session's owner, each connection at most once.

        The subscriber half is `broadcast_to_session` unchanged (an admin
        watching another account's chat is a subscriber and keeps receiving).
        The owner half is what a terminal event needs: the browser that
        switched away from this chat mid-turn is subscribed elsewhere, so the
        subscriber lane alone can never tell it the turn ended - measured live:
        the completion of a backgrounded chat reached nobody, and the sidebar
        never marked it unread. No owner (unprovable ownership) means the
        subscriber lane alone, never a wider one.
        """
        if not session_id:
            return await self.broadcast(message)
        message['sessionId'] = session_id
        self.record_live(session_id, message)
        owner = str(owner_scope).strip() if owner_scope else ""
        disconnected = []
        for connection in self.active_connections:
            subscribed = self.connection_sessions.get(connection) == session_id
            conn_user = self.connection_users.get(connection)
            is_owner = bool(owner) and conn_user is not None and str(conn_user).strip() == owner
            if not (subscribed or is_owner):
                continue
            try:
                await connection.send_text(json.dumps(message))
            except Exception as send_err:
                disconnected.append(connection)
                _diag_log(f"[SEND_FAIL] broadcast_to_session_and_owner({session_id}) "
                          f"type={message.get('type')} err={send_err}")
        for conn in disconnected:
            self.disconnect(conn)

    def record_live(self, session_id: Optional[str], message: dict) -> None:
        """Record one event of a chat for its replay (`live_view`). Never raises: the record
        is a view aid, and a failure in it must not cost the live event its delivery."""
        try:
            self.live_view.record(session_id, message)
        except Exception as exc:
            _diag_log(f"[LIVE_VIEW] record failed type={message.get('type')} err={exc}")

    def _forget_in_live_view(self, env=None, session_id=None, transcript_scrubbed=False, **_):
        """forget_secrets listener: the chat's live record is one more place the chat is kept.
        Called with the values when the agent stores a credential mid-turn, and with
        `transcript_scrubbed` after a save replaced them (then the chat's remembered values)."""
        if not session_id:
            return
        if not env:
            from vaf.core.forget_secrets import session_env
            env = session_env(session_id)
        self.live_view.scrub(session_id, env or {})

    def turn_left_queue(self, session_id: Optional[str], turn_id: Optional[str]) -> None:
        """The runner is done with this turn (right before `task_done`): its live record goes,
        because the stored transcript has it now. Never raises."""
        try:
            self.live_view.turn_left_queue(session_id, turn_id)
        except Exception as exc:
            _diag_log(f"[LIVE_VIEW] turn_left_queue failed err={exc}")

    def session_event_coroutine(self, session_id: str, data: dict):
        """The coroutine that delivers one session-scoped event.

        ONE decision for both producers of the session lane - the in-process
        push and the HTTP fallback endpoint: a type in TERMINAL_SESSION_EVENTS
        reaches the owner as well (`broadcast_to_session_and_owner`), every
        other type stays per subscription (`broadcast_to_session`).
        """
        if data.get('type') in TERMINAL_SESSION_EVENTS:
            return self.broadcast_to_session_and_owner(
                session_id, self._session_owner_scope(str(session_id)), data)
        return self.broadcast_to_session(session_id, data)

    async def broadcast_to_user(self, user_id: str, message: dict):
        """
        Broadcast a message only to clients authenticated as a specific user.
        """
        if not user_id:
            return
            
        disconnected = []
        target_id = str(user_id).strip()
        for connection in self.active_connections:
            conn_user = self.connection_users.get(connection)
            if conn_user and str(conn_user).strip() == target_id:
                try:
                    await connection.send_text(json.dumps(message))
                except Exception:
                    disconnected.append(connection)
        
        for conn in disconnected:
            self.disconnect(conn)

    # ═══════════════════════════════════════════════════════════════════════════
    # PUBLIC API (for Agent/TUI to call)
    # ═══════════════════════════════════════════════════════════════════════════

    def update_status(self, status: str, session_id: str = None):
        """Update agent status (idle, thinking, etc)."""
        self.latest_state["status"] = status
        self._push_session_update(session_id, {"type": "status_update", "status": status})

    def log(self, message: str, level: str = "info", source: str = "system", session_id: str = None):
        """
        Add a log entry. Pushes to WebUI are throttled so the UI does not lag when many logs are emitted.
        If session_id is provided, the log is only sent to clients viewing that session.
        """
        log_entry = {
            "timestamp": __import__("datetime").datetime.now().isoformat(),
            "message": message,
            "level": level,
            "source": source
        }
        self.latest_state["logs"].append(log_entry)
        if len(self.latest_state["logs"]) > 1000:
            self.latest_state["logs"].pop(0)

        now = time.time()
        if now - self._last_log_push_time >= LOG_PUSH_THROTTLE_SEC:
            self._last_log_push_time = now
            self._push_session_update(session_id, {"type": "new_log", "entry": log_entry})

    def set_tasks(self, tasks: List[Dict], session_id: str = None):
        """Update the list of active/pending tasks."""
        self.latest_state["tasks"] = tasks
        self._push_session_update(session_id, {"type": "tasks_update", "tasks": tasks})
        
    def emit_agent_message(self, role: str, content: str, session_id: str = None,
                           round: Optional[int] = None, answer: Optional[bool] = None):
        """Emit a message update. Content is the FULL message so far; an assistant's
        content is shown with VAF's own file link as the path it opens (`_shown`).

        `round`: the generation round of the turn this text belongs to (`round_start`); the
        content is then that round's text alone, and the browser keeps one bubble per round
        in the order the rounds ran. `answer`: whether that round passed the final-answer
        path, known only once the turn is over. Both are left out of the payload when not
        given, so the lanes that stream one bubble per turn send what they always sent.

        The chat's credentials are hidden in the content (`forget_secrets.hide`): a value the
        agent stored as its name, a value the person typed in a credential phrase as
        `[redacted]`. Both are known before the turn's first token, so nothing already shown
        changes; a value stored mid-turn is replaced in place, as the end-of-turn reload does."""
        payload = {
            "type": "agent_message_update",
            "role": role,
            "content": _chat_text(content, session_id, role),
            "turnId": _current_turn_id(),
        }
        if round is not None:
            payload["round"] = int(round)
        if answer is not None:
            payload["answer"] = bool(answer)
        self._push_session_update(session_id, payload)

    def emit_agent_message_append(self, content: str, session_id: str = None, role: str = "assistant", kind: str = None):
        """Emit a COMPLETE, standalone message that must be appended as its own new
        bubble — never merged/streamed in-place.

        Used for proactive messages (e.g. automation results) where there is no live
        agent turn to attach to. The streaming `agent_message_update` path would
        otherwise overwrite the last assistant bubble or drop the text entirely.

        `kind` tags the message as system activity (e.g. "timer", "thinking", "nudge",
        "automation"). It decides the look, and it is also what makes the standalone
        property survive into the TRANSCRIPT: the web UI groups a turn's assistant
        messages into one actions timeline, and a proactive message it cannot recognise
        lands inside the preceding turn and takes over its answer bubble. So every
        proactive lane passes one, and persists it on the stored message; that pairing is
        pinned in tests/test_proactive_bubbles_stand_alone.py.

        An assistant message is shown with VAF's own file link as its path (`_shown`); a
        wake (`role="user"`) keeps its text.
        """
        payload = {
            "type": "agent_message_append",
            "role": role,
            "content": _chat_text(content, session_id, role),
            "turnId": _current_turn_id(),
        }
        if kind:
            payload["kind"] = kind
        self._push_session_update(session_id, payload)

    def emit_clear_last_assistant(self, session_id: str = None, round: Optional[int] = None):
        """Ask the Web UI to remove the last assistant message (e.g. before empty-response retry).

        With `round`, only that generation round's bubble of the current turn is removed, and
        nothing when it has none: an earlier round's bubble is text the user already read."""
        payload = {"type": "clear_last_assistant"}
        if round is not None:
            payload["round"] = int(round)
        self._push_session_update(session_id, payload)

    def emit_message_complete(self, content: str, session_id: str = None):
        """Emit when a message is fully complete (for Auto-TTS trigger). The content is
        shown with VAF's own file link as its path and the chat's credentials hidden
        (`_chat_text`)."""
        self._push_session_update(session_id, {
            "type": "message_complete",
            "content": _chat_text(content, session_id),
            "turnId": _current_turn_id(),
        })

    def emit_tool_update(self, event_type: str, tool_name: str, tool_id: str, data: str = None,
                         session_id: str = None, aborted: Optional[str] = None):
        """
        Emit a tool execution update.
        event_type: 'start', 'end', 'error'
        data: arguments (for start) or result (for end/error)
        aborted: "stopped" / "timeout" on an end whose call was abandoned - its outcome is
        unknown, and the bubble says so instead of a green check
        """
        payload = {
            "type": "tool_update",
            "subType": event_type,
            "toolId": tool_id,
            "name": tool_name,
            "data": data,
            "timestamp": __import__("datetime").datetime.now().isoformat(),
            # Which exchange the step belongs to, like every other turn event.
            "turnId": _current_turn_id(),
        }
        if aborted:
            payload["aborted"] = aborted
        self._push_session_update(session_id, payload)

    def emit_agent_state(self, msg_type: str, state: dict, session_id: str = None):
        """Emit one live agent-view state object under its own wire type.

        The primitive behind the per-agent emitters below, and the one an embedder's own
        agent uses to feed a view of its own: VAF's five views are five call sites, not
        five mechanisms.

        Contract, each choice against its failure mode:

        - `msg_type` is the LITERAL type the frontend switches on, used UNDECORATED.
          Deriving it (`f"{kind}_state"`) would rename `subagent_update`, the type the
          coder's live editor feed rides on, to one no branch in `web/app/page.tsx`
          handles - and that chain has no default branch, so the pane goes dark with
          nothing logged anywhere.
        - The state is splatted at the TOP level because the frontend rebuilds every
          payload field by field; nesting it under one key drops the whole view at once.
        - `type` is written first, so a state key of the same name overrides it. Preserved
          from the five methods this replaces: no agent sends one, and a loud rename is
          easier to find than a silent ignore.
        - Nothing is added here. See `StatePublisher` in `vaf/core/progress.py` for why one
          injected field can erase a whole run's stream in the bridge lane.
        """
        self._bridge_or_push({"type": msg_type, **(state or {})}, session_id)

    def _bridge_or_push(self, payload: dict, session_id: str = None):
        """The one transport fork: HTTP bridge out of a sub-agent subprocess, WS otherwise.

        Contract, each choice against its failure mode:

        - `_in_subagent_subprocess()` is re-read on EVERY call and never cached:
          `VAF_IN_SUBAGENT_TERMINAL` is set and cleared INSIDE a live process by the
          workflow CLI and by the headless runner's leak guard, so the transport is a
          property of the moment, not of the object.
        - The two branches attach `sessionId` differently on purpose. The bridge stamps it
          here, only when truthy; the local branch leaves it to `_push_session_update`,
          which mutates the caller's dict in place. Both end with the key on the wire,
          which is what every frontend handler's cross-session filter tests. Unify them and
          one path loses either the key or the mutation the callers were tuned against.
        - Fire-and-forget on the shared two-worker `_BRIDGE_POOL`. Callers run inside a
          browser-use asyncio loop and inside an SSE parse loop, so a synchronous POST
          stalls the agent and not merely the view - and a daemon thread of its own would
          drop the terminal frame.
        - A falsy `session_id` still SENDS: unscoped `push_update` locally, an unstamped
          POST over the bridge, both of which reach every connected client. Preserved
          verbatim. It is reachable only from the browser agent, the one site that does not
          gate on a session id, and closing it is a behaviour change with its own test, not
          a line inside a refactor.
        """
        if _in_subagent_subprocess():
            if session_id:
                payload["sessionId"] = session_id
            # The ordering room rides beside the session: a room turn can spawn
            # a child with NO session (the runner's room frame binds no chat),
            # and the parent's endpoint routes by room when the session cannot
            # carry the event to anybody.
            _room = os.environ.get("VAF_ROOM_ID", "").strip()
            if _room and "roomId" not in payload:
                payload["roomId"] = _room
            _BRIDGE_POOL.submit(_post_to_parent, payload)
            return
        self._push_session_update(session_id, payload)

    def emit_browser_frame(self, frame_b64: str, url: str = "", session_id: str = None):
        """Emit a live browser screenshot frame for browser_agent live view in WebUI."""
        self._bridge_or_push({
            "type": "browser_frame_update",
            "frame": frame_b64,
            "url": url,
            "timestamp": _dt.now().isoformat(),
        }, session_id)

    def emit_browser_step(self, line: str, session_id: str = None):
        """Emit a single browser-use agent log line to the WebUI SubAgent console."""
        self._bridge_or_push({"type": "browser_step_update", "line": line}, session_id)

    def emit_browser_state(self, state: dict, session_id: str = None):
        """Emit the browser agent's structured live state (task, step, action plan,
        visited URLs, vision) for the browser window dock in the WebUI. The screenshot
        itself stays on the separate browser_frame_update stream."""
        self.emit_agent_state("browser_state", state, session_id=session_id)

    def emit_browser_interactive_state(self, state: dict, session_id: str = None):
        """Emit the interactive browser lease status (active/stopped/busy/agent_active,
        saving flag, stream path) for the hand-driven browser window. The pixel stream
        itself never passes through here - KasmVNC carries it on its own socket."""
        self.emit_agent_state("browser_interactive_state", state, session_id=session_id)

    def emit_learn_state(self, state: dict, session_id: str = None):
        """Emit the batched document-learn progress (docName, batch, batchesTotal,
        phase) for the learning banner. Frame keys are ints and plain strings ONLY -
        and never SubAgentStreamUpdate's typed field names: its `progress` is
        Optional[int], and a "3/100" string there is a silent ValidationError that
        kills the whole bridge stream of the run."""
        self.emit_agent_state("learn_state", state, session_id=session_id)

    def emit_coder_code(self, file: str, code: str, session_id: str = None):
        """Emit the code currently being written (live editor feed).

        Sent as a minimal `subagent_update` — the frontend already maps
        file/code from that type and keeps all other fields unchanged. Any further
        field here would be read by that same handler: `status`, `presence`, `steps`
        and `agentName` all mean something on it.
        """
        self._bridge_or_push({"type": "subagent_update", "file": file, "code": code},
                             session_id)

    def emit_research_state(self, state: dict, session_id: str = None):
        """Emit the research agent's live state (outline, sources, section html).

        Feeds the research view of the SubAgent window: paper-style document
        viewer with the report growing section by section, outline progress,
        source citations and the status bar.
        """
        self.emit_agent_state("research_state", state, session_id=session_id)

    def emit_document_state(self, state: dict, session_id: str = None):
        """Emit the document agent's live state (sections, placeholders, section html).

        Feeds the document view of the SubAgent window: A4 paper viewer with the
        document growing section by section, outline progress, placeholder values
        (resolved from memory / chat) and the status bar. Sent by the document agent
        on meaningful changes (plan ready, section writing/done, placeholders resolved).
        """
        self.emit_agent_state("document_state", state, session_id=session_id)

    def emit_librarian_state(self, state: dict, session_id: str = None):
        """Emit the librarian agent's live state (filesystem map, storage, search).

        Feeds the read-only explorer view of the SubAgent window: a disk-usage style
        listing of folders with sizes, storage/drive gauges (local disk + Google Drive),
        the biggest-folders list and an activity feed. Sent by the librarian agent when
        it starts a task and when it finishes. The librarian only reads, never writes.
        """
        self.emit_agent_state("librarian_state", state, session_id=session_id)

    def emit_coder_state(self, state: dict, session_id: str = None):
        """Emit the coder's project state (file tree, git, progress) to the WebUI.

        Feeds the VS-Code-style SubAgent window: explorer file list with
        per-file status, source-control section and the status bar. Sent by the
        coding agent on meaningful changes (init, file written, task done,
        final commit).
        """
        self.emit_agent_state("coder_state", state, session_id=session_id)

    def emit_stats(self, stats: dict, session_id: str = None):
        """Emit context/token statistics."""
        self.last_stats = stats
        self._push_session_update(session_id, {
            "type": "stats",
            "stats": stats
        })

    def emit_session_unread(self, session_id: str):
        """Notify all connected clients that a session has a new unread agent message."""
        if not session_id:
            return
        self.push_update({"type": "session_unread", "sessionId": session_id})

    def emit_editor_apply_edit(self, session_id: str, selection_index: int, new_text: str, start: int = None, end: int = None):
        """
        Ask the Web UI to replace the text at the given marked selection in the Document Editor.
        If start/end are provided, the frontend replaces that character range; otherwise it uses selectionIndex.
        """
        if not session_id:
            return
        payload = {
            "type": "editor_apply_edit",
            "selectionIndex": selection_index,
            "newText": new_text,
        }
        if start is not None and end is not None:
            payload["start"] = start
            payload["end"] = end
        self._push_session_update(session_id, payload)

    # ═══════════════════════════════════════════════════════════════════════════
    # THREAD-SAFE BRIDGING
    # ═══════════════════════════════════════════════════════════════════════════
    
    def set_server_loop(self, loop):
        """Set the asyncio event loop for thread-safe broadcasting."""
        old_loop = self._server_loop
        self._server_loop = loop
        _diag_log(f"[LOOP_SET] new_loop={id(loop)} old_loop={id(old_loop) if old_loop else 'None'} running={loop.is_running()}")
        if self.tools_cache:
            asyncio.run_coroutine_threadsafe(
                self.broadcast({"type": "tools_list", "tools": self.tools_cache}),
                self._server_loop
            )

    def _get_dispatch_loop(self):
        """Return a live loop for run_coroutine_threadsafe, or None if unavailable."""
        loop = self._server_loop
        if not loop:
            return None
        try:
            if loop.is_closed() or (not loop.is_running()):
                _diag_log(f"[LOOP_INVALIDATED] loop={id(loop)} closed={loop.is_closed()} running={loop.is_running()}")
                self._server_loop = None
                return None
        except Exception:
            self._server_loop = None
            return None
        return loop
        
    def push_update(self, data: dict):
        """Thread-safe push update (global broadcast)."""
        loop = self._get_dispatch_loop()
        if loop:
            asyncio.run_coroutine_threadsafe(self.broadcast(data), loop)

    def push_update_to_user(self, user_id: str, data: dict):
        """Thread-safe push update to a specific user's connections (e.g. notifications)."""
        if not user_id:
            return
        loop = self._get_dispatch_loop()
        if loop:
            asyncio.run_coroutine_threadsafe(
                self.broadcast_to_user(str(user_id).strip(), data),
                loop
            )

    def room_route_for_session(self, session_id: Optional[str]):
        """`(room_id, owner_scope)` when an active sub-agent task ORDERED BY A ROOM
        runs for this session; None otherwise.

        This is the durable half of the room live-feed routing. The room-turn
        marker only lives as long as the turn, but a spawned subprocess streams
        for minutes AFTER the turn that ordered it ended - measured live: the
        sub-agent window opened on the turn's own events and then sat empty for
        a six-minute coder run, because every bridged event was broadcast to a
        session nobody watches. The task record is the source that survives the
        turn: it carries the ordering room, and its session resolves to the one
        owner allowed to see the feed (same ownership rule the worker cards
        apply: a scopeless legacy session belongs to the local admin, never to
        everyone). Every failure answers None, which keeps the session lane -
        fail closed means "display stays narrow", never "event crosses users".

        The IPC files are re-read at most every 1.5s, and an unknown session
        forces at most 4 refreshes/s: live feeds arrive per token, and a disk
        read per event would make the bridge the slowest part of the run.
        """
        if not session_id:
            return None
        sid = str(session_id)
        now = time.monotonic()
        cache = getattr(self, "_room_route_cache", None)
        if (isinstance(cache, dict) and now < cache["hard"]
                and (sid in cache["map"] or now < cache["soft"])):
            return cache["map"].get(sid)
        route_map: Dict[str, Any] = {}
        try:
            from vaf.core.subagent_ipc import get_ipc
            ipc = get_ipc()
            tasks = list(ipc.get_active_tasks(None)) + list(ipc.get_pending_tasks(None))
            for task in tasks:
                task_sid = getattr(task, "session_id", None)
                if not task_sid:
                    continue
                room_id = getattr(task, "room_id", None)
                if not room_id:
                    # A decided negative: the task exists and no room ordered it.
                    route_map.setdefault(str(task_sid), None)
                    continue
                scope = self._session_owner_scope(str(task_sid))
                route_map[str(task_sid)] = ((str(room_id), scope) if scope else None)
        except Exception:
            route_map = {}
        self._room_route_cache = {"map": route_map,
                                  "soft": now + 0.25, "hard": now + 1.5}
        return route_map.get(sid)

    def room_audience(self, room_id: Optional[str]) -> Optional[str]:
        """Whose screen a room event belongs on.

        The account whose agent is PRODUCING it, not the one that happens to own the
        room. The two are the same while a room holds one household and they are not
        the moment it admits several - there, routing by ownership would put one
        account's model text and tool activity on another account's screen, which is
        the one thing that must not cross that line.

        The acting scope is trusted ONLY while that agent's own room turn is running.
        Outside it the bound scope is whatever the last chat left behind, so using it
        then would be the same leak pointing the other way; the room's proven owner is
        the honest fallback.

        One answer for both lanes on purpose: the bridge and the in-process push each
        had their own copy of this decision, and two copies of a routing rule are two
        chances for one of them to keep sending to the wrong person.
        """
        room_id = str(room_id or "").strip()
        if not room_id:
            return None
        agent = getattr(self, "agent_instance", None)
        room_turn = getattr(agent, "_room_turn", None)
        if isinstance(room_turn, dict) \
                and str(room_turn.get("room_id") or "").strip() == room_id:
            acting = str(getattr(agent, "_current_user_scope_id", "") or "").strip()
            if acting:
                return acting
        return self.room_owner_scope(room_id)

    def room_owner_scope(self, room_id: Optional[str]) -> Optional[str]:
        """The tenant scope that hosts a room, or None when it cannot be PROVEN.

        The room manifest is the authority: a room-ordered worker's feed belongs
        to the room's own tenant, whatever session the turn happened to run in -
        and a room turn may legitimately run with NO session at all, which is
        exactly when this answer is the only one left. Cached briefly: the
        manifest is a disk read and live feeds arrive per token."""
        rid = str(room_id or "").strip()
        if not rid:
            return None
        now = time.monotonic()
        cache = getattr(self, "_room_owner_cache", None) or {}
        hit = cache.get(rid)
        if hit and now < hit[1]:
            return hit[0]
        scope: Optional[str] = None
        try:
            from vaf import Room
            raw = Room.open(rid).manifest.get("owner_scope")
            if raw is None:
                from vaf.core.config import get_local_admin_scope_id
                scope = str(get_local_admin_scope_id())
            else:
                scope = str(raw)
        except Exception:
            scope = None
        cache[rid] = (scope, now + 5.0)
        self._room_owner_cache = cache
        return scope

    def _session_owner_scope(self, session_id: str) -> Optional[str]:
        """The scope that owns a session, or None when ownership cannot be PROVEN.
        A scopeless legacy session belongs to the local admin - the rule every
        ownership reader in the harness applies - and an unloadable session
        belongs to nobody, so its feed is never routed per user."""
        try:
            from vaf.core.session import get_manager
            meta = getattr(get_manager().load(session_id), "metadata", None) or {}
            scope = meta.get("user_scope_id")
            if scope is not None:
                return str(scope)
            from vaf.core.config import get_local_admin_scope_id
            return str(get_local_admin_scope_id())
        except Exception:
            return None

    def _push_session_update(self, session_id: Optional[str], data: dict):
        """
        Thread-safe push update with session scoping.
        Falls back to HTTP POST when the asyncio loop is unavailable (e.g. after
        the event loop reference is invalidated between WebSocket connections).
        """
        if session_id:
            data['sessionId'] = session_id
            # A ROOM turn's live feed must reach the person WATCHING THE ROOM, and
            # that browser is not subscribed to the turn's session - measured live:
            # a real coder run looked like a hung one, because every update above
            # was filtered at both ends. While the agent's room-turn marker is up,
            # the event is stamped with the room and sent per USER instead of per
            # session: that reaches the session subscribers too (no duplicates),
            # reaches the room watcher, and never crosses an account boundary -
            # which is the only line that matters here (the session filter was
            # display isolation, not privacy; broadcast_to_user is the privacy).
            room_turn = getattr(getattr(self, "agent_instance", None),
                                "_room_turn", None)
            room_scope = getattr(getattr(self, "agent_instance", None),
                                 "_current_user_scope_id", None)
            if (isinstance(room_turn, dict) and room_turn.get("room_id")
                    and room_scope):
                data['roomId'] = str(room_turn["room_id"])
                # The room lane bypasses broadcast_to_session; the chat's record must not.
                self.record_live(session_id, data)
                loop = self._get_dispatch_loop()
                if loop:
                    asyncio.run_coroutine_threadsafe(
                        self.broadcast_to_user(str(room_scope), data),
                        loop
                    )
                else:
                    # Same stale-loop fallback the session path keeps; the stamp
                    # travels in the payload either way.
                    self._http_fallback_push(data)
                return
            # No live marker: delegated workers run AFTER the turn that ordered
            # them. The task record is the durable source for the same routing.
            route = self.room_route_for_session(session_id)
            if route:
                data['roomId'] = route[0]
                self.record_live(session_id, data)
                loop = self._get_dispatch_loop()
                if loop:
                    asyncio.run_coroutine_threadsafe(
                        self.broadcast_to_user(route[1], data),
                        loop
                    )
                else:
                    self._http_fallback_push(data)
                return
            loop = self._get_dispatch_loop()
            if loop:
                asyncio.run_coroutine_threadsafe(
                    self.session_event_coroutine(session_id, data),
                    loop
                )
                msg_type = data.get('type', '')
                if msg_type in ('agent_message_update', 'history_update', 'status_update',
                                'workflow_start', 'workflow_update', 'workflow_output_stream', 'workflow_done'):
                    _diag_log(
                        f"[PUSH_SCHEDULED] type={msg_type} session={session_id} "
                        f"loop={id(loop)} active_ws={len(self.active_connections)}"
                    )
            else:
                self._http_fallback_push(data)
        else:
            # No session, but a room turn may be the producer (the runner's room
            # frame binds no chat): the room is a full routing anchor of its
            # own. Only a PROVEN room tenant narrows the send; otherwise the
            # global lane stays exactly what it was.
            room_turn = getattr(getattr(self, "agent_instance", None),
                                "_room_turn", None)
            room_hint = str(data.get("roomId") or "").strip()
            if not room_hint and isinstance(room_turn, dict):
                room_hint = str(room_turn.get("room_id") or "").strip()
            room_scope = self.room_audience(room_hint) if room_hint else None
            if room_hint and room_scope:
                data['roomId'] = room_hint
                loop = self._get_dispatch_loop()
                if loop:
                    asyncio.run_coroutine_threadsafe(
                        self.broadcast_to_user(room_scope, data), loop)
                else:
                    self._http_fallback_push(data)
                return
            self.push_update(data)

    def _http_fallback_push(self, data: dict):
        """POST to the internal API when the asyncio loop reference is stale.

        Runs inline for every event, so with no web server it would dial a closed port
        once per event: free on Linux, about half a second each on Windows (this call's
        connect timeout). After a failed connect the local API counts as down for
        LOCAL_API_DOWN.pause_s and events are dropped without a dial, as a refused push
        drops them anyway. Only the live view loses them: results reach the session
        through the runner's queue drain, never through this push."""
        msg_type = data.get('type', '')
        base = internal_api_base()
        if LOCAL_API_DOWN.is_down(base):
            _diag_log(f"[PUSH_DROP] local API down, not dialed: type={msg_type} "
                      f"session={data.get('sessionId')}")
            return
        try:
            import requests as _req
            _req.post(f"{base}/api/subagent/stream", json=data, timeout=0.5)
            LOCAL_API_DOWN.reached(base)
            _diag_log(f"[PUSH_HTTP_OK] type={msg_type} session={data.get('sessionId')} base={base}")
        except Exception as exc:
            if _is_connect_failure(exc):
                LOCAL_API_DOWN.failed(base)
            _diag_log(f"[PUSH_DROP] No _server_loop + HTTP fallback failed! type={msg_type} "
                      f"session={data.get('sessionId')} err={exc}")


# Global Accessor
def get_web_interface():
    return WebInterfaceManager()


def _stopper(thread, stop_evt, timeout: float = 2.0):
    """The ``stop()`` of a broadcast loop: set its event and wait until the thread has ended.
    Setting the event alone left the thread alive for a moment (inside a push, or before its
    next check), so a caller that stops it could not rely on it being gone (measured: the
    test guard against leaked product loops caught it under a slower environment). The loop's
    wait wakes at once and its push does not block, so the join is short; never from the
    loop's own thread."""
    import threading

    def stop() -> None:
        stop_evt.set()
        if thread is not threading.current_thread():
            thread.join(timeout)

    return stop


def start_model_download_broadcast(poll_seconds: float = 0.5):
    """Stream the current model download's progress to all WebSocket clients as
    ``model_download_progress`` -- the SAME message a WebUI-initiated download uses, so the existing
    download banner renders for tray/auto (first-run) downloads too, not only WebUI-initiated ones.
    Driven by ``model_download_state.MODEL_DOWNLOAD``; returns a ``stop()`` callable to end the stream.
    Runs in a daemon thread because the download itself blocks its own thread (hf_hub_download)."""
    import threading
    import time
    from vaf.core.model_download_state import MODEL_DOWNLOAD

    stop_evt = threading.Event()

    def _loop():
        wi = get_web_interface()
        last_bytes, last_t = 0, time.time()
        while not stop_evt.is_set():
            snap = MODEL_DOWNLOAD.snapshot()
            if snap["active"]:
                now = time.time()
                delta_b = snap["bytes_done"] - last_bytes
                delta_t = now - last_t
                speed = f"{delta_b / delta_t / 1e6:.1f} MB/s" if delta_t > 0 and delta_b > 0 else ""
                last_bytes, last_t = snap["bytes_done"], now
                try:
                    wi.push_update({
                        "type": "model_download_progress",
                        "repo_id": snap["repo"],
                        "progress_pct": snap["pct"],
                        "bytes_done": snap["bytes_done"],
                        "bytes_total": snap["bytes_total"],
                        "speed_str": speed,
                    })
                except Exception:
                    pass
            stop_evt.wait(poll_seconds)

    thread = threading.Thread(target=_loop, daemon=True, name="model-download-broadcast")
    thread.start()
    return _stopper(thread, stop_evt)


@contextlib.contextmanager
def model_download_broadcast(repo: str, filename: str,
                             done_extra: Optional[Callable[[], dict]] = None):
    """A download that every open page sees: marks ``MODEL_DOWNLOAD`` active, streams its
    progress (``start_model_download_broadcast``), and at the end marks it finished, stops the
    stream and pushes one ``model_download_done`` {success, **done_extra()} that closes the
    banner. The caller sets ``outcome["success"]`` on the yielded dict; ``done_extra`` adds
    what its own download changed (the GGUF download sends the new model list; a vLLM model
    sends none, and a page keeps its GGUF list for a frame without ``models``)."""
    from vaf.core.model_download_state import MODEL_DOWNLOAD
    outcome = {"success": False}
    MODEL_DOWNLOAD.start(repo, filename)
    try:
        stop = start_model_download_broadcast()
    except Exception:
        stop = None
    try:
        yield outcome
    finally:
        MODEL_DOWNLOAD.finish()
        if stop is not None:
            try:
                stop()
            except Exception:
                pass
        frame = {"type": "model_download_done", "success": bool(outcome.get("success"))}
        if done_extra is not None:
            try:
                frame.update(done_extra() or {})
            except Exception:
                pass    # the extra is optional; the frame that closes the banner is not
        try:
            get_web_interface().push_update(frame)
        except Exception:
            pass


def start_maintenance_broadcast(poll_seconds: float = 1.0):
    """Stream the current maintenance job's progress to all WebSocket clients
    as ``maintenance_progress`` frames. Driven by ``maintenance_state
    .MAINTENANCE`` (generic: the memory re-embed today, any machine-level job
    with honest counts tomorrow). Machine-level jobs have no session, so this
    is a broadcast like the model-download banner, not a StatePublisher lane.
    The poll interval is the throttle (WEBSOCKET_FLOW rate-cap rule); frames
    are only sent while a job is active, plus one final inactive frame so the
    banner can close itself. Returns a ``stop()`` callable."""
    import threading
    import time as _time
    from vaf.core.maintenance_state import MAINTENANCE

    stop_evt = threading.Event()

    def _frame(snap: dict) -> dict:
        return {
            "type": "maintenance_progress",
            "kind": snap["kind"],
            "active": snap["active"],
            "done": snap["done"],
            "total": snap["total"],
            "pct": snap["pct"],
            "phase": snap["phase"],
            "error": snap["error"],
        }

    def _loop():
        wi = get_web_interface()
        was_active = False
        while not stop_evt.is_set():
            snap = MAINTENANCE.snapshot()
            if snap["active"] or was_active:
                try:
                    wi.push_update(_frame(snap))
                except Exception:
                    pass
            was_active = snap["active"]
            stop_evt.wait(poll_seconds)

    thread = threading.Thread(target=_loop, daemon=True, name="maintenance-broadcast")
    thread.start()
    return _stopper(thread, stop_evt)


def maintenance_snapshot_frame() -> dict:
    """The same frame the broadcast sends, for the late-joiner request lane
    (a client connecting mid-job has missed every pushed frame). Only a running
    job is replayed: a finished one answers as "no job" (kind ""), because the
    snapshot keeps the last job's kind and error, and every reload or reconnect
    would otherwise show its closing banner again. Its end was pushed to the
    clients that were there; the result stays readable where the job reports it
    (Settings, the TUI)."""
    from vaf.core.maintenance_state import MAINTENANCE
    snap = MAINTENANCE.snapshot()
    if not snap["active"]:
        return {"type": "maintenance_progress", "kind": "", "active": False, "done": 0,
                "total": 0, "pct": 0.0, "phase": "", "error": ""}
    return {
        "type": "maintenance_progress",
        "kind": snap["kind"],
        "active": snap["active"],
        "done": snap["done"],
        "total": snap["total"],
        "pct": snap["pct"],
        "phase": snap["phase"],
        "error": snap["error"],
    }


def internal_api_base() -> str:
    """Base URL for SUBPROCESS -> backend HTTP calls (single source, Rule 2).

    With local_network_tls_enabled the public port 8001 speaks HTTPS; plain-HTTP
    requests there die silently. The backend keeps a plain-HTTP INTERNAL port
    (8005) for exactly this. Several senders hardcoded http://127.0.0.1:8001 and
    lost every event in TLS setups - live incident: the @workflow subprocess's
    workflow_start/update/done never reached the UI, so the SubAgent window
    showed instead of the Workflow Runtime panel.
    """
    try:
        from vaf.core.config import Config
        tls_on = Config.get("local_network_tls_enabled", False)
    except Exception:
        tls_on = False
    return "http://127.0.0.1:8005" if tls_on else "http://127.0.0.1:8001"


# How long the local API counts as down after a connect to it failed. Shared by every
# sender in this process (the push fallback, the CLI heartbeat), keyed on
# internal_api_base(). Short, because a web app that starts mid-run should see the live
# events again soon; long enough that a process without one stops paying a refused
# connect per event (about 0.5 to 2 s each on Windows).
_LOCAL_API_PAUSE_S = 10.0
LOCAL_API_DOWN = OutageMemory(_LOCAL_API_PAUSE_S)


def _is_connect_failure(exc: BaseException) -> bool:
    """The connect itself failed (refused, unreachable, connect timeout), not the request
    after it. A server that accepted and then reset or closed is listening: requests raises
    the same ConnectionError for it, but with a ProtocolError inside instead of urllib3's
    NewConnectionError (measured), and one such reset must not pause the live view."""
    try:
        from requests.exceptions import ConnectTimeout
        from urllib3.exceptions import NewConnectionError
    except ImportError:              # pragma: no cover - requests is a hard dependency
        return isinstance(exc, ConnectionRefusedError)
    if isinstance(exc, ConnectTimeout):
        return True
    seen, stack = set(), [exc]
    while stack:
        cause = stack.pop()
        if cause is None or id(cause) in seen:
            continue
        seen.add(id(cause))
        if isinstance(cause, (ConnectionRefusedError, NewConnectionError)):
            return True
        stack += [cause.__cause__, cause.__context__, getattr(cause, "reason", None)]
        stack += [arg for arg in getattr(cause, "args", ()) if isinstance(arg, BaseException)]
    return False


def announce_room_invitation(room, invitation: dict, *, inviter_scope: Optional[str],
                             invitee_scope: Optional[str], inviter_name: str = "") -> None:
    """An account was invited into a room: tell the invitee, and log it.

    ONE function for the two places that invite an account - the browser's room
    panel and the agent's `room_invite` tool - so the invitee is told the same way
    whichever of them did it: a notification in their bell, a refetch of their
    sidebar (the row is the door they answer at), and the security event that
    records who let whom towards a room every member reads. Each half is best
    effort: an invitation that was written is not undone by a bell that failed.
    """
    room_id = str(getattr(room, "room_id", "") or "")
    title = str((getattr(room, "manifest", None) or {}).get("topic") or room_id)
    try:
        from vaf.core.security_events import log_security_event
        log_security_event("room_account_invited", username=inviter_name or "",
                           path=room_id,
                           detail=f"invited account {invitation.get('display') or ''} "
                                  f"({invitation.get('tenant') or ''})")
    except Exception:
        pass
    if not invitee_scope:
        return
    try:
        from vaf.core.user_notifications import append_notification
        append_notification(str(invitee_scope), "room_invite",
                            f"{inviter_name or 'Somebody'} invited you into \"{title}\"",
                            status="success",
                            summary="Open the room in your sidebar to accept or decline.",
                            room_id=room_id, invitation_id=str(invitation.get("id") or ""))
    except Exception:
        pass
    notify_rooms_changed(str(invitee_scope))


def notify_user_signal(user_scope_id: Optional[str], signal_type: str) -> None:
    """Tell a user's browsers that something they can refetch has changed.

    A SIGNAL and not the payload itself, deliberately. Building the sidebar or the
    calendar payload here would mean this module - the engine's - importing the web
    server's projection, and the dependency would point the wrong way round for the sake
    of saving one round trip. The browser already knows how to ask; it only ever needed to
    be told that the answer changed. One frame `{"type": <signal_type>}` per call.

    Safe with no Web session at all (Telegram, an automation, the terminal, the scheduler
    thread): it returns without doing anything, and it never raises into a tool result.
    """
    if not user_scope_id or not signal_type:
        return
    try:
        wi = get_web_interface()
        loop = wi._get_dispatch_loop()
        if not loop:
            return
        asyncio.run_coroutine_threadsafe(
            wi.broadcast_to_user(str(user_scope_id), {"type": str(signal_type)}), loop)
    except Exception:
        # A view that did not refresh is a nuisance; an exception raised into a tool
        # result is a failed tool call for something the user never asked about.
        pass


def notify_rooms_changed(user_scope_id: Optional[str] = None) -> None:
    """The user's ROOM list changed, so the browser refetches it (`get_sessions`).

    It exists because a room appearing is the one change nothing announced. Closing,
    renaming and deleting all happen inside a WebSocket command, which can answer on
    the spot - but a room is OPENED by the agent, in a tool call, with no socket
    command in flight and nothing looking at the store. The row simply was not there
    until the whole interface was reloaded by hand.
    """
    notify_user_signal(user_scope_id, "rooms_changed")


def notify_calendar_changed(user_scope_id: Optional[str] = None) -> None:
    """The user's calendar changed (a local write, or a sweep that changed rows), so the
    open calendar views refetch the visible range."""
    notify_user_signal(user_scope_id, "calendar_changed")


def notify_inbox_changed(user_scope_id: Optional[str] = None) -> None:
    """A conversation list of this user changed (a stored message, a mark, a mail sync that
    saw new mail), so the inbox and the channel windows refetch instead of polling."""
    notify_user_signal(user_scope_id, "inbox_changed")


def notify_file_created(session_id: Optional[str], file_path, title: Optional[str] = None,
                        turn_id: Optional[str] = None, purpose: Optional[str] = None) -> None:
    """
    Notify the Web UI that a file was created so it shows a download/open link.
    Works from main process (WebSocket) and from subprocess (HTTP POST fallback).
    Safe when there is no Web session (Telegram, automation): returns immediately.

    `turn_id` addresses the message the file belongs to. It defaults to the turn
    the caller is running in, and is passed explicitly only where the file is
    announced BEFORE that turn starts (an image attached to the message being
    sent). Without it the browser had to guess "the newest answer that exists
    right now" - which, while a tool is running, is still the PREVIOUS answer.

    `toolId` names the step (tool call) that produced the file, from
    `tool_call_context` or `VAF_TOOL_CALL_ID` in a child. `purpose` says why the file
    exists when it is not a result for the person; only `FILE_PURPOSES` pass, anything
    else is dropped so the file stays an attachment.
    """
    if not session_id or not file_path:
        return
    resolved = Path(file_path).resolve().as_posix()
    payload = {
        "type": "file_created",
        "sessionId": session_id,
        "filePath": resolved,
        "title": title or Path(file_path).name,
        "turnId": turn_id or _current_turn_id(),
        "toolId": _current_tool_call_id(),
    }
    if purpose in FILE_PURPOSES:
        payload["purpose"] = purpose
    wi = get_web_interface()
    if getattr(wi, "_server_loop", None):
        # In-process path: the /api/workflow/update endpoint (which anchors the
        # session workspace) is bypassed here, so run the shared setter directly.
        # Without this, files written by the main agent or the workflow engine
        # never set session.project_path and the [SESSION WORKSPACE] note never
        # fired for such chats (live incident).
        try:
            from vaf.core.session import record_created_file
            # The event itself is the entry: the transcript shows the chip as it was sent.
            record_created_file(session_id, file_path, entry=payload)
        except Exception:
            pass
        wi._push_session_update(session_id, payload)
    else:
        try:
            import requests
            from vaf.core.config import Config
            tls_on = Config.get("local_network_tls_enabled", False)
            port = 8005 if tls_on else 8001
            # Deliberately not paused by LOCAL_API_DOWN: /api/workflow/update does durable
            # work (the file chip in the transcript, the session workspace anchor), and a
            # notice skipped while the pause holds is a chip the person never sees.
            requests.post(f"http://127.0.0.1:{port}/api/workflow/update", json=payload, timeout=1)
        except Exception:
            pass


def notify_document_created(session_id: Optional[str], file_path, title: Optional[str] = None, open_mode: str = "editor") -> None:
    """
    Notify the Web UI that a document was created so the Document Editor opens with it.
    Call this from any code path that creates a document (workflow, document_agent, etc.).

    open_mode: "editor" (default) auto-opens the editable Document Editor. "viewer" instead opens the
    file read-only in the Document Viewer (sidebar) and RAG-indexes it — used for research_agent reports,
    which are meant to be read/referenced rather than edited.
    Works from main process (WebSocket) and from subprocess (HTTP POST to /api/workflow/update).

    Safe when there is no Web session (e.g. Telegram or automation): if session_id is missing,
    we return immediately; the document is already saved and the flow is not disturbed.
    """
    if not session_id or not file_path:
        return
    resolved = Path(file_path).resolve().as_posix()
    payload = {
        "type": "document_ready",
        "sessionId": session_id,
        "filePath": resolved,
        "title": title or Path(file_path).name,
        "openMode": open_mode,
    }
    wi = get_web_interface()
    if getattr(wi, "_server_loop", None):
        wi._push_session_update(session_id, payload)
    else:
        try:
            import requests
            from vaf.core.config import Config
            tls_on = Config.get("local_network_tls_enabled", False)
            port = 8005 if tls_on else 8001
            # Deliberately not paused by LOCAL_API_DOWN: /api/workflow/update does durable
            # work (the file chip in the transcript, the session workspace anchor), and a
            # notice skipped while the pause holds is a chip the person never sees.
            requests.post(f"http://127.0.0.1:{port}/api/workflow/update", json=payload, timeout=1)
        except Exception:
            pass


# What the browser shows of an agent's work arrives as the agent's events, not as calls from
# the engine: this listener hears every agent of the process (`vaf.add_event_listener`) and
# turns the UI events into the frames this manager always sent, with the same arguments, so
# every frame is byte for byte what it was. The type and field names are the wire's own
# (vaf/core/agent_events.py), so the mapping adds routing and nothing else. Registered once,
# at import: exactly the processes that import this module are the ones that delivered tool
# cards before. A module function rather than a method, so the singleton is looked up per
# event and a test that replaces `get_web_interface` is honoured.
_AGENT_EVENT_FRAMES = frozenset({"tool_update", "context_status", "context_checkpoint",
                                 "real_context_payload", "cross_chat_hints"})


def _deliver_agent_event(event) -> None:
    """One agent event as the frame the browser expects; every other type is not this
    listener's (the confirmation dialog has its own lane). Never raises."""
    event_type = getattr(event, "type", None)
    if event_type not in _AGENT_EVENT_FRAMES:
        return
    try:
        data = event.data
        web = get_web_interface()
        if event_type == "tool_update":
            # No session falls to the room or global lane, as the engine's own call did.
            web.emit_tool_update(data["subType"], data["name"], data["toolId"],
                                 data=data.get("data"), session_id=event.session_id,
                                 aborted=data.get("aborted"))
        elif event_type == "context_status":
            # The gauge belongs to one chat: without one there is no tab to show it in.
            if event.session_id:
                web._push_session_update(event.session_id, {"type": event_type, **data})
        elif event_type == "context_checkpoint":
            web._push_session_update(event.session_id, {"type": event_type, **data})
        elif event.user_scope_id:
            # The prompt X-ray and another chat's text: to the owner's connections only,
            # and nowhere without an account - never a broadcast.
            web.push_update_to_user(event.user_scope_id, {"type": event_type, **data})
    except Exception as exc:
        append_domain_log("webui", f"agent event {event_type} not delivered: {exc}")


add_event_listener(_deliver_agent_event)
