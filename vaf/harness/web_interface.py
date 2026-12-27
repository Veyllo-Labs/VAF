# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
import asyncio
import itertools
import json
import logging
import os
import threading
import time
import weakref
from contextvars import ContextVar
from typing import Any, Dict, List, Optional, Tuple

# Throttle the narration lines (`new_log`) sent to the browsers so typing and the UI stay
# responsive: at most about 3 lines a second PER AUDIENCE (a chat, a room's tenant, an
# account), so one busy chat never silences another's step line. A line inside its
# audience's window is not sent and not replayed.
LOG_PUSH_THROTTLE_SEC = 0.35

# Session-scoped events that must ALSO reach the session's owner when no
# connection is subscribed to the session any more. The live stream of a chat
# is display isolation and stays per subscription; the event that says "this
# chat's turn is over" is bookkeeping the owner's other views need - the sidebar
# unread mark and the per-chat loader state - and a person who switched chats
# mid-turn has, by definition, no subscription left to receive it on.
TERMINAL_SESSION_EVENTS = frozenset({"message_complete"})
# Session-scoped events that reach the connections subscribed to their chat and nobody else,
# also while a room's worker runs in the chat (`room_route_for_session` sends every other frame
# of such a chat to all screens of its owner). `turn_left_queue`: the queue's bookkeeping of one
# chat. It is not in the set above either: that lane loads the chat's file per frame on the
# server's loop, and one Stop can drop thousands of turns. A client that shows another chat
# learns the state from `history_update.isActive` when it opens this one.
CHAT_ONLY_EVENTS = frozenset({"turn_left_queue"})
from fastapi import WebSocket, WebSocketDisconnect
from vaf.core.platform import Platform
from vaf.core.log_helper import append_domain_log
from vaf.core.outage import OutageMemory
from vaf import add_event_listener, own_links_as_labels, UI_EVENT_TYPES
from vaf.core.agent_events import set_chat_in_view_resolver
from vaf.core.composer_lane import set_local_model_loader
from vaf.core.parent_relay import address, internal_api_base, post, relay, send
from vaf.core.processes import in_subagent_process
from vaf.core.progress import VAF_LIVE_VIEW_TYPES
from vaf.harness.live_view import Recorded, Waiting

import queue
from datetime import datetime as _dt


# The room and account of the agent event this thread is turning into frames
# (`_deliver_agent_event`), or None outside such a delivery. While it is set, the room lane of
# `_push_session_update` and `room_audience` read the EVENT's stamp instead of the agent the
# server registered: with several chat workers that agent may run a room turn of one account
# while another worker's agent answers another account, whose frames must not follow it there.
# A context variable, so two publishing threads never see each other's.
_LISTENER_ROUTE: ContextVar = ContextVar("vaf_web_listener_route", default=None)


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
        from vaf import get_current_turn_id
        return get_current_turn_id()
    except Exception:
        return None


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


# What may wait behind the replay of one connection before it is closed as too slow.
WAITING_ENTRIES, WAITING_BYTES = 2_400, 8 * 1024 * 1024


class IdentityGone(WebSocketDisconnect):
    """A connection that was opened for an account has none any more: it has ended."""

    def __init__(self) -> None:
        super().__init__(code=1008, reason="No account on this connection")


class _Opening:
    """A chat on its way to one connection (`WebInterfaceManager.opening`), and what its replay
    brought from then on."""
    __slots__ = ("session_id", "owner", "waiting", "number", "done")

    def __init__(self, session_id: str, owner: Optional[str]) -> None:
        self.session_id, self.owner = session_id, owner
        # The frames that go out behind the replay. More room than the record has: they pile up
        # while the history and the replay are still on their way through a slow line.
        self.waiting = Waiting(WAITING_ENTRIES, WAITING_BYTES)
        # The newest event the replay can hold (`Recorded.number`); None until it is read.
        self.number: Optional[int] = None
        self.done = False               # nothing waits any more: live frames go out at once

    def brings(self, recorded: Optional[Recorded]) -> bool:
        """Whether the replay brings this event, or brought it."""
        return (recorded is not None and (self.owner is None or self.owner == recorded.owner)
                and (self.number is None or recorded.number <= self.number))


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
        # ws -> when it last subscribed, as a rising number: a socket that switches chats keeps
        # its place in `connection_sessions`, so the order of that dict is not recency.
        self.connection_subscribed: Dict[WebSocket, int] = {}
        self._subscriptions = itertools.count(1)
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
            "tasks": [],
            "system_metrics": {}
        }
        self.last_stats = None
        self.initialized = True
        self.agent_instance = None  # Reference to the active Agent
        self._server_loop = None
        # An account whose access was taken away loses its open sockets: they carry the role
        # and identity of the token they were opened with (vaf.core.revocation).
        try:
            from vaf import add_revocation_listener
            add_revocation_listener(self._on_account_revoked)
        except Exception:
            pass
        # The confirmation dialog: the framework's store of open questions tells this
        # manager of every question asked and answered, and it shows and closes the dialog
        # in that chat's tabs. Registered through the public facade, like any other UI.
        try:
            from vaf import add_confirmation_listener
            add_confirmation_listener(self._on_confirmation)
        except Exception:
            pass
        # What each chat is doing right now, for a browser that comes back to it: every
        # session-scoped event is recorded where it is delivered (vaf/harness/live_view.py).
        # The record is stamped with the chat's owner when it is created, and a forgotten
        # credential is replaced in it like in every other place the chat is kept.
        from vaf.harness.live_view import LiveViewLedger
        self.live_view = LiveViewLedger(owner_of=self._session_owner_scope)
        # The chat each connection opened last, from its history on (`opening`).
        self._opening: Dict[WebSocket, "_Opening"] = {}
        # The connections nothing is taken from or sent to any more (`leave`), and every one
        # that was opened for an account.
        self._closing: "weakref.WeakSet" = weakref.WeakSet()
        self._had_account: "weakref.WeakSet" = weakref.WeakSet()
        self._tasks: set = set()        # the running `_drain` and `_close` of slow connections
        try:
            from vaf.core.forget_secrets import add_listener as _add_forget_listener
            _add_forget_listener(self._forget_in_live_view)
        except Exception:
            pass

    def _on_confirmation(self, notice) -> None:
        """A confirmation listener (``vaf.add_confirmation_listener``): show the question in
        the tabs of ITS chat, and close it there once it is answered. Never without a
        session: the store keys every question on one, so the global lane cannot carry a
        dialog.

        Delivered to the chat's own subscribers (``session_event_coroutine``), never through
        ``_push_session_update``: that one reroutes by the REGISTERED agent's room turn and
        account, which is another worker's turn when several chat workers run, so a question
        would reach that worker's account. A room turn binds no chat and is never asked, so
        nothing is lost. The answer is pushed only over a live dispatch loop, never through
        the HTTP fallback; the tab that answered closes its own dialog once its answer went
        out."""
        try:
            session_id = str(notice.session_id or "")
            if not session_id or notice.type not in ("gate_required", "gate_decision"):
                return
            data = dict(notice.payload)
            data["sessionId"] = session_id
            loop = self._get_dispatch_loop()
            if loop is not None:
                asyncio.run_coroutine_threadsafe(
                    self.session_event_coroutine(session_id, data), loop)
            elif notice.type == "gate_required":
                self._http_fallback_push(data)
        except Exception:
            pass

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

    def leave(self, websocket: WebSocket) -> None:
        """Nothing is sent to this connection any more and no command is taken from it
        (`is_closing`), from now on. For everybody who closes a connection or finds it broken.
        Its account, name and role stay until its endpoint has ended (`disconnect`): the command
        loop can still be at work for it, and a command without an account reads as the machine
        owner's."""
        self._closing.add(websocket)
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
        if websocket in self.connection_sessions:
            del self.connection_sessions[websocket]
        self.connection_subscribed.pop(websocket, None)
        self.connection_tokens.pop(websocket, None)     # it named what to close
        self._opening.pop(websocket, None)

    def is_closing(self, websocket: WebSocket) -> bool:
        return websocket in self._closing

    def disconnect(self, websocket: WebSocket):
        """Remove a WebSocket connection, its session subscription and its identity. Only for
        its endpoint, when it ends; everybody else calls `leave`."""
        self.leave(websocket)
        self._closing.discard(websocket)
        if websocket in self.connection_users:
            del self.connection_users[websocket]
        if websocket in self.connection_usernames:
            del self.connection_usernames[websocket]
        if websocket in self.connection_roles:
            del self.connection_roles[websocket]

    def set_connection_token(self, websocket: WebSocket, token_hash: str) -> None:
        """Remember which access token (its hash) opened this socket."""
        if token_hash:
            self.connection_tokens[websocket] = token_hash

    async def close_scope_connections(self, user_scope_id: str) -> int:
        """Close every socket of one account. Returns how many were closed."""
        key = str(user_scope_id or "").strip()
        targets = [ws for ws, scope in list(self.connection_users.items())
                   if key and str(scope or "").strip() == key and not self.is_closing(ws)]
        await self._close_all(targets, "Account access changed")
        return len(targets)

    async def _close_all(self, targets: List[WebSocket], reason: str) -> None:
        """Close these sockets. All of them are shut out first: closing one waits for its
        client, which can take its time."""
        for ws in targets:
            self.leave(ws)
        for ws in targets:
            try:
                await ws.close(code=4001, reason=reason)
            except Exception:
                pass

    async def close_token_connections(self, token_hash: str) -> int:
        """Close every socket opened with one access token. Returns how many were closed."""
        targets = [ws for ws, opened_with in list(self.connection_tokens.items())
                   if token_hash and opened_with == token_hash and not self.is_closing(ws)]
        await self._close_all(targets, "Signed out")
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
        if user_id:
            self._had_account.add(websocket)
        if username is not None:
            self.connection_usernames[websocket] = username
        if role is not None:
            self.connection_roles[websocket] = role

    def get_connection_user(self, websocket: WebSocket) -> Optional[str]:
        """Get user id for this connection, or None for one that never had one. Raises
        `IdentityGone` for one that had an account and has none now: read as "no account", it
        would count as the machine owner. The other two getters do the same."""
        self._identity_there(websocket)
        return self.connection_users.get(websocket)

    def identity_lost(self, websocket: WebSocket) -> bool:
        """Whether this connection was opened for an account and has none any more."""
        return websocket in self._had_account and not self.connection_users.get(websocket)

    def _identity_there(self, websocket: WebSocket) -> None:
        if self.identity_lost(websocket):
            raise IdentityGone()

    def get_connection_username(self, websocket: WebSocket) -> Optional[str]:
        """Get username for this connection, or None."""
        self._identity_there(websocket)
        return self.connection_usernames.get(websocket)
        
    def get_connection_user_role(self, websocket: WebSocket) -> Optional[str]:
        """Get user role for this connection, or None."""
        self._identity_there(websocket)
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
        self.connection_subscribed[websocket] = next(self._subscriptions)

    def get_session_for_connection(self, websocket: WebSocket) -> Optional[str]:
        """Get the session ID a connection is subscribed to."""
        return self.connection_sessions.get(websocket)

    def opening(self, websocket: WebSocket, session_id: str, owner: Optional[str]) -> "_Opening":
        """A chat's history is about to go to this connection, and its replay behind it. No live
        frame of the chat comes between the two: what the live record kept is in the replay,
        which is read last (its `number` is set then), and every other frame waits and follows it
        (`release`). A page told a turn's end before it has the turn's text would show the
        answer twice."""
        view = self._opening[websocket] = _Opening(session_id, owner)
        return view

    def release(self, websocket: WebSocket, view: "_Opening", *, sent: bool = True) -> None:
        """The replay is out (`sent`), or the chat could not be sent. What waits goes out on a
        task of its own: the connection's next command must not wait for a slow reader."""
        if self._opening.get(websocket) is not view:
            return
        if not sent:
            del self._opening[websocket]
        elif view.waiting:
            self._spawn(self._drain(websocket, view))
        else:
            view.done = True

    def _spawn(self, work) -> None:
        task = asyncio.get_running_loop().create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _drain(self, websocket: WebSocket, view: "_Opening") -> None:
        """Send what waits, until nothing does. A chat the connection has left meanwhile is worth
        no more than the news that its turn is over."""
        try:
            while True:
                newest = self._opening.get(websocket)
                if newest is None or (newest is not view and newest.session_id == view.session_id):
                    return              # gone, or the same chat was opened once more
                message = view.waiting.take(view.session_id)
                if message is None:
                    view.done = True    # no await since: the next live frame goes out by itself
                    return
                if (self.connection_sessions.get(websocket) == view.session_id
                        or message.get("type") in TERMINAL_SESSION_EVENTS):
                    await websocket.send_text(json.dumps(message))
        except Exception as err:
            _diag_log(f"[SEND_FAIL] behind the replay of {view.session_id} err={err}")
            self.leave(websocket)

    async def _close(self, websocket: WebSocket) -> None:
        try:
            await websocket.close(code=1013, reason="Too slow")
        except Exception:
            pass

    def _held(self, connection: WebSocket, message: dict, recorded: Optional[Recorded]) -> bool:
        """Whether this frame of a chat is not to be sent to this connection now: the replay
        brings it, or it waits behind the replay. Never waits for anything itself."""
        view = self._opening.get(connection)
        if view is None or view.session_id != message.get("sessionId"):
            return False
        # A turn's end goes out in any case: a second one changes nothing, and a page tells the
        # person by the live one.
        if view.brings(recorded) and not (
                message.get("type") == "message_complete" and message.get("turnId")):
            return True
        if view.done:
            return False
        if not view.waiting.add(message):
            # It takes less than the chat produces. It connects again and gets the chat as it is.
            _diag_log(f"[SLOW] {view.session_id}: connection closed, "
                      f"{len(view.waiting)} frames of {view.waiting.bytes} bytes waited")
            # Nobody gets them any more, and the sending task keeps the view until the client
            # reads or goes away.
            view.waiting = Waiting()
            self.leave(connection)
            self._spawn(self._close(connection))
        return True

    async def _send_to(self, connections: List[WebSocket], message: dict,
                       recorded: Optional[Recorded], lane: str) -> int:
        """Send one frame to these connections, chosen in the moment it was recorded. Each is
        asked right before its own send (`_held`): while a slow one is served, another can open
        the chat and have the frame in its replay. Returns how many got it."""
        text, sent = json.dumps(message), 0
        for connection in connections:
            if self._held(connection, message, recorded):
                continue
            try:
                await connection.send_text(text)
                sent += 1
            except Exception as send_err:
                # Log send failures so we can diagnose proxy relay issues
                _diag_log(f"[SEND_FAIL] {lane} type={message.get('type')} err={send_err}")
                self.leave(connection)
        return sent

    # ═══════════════════════════════════════════════════════════════════════════
    # BROADCASTING (Session-Scoped)
    # ═══════════════════════════════════════════════════════════════════════════

    async def broadcast(self, message: dict):
        """Broadcast a message to all connected clients (global).

        Every global lane ends here: `push_update`, a frame without a chat, and an internal
        post without an address. So this is the one place that refuses the types that belong
        to a chat, a room or an account (`_NEVER_BROADCAST`), whoever sends them."""
        if message.get("type") in _NEVER_BROADCAST:
            append_domain_log("webui", f"[DROP] {message.get('type')} with no address")
            return
        disconnected = []
        for connection in self.active_connections:
            try:
                await connection.send_text(json.dumps(message))
            except Exception:
                disconnected.append(connection)
        
        for conn in disconnected:
            self.leave(conn)

    async def broadcast_to_session(self, session_id: str, message: dict):
        """
        Broadcast a message only to clients subscribed to a specific session.
        """
        if not session_id:
            return await self.broadcast(message)

        message['sessionId'] = session_id  # Ensure sessionId is always present
        # Recorded BEFORE it is sent, on the loop that also builds the replay: a live frame
        # a viewer already got is then always contained in a replay sent after it.
        recorded = self.record_live(session_id, message)
        # Send ONLY if connection is explicitly subscribed to this session.
        # This ensures privacy and prevents "message leakage" to new connections.
        targets = [c for c in self.active_connections
                   if self.connection_sessions.get(c) == session_id]
        sent_count = await self._send_to(
            targets, message, recorded, f"broadcast_to_session({session_id})")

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
                f"subs={list(self.connection_sessions.values())} of={len(targets)} "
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
        recorded = self.record_live(session_id, message)
        owner = str(owner_scope).strip() if owner_scope else ""

        def _is_owner(connection) -> bool:
            conn_user = self.connection_users.get(connection)
            return bool(owner) and conn_user is not None and str(conn_user).strip() == owner
        await self._send_to(
            [c for c in self.active_connections
             if self.connection_sessions.get(c) == session_id or _is_owner(c)],
            message, recorded, f"broadcast_to_session_and_owner({session_id})")

    def record_live(self, session_id: Optional[str], message: dict) -> Optional[Recorded]:
        """Record one event of a chat for its replay (`live_view`); None when the record does not
        have it. Never raises: the record is a view aid, and a failure in it must not cost the
        live event its delivery."""
        try:
            return self.live_view.record(session_id, message)
        except Exception as exc:
            _diag_log(f"[LIVE_VIEW] record failed type={message.get('type')} err={exc}")
            return None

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
        """The turn left the queue: its live record goes, because the stored transcript has it
        now, or it was dropped and never will be. Never raises."""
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

    async def broadcast_to_user(self, user_id: str, message: dict,
                                recorded: Optional[Recorded] = None):
        """
        Broadcast a message only to clients authenticated as a specific user. `recorded`: what
        `record_live` said of an event of a chat, for a connection that opens that chat now.
        """
        target_id = str(user_id or "").strip()
        if not target_id:
            return
        await self._send_to(
            [c for c in self.active_connections
             if str(self.connection_users.get(c) or "").strip() == target_id],
            message, recorded, "broadcast_to_user")

    # ═══════════════════════════════════════════════════════════════════════════
    # PUBLIC API (for Agent/TUI to call)
    # ═══════════════════════════════════════════════════════════════════════════

    def update_status(self, status: str, session_id: str = None):
        """Update agent status (idle, thinking, etc)."""
        self.latest_state["status"] = status
        self._push_session_update(session_id, {"type": "status_update", "status": status})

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

    def emit_stats(self, stats: dict, session_id: str = None):
        """Emit context/token statistics."""
        self.last_stats = stats
        self._push_session_update(session_id, {
            "type": "stats",
            "stats": stats
        })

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

    def _room_turn_now(self) -> Tuple[Optional[str], Optional[str]]:
        """`(room_id, acting_scope)` of the room turn the frame being sent belongs to: the
        stamp's room and account for a frame made from an agent event (`_LISTENER_ROUTE`; no
        room is no room turn), else the agent the server registered, for the callers that
        still send directly. Either value may be None or blank; the callers test them."""
        route = _LISTENER_ROUTE.get()
        if route is not None:
            return route
        agent = getattr(self, "agent_instance", None)
        room_turn = getattr(agent, "_room_turn", None)
        room = room_turn.get("room_id") if isinstance(room_turn, dict) else None
        return room, getattr(agent, "_current_user_scope_id", None)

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
        the honest fallback. For a frame made from an agent event the producing agent's
        turn is the event's stamp (`_room_turn_now`), not the agent the server registered.

        One answer for both lanes on purpose: the bridge and the in-process push each
        had their own copy of this decision, and two copies of a routing rule are two
        chances for one of them to keep sending to the wrong person.
        """
        room_id = str(room_id or "").strip()
        if not room_id:
            return None
        turn_room, turn_scope = self._room_turn_now()
        if str(turn_room or "").strip() == room_id:
            acting = str(turn_scope or "").strip()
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
            # The room turn is the event's own for a frame made from an agent event
            # (`_room_turn_now`), the registered agent's for a direct call.
            turn_room, room_scope = self._room_turn_now()
            if turn_room and room_scope:
                data['roomId'] = str(turn_room)
                # The room lane bypasses broadcast_to_session; the chat's record must not.
                recorded = self.record_live(session_id, data)
                loop = self._get_dispatch_loop()
                if loop:
                    asyncio.run_coroutine_threadsafe(
                        self.broadcast_to_user(str(room_scope), data, recorded),
                        loop
                    )
                else:
                    # Same stale-loop fallback the session path keeps; the stamp
                    # travels in the payload either way.
                    self._http_fallback_push(data)
                return
            # No live marker: delegated workers run AFTER the turn that ordered
            # them. The task record is the durable source for the same routing.
            route = (None if data.get('type') in CHAT_ONLY_EVENTS
                     else self.room_route_for_session(session_id))
            if route:
                data['roomId'] = route[0]
                recorded = self.record_live(session_id, data)
                loop = self._get_dispatch_loop()
                if loop:
                    asyncio.run_coroutine_threadsafe(
                        self.broadcast_to_user(route[1], data, recorded),
                        loop
                    )
                else:
                    # Posted without the room: the endpoint resolves the same task route
                    # and sends to the chat's owner. A room stamp would make it send to the
                    # room's audience instead, which is another account when the chat's
                    # task names a room that account hosts.
                    self._http_fallback_push(
                        {k: v for k, v in data.items() if k != 'roomId'})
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
            # own. Only a PROVEN room tenant narrows the send. Without one the
            # global lane is left, which refuses what belongs to a chat, a room or an
            # account (`_NEVER_BROADCAST`).
            room_hint = str(data.get("roomId") or "").strip()
            if not room_hint:
                room_hint = str(self._room_turn_now()[0] or "").strip()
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
            if room_hint and _LISTENER_ROUTE.get() is not None:
                # A frame of an agent event whose room has no tenant that can be proven
                # (deleted, unreadable) reaches nobody, as a live view of such a room does:
                # the global lane would show one account's work to every account.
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
            send("/api/subagent/stream", data, timeout=0.5, base=base)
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
    loop's own thread.

    Named boundary, why the engine's download loop does not use this one: the maintenance
    broadcast is its only caller, and it belongs to the web interface. The download's
    progress loop (``model_download_state.start_download_progress``) has a stop of its own
    with a different contract: it returns the thread still inside a publish, so the download
    can publish its end after that event (``downloading``). One shared helper would be earned
    by a third broadcast loop in the engine; today there is none."""
    import threading

    def stop() -> None:
        stop_evt.set()
        if thread is not threading.current_thread():
            thread.join(timeout)

    return stop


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
    from vaf.core.connection_failure import error_chain
    try:
        from requests.exceptions import ConnectTimeout
        from urllib3.exceptions import NewConnectionError
    except ImportError:              # pragma: no cover - requests is a hard dependency
        return isinstance(exc, ConnectionRefusedError)
    if isinstance(exc, ConnectTimeout):
        return True
    return any(isinstance(cause, (ConnectionRefusedError, NewConnectionError))
               for cause in error_chain(exc))


# What the browser shows of an agent's work arrives as the agent's events, not as calls from
# the engine: this listener hears every agent of the process (`vaf.add_event_listener`) and
# turns the UI events into the frames this manager always sent, with the same arguments, so
# every addressed frame is byte for byte what it was. That covers the tool cards and the
# context panels, the files and documents a tool announces (`vaf.announce_file`,
# `vaf.announce_document`), the account and chat signals of VAF's stores and loops (the
# lists a screen refetches (`vaf.announce_change`), the bell, the speaker question, the
# memory snippets, the learning banner, the unread mark and a held draft), the live views
# of the sub-agents and the browsers (`progress.VAF_LIVE_VIEW_TYPES`), which a sub-agent child
# relays to the server (`parent_relay.relay`), the output block of a sub-agent result the
# runner's drain delivered (`subagent_output`), the session view commands (the Workflow
# Runtime panel, the document panel and a piped sub-agent's output lines,
# `_VIEW_COMMAND_FRAMES`), and the chat turn: its text per round, a
# standalone bubble, the retraction, the turn's end, the context figures, the local
# model's state and the terminal's turn state, the drain's summary included, VAF's
# narration lines for a chat's step list (`new_log`, vaf/core/narration.py), the machine's model
# downloads, and the task queue's word that a chat turn left it, which also clears the chat's
# live record (`turn_left_queue`, vaf/core/task_queue.py). The type and
# field names are the wire's own (vaf/core/agent_events.py), so the mapping adds routing and
# nothing else, and the set it maps is the framework's (`vaf.UI_EVENT_TYPES`), not a copy
# kept here. Every frame made here is routed by the event's stamp: a room turn is the
# producing agent's (`_LISTENER_ROUTE`), never the agent the server registered. Registered
# once, at import: the server imports this module at start, and every CLI lane that runs
# tools installs it first (vaf/cli/web_listener.py). A module function rather than a method, so
# the singleton is looked up per event and a test that replaces `get_web_interface` is
# honoured.
_LIVE_VIEW_FRAMES = VAF_LIVE_VIEW_TYPES
# The frames of a chat turn (vaf/core/agent_events.py, "a chat turn") that carry or change a
# chat's text: without a chat and without a room they belong to no person and go nowhere.
# `stats` and `model_state` without either are the machine's own figures, for every
# connection.
_CHAT_TEXT_FRAMES = frozenset({"agent_message_update", "agent_message_append",
                               "clear_last_assistant", "message_complete"})
# What belongs to a chat, a room or an account and is never sent to every connection: without
# one it goes nowhere (`WebInterfaceManager.broadcast`). A tool card carries the name, the input
# and the result of a tool. A card and a checkpoint go nowhere even when the event names an
# account: a page takes a frame without a chat for the chat on screen, so a background step would
# be drawn into another conversation, or the wrong chat's copy dropped. A held draft's signal
# carries no text and only says "look again", so it goes to the account (`_deliver_frame`).
_NEVER_BROADCAST = _CHAT_TEXT_FRAMES | {"tool_update", "context_checkpoint", "outbound_held"}
# What a chat's panels are told to show (vaf/core/agent_events.py, "session view commands"):
# the Workflow Runtime panel, the document panel (the attachment list, an edit in the editor,
# the learning cursor) and a piped sub-agent's output lines. An ordered stream (a workflow's
# start, its steps, its lines, its end), so never relayed: the relay's two workers can swap two
# posts. A process without the server loop reaches the server through
# `_push_session_update`'s synchronous fallback, which keeps the order.
_VIEW_COMMAND_FRAMES = frozenset({"workflow_start", "workflow_update", "workflow_output_stream",
                                  "workflow_done", "workflow_created", "workflows_list",
                                  "sidebar_documents_set", "editor_apply_edit",
                                  "cursor_animation", "subagent_output_stream"})
# The machine's model downloads (`model_download_state.downloading`): the download banner of
# every connection, like `model_state`.
_MODEL_DOWNLOAD_FRAMES = frozenset({"model_download_progress", "model_download_done"})
_FILE_FRAMES = ("file_created", "document_ready")
# One account's frames: to that account's connections only, and nowhere without an account.
_ACCOUNT_FRAMES = frozenset({"real_context_payload", "cross_chat_hints", "inbox_changed",
                             "rooms_changed", "calendar_changed", "app_room_changed",
                             "notification", "speaker_confirm_pending", "rag_results"})
# The field a frame shows: without it (the masking withheld the event) there is nothing to
# show, so nothing is sent.
# The live views are merged shallowly by the page, so an empty `*_state` or `subagent_update`
# changes nothing and is sent as always; a frame or a step line without its content is not.
# A retraction whose `round` was withheld retracts nothing: shown text is kept, never erased by
# a guess at which bubble it meant. `message_complete` has no required field: it always closes
# the turn, with no text when the masking withheld it. A view command without its field would
# do harm rather than nothing: an attachment list without `contents` clears the panel.
_REQUIRED_FIELD = {"notification": "notification", "speaker_confirm_pending": "confirmId",
                   "rag_results": "sources", "memory_learning": "status",
                   "subagent_output": "output", "new_log": "entry",
                   "browser_frame_update": "frame", "browser_step_update": "line",
                   "agent_message_update": "content", "agent_message_append": "content",
                   "clear_last_assistant": "round", "stats": "stats", "model_state": "loaded",
                   "status_update": "status",
                   "workflow_start": "workflowId", "workflow_update": "stepId",
                   "workflow_output_stream": "line", "workflow_done": "workflowId",
                   "workflow_created": "workflow_id", "workflows_list": "workflows",
                   "sidebar_documents_set": "contents", "editor_apply_edit": "newText",
                   "cursor_animation": "phase", "subagent_output_stream": "line"}


def _deliver_file_frame(web, payload: dict) -> None:
    """A file or document frame to the chat's browsers. In the server process the frame is
    pushed here. Any other process (a sub-agent, the terminal) has no browser of its own and
    posts the frame to the server's /api/workflow/update, which delivers it there. The record
    of a created file on its chat is not this listener's: `announce_file` writes it, from the
    path as written, before the event is masked."""
    session_id = payload["sessionId"]
    if getattr(web, "_server_loop", None):
        web._push_session_update(session_id, payload)
        return
    # Deliberately not paused by LOCAL_API_DOWN: the server displays it, and a notice
    # skipped while the pause holds is a chip nobody sees live.
    post("/api/workflow/update", payload, timeout=1)


def _deliver_live_view(web, payload: dict, event) -> None:
    """A live view (``progress.VAF_LIVE_VIEW_TYPES``) to the browsers that watch its chat or
    its room, or, in a sub-agent child, to the server that has them.

    Contract, each choice against its failure mode:

    - ``in_subagent_process()`` is read on EVERY event and never cached:
      ``VAF_IN_SUBAGENT_TERMINAL`` is set and cleared INSIDE a live process by the workflow
      CLI and by the headless runner's leak guard, so the transport is a property of the
      moment, not of the listener.
    - The two branches attach ``sessionId`` differently on purpose. The relay stamps it here,
      only when there is a chat; the local branch leaves it to ``_push_session_update``,
      which mutates the payload in place. Both end with the key on the wire, which is what
      every frontend handler's cross-session filter tests.
    - In a child the ordering room rides beside the session (``VAF_ROOM_ID``): a room turn
      can spawn a child with NO session (the runner's room frame binds no chat), and the
      server's endpoint routes by room when the session cannot carry the event to anybody.
      The event's own room (the producing agent's room turn) stands in when the process has
      none: the workflow engine raises the child flag inside the server for an in-process
      step, where a room turn's agent can produce the view. The endpoint proves the room, and
      one it cannot prove without a chat reaches nobody.
    - A view with neither a chat nor a room goes NOWHERE: not relayed unaddressed (the
      endpoint broadcasts those), and locally not to ``push_update``, which reaches every
      connection of every account. A browser run without a chat would otherwise show one
      person's screenshots to everyone. Locally a chatless view reaches a room only when
      the event's room proves a tenant (``room_audience``). That room is the producer's
      stamp, as for every frame this listener makes (``_LISTENER_ROUTE``); a producer thread
      that lost the producer context sends nothing rather than taking the registered agent's
      room.
    - The relay is fire-and-forget (``parent_relay.relay``): the browser loop runs inside an
      asyncio loop and the research agent inside an SSE parse loop, so a synchronous POST
      would stall the agent and not merely the view.
    """
    session = str(event.session_id or "").strip()
    if in_subagent_process():
        # One reading of the address with the endpoint (``parent_relay.address``): a blank
        # stamp is no address, and what is relayed is stripped.
        own_session, own_room = address(payload)
        session = session or own_session
        room = (own_room or os.environ.get("VAF_ROOM_ID", "").strip()
                or str(event.room_id or "").strip())
        for key, value in (("sessionId", session), ("roomId", room)):
            if value:
                payload[key] = value
            else:
                payload.pop(key, None)
        if session or room:
            relay(payload)
        return
    _deliver_to_chat_or_room(web, payload, event)


def _deliver_to_chat_or_room(web, payload: dict, event) -> None:
    """``payload`` to the browsers of the event's chat, else of its room's proven tenant,
    else to nobody: the local half of a live view, and the whole of a session view command.
    The chat goes through ``_push_session_update`` (its room lanes, and without a server
    loop its synchronous fallback to the server)."""
    session = str(event.session_id or "").strip()
    if session:
        web._push_session_update(session, payload)
        return
    # The room's proven tenant, asked once and sent to directly: through
    # _push_session_update(None, ...) the room would be asked again, and an answer that
    # changed in between would take that method's global lane. Without a dispatch loop the
    # frame is dropped (push_update_to_user has no HTTP fallback): a chatless room view comes
    # from the runner inside the server, which has the loop.
    room = str(event.room_id or "").strip()
    scope = web.room_audience(room) if room else None
    if scope:
        web.push_update_to_user(scope, dict(payload, roomId=room))


# The step-line window per audience (`_take_log_window`): the monotonic time of the last line
# each audience was sent. Above `_LOG_WINDOWS_PRUNE_AT` keys, the keys whose window has passed
# are dropped first, so the store holds the audiences of the last window plus fewer than that
# many older ones.
_log_windows: Dict[Tuple[str, ...], float] = {}
_log_windows_lock = threading.Lock()
_LOG_WINDOWS_PRUNE_AT = 512


def _take_log_window(key: Tuple[str, ...]) -> bool:
    """Whether the audience ``key`` may be sent a line now, and if so, its window starts. The
    clock is read under the lock, after the audience was resolved (a room's owner may be a
    disk read), so the window starts at admission; check and record are one step, so two
    threads never both take one window. A monotonic clock, so a wall clock stepped back
    blocks no line."""
    with _log_windows_lock:
        now = time.monotonic()
        last = _log_windows.get(key)
        if last is not None and now - last < LOG_PUSH_THROTTLE_SEC:
            return False
        if len(_log_windows) >= _LOG_WINDOWS_PRUNE_AT:
            for old in [k for k, t in _log_windows.items() if now - t >= LOG_PUSH_THROTTLE_SEC]:
                del _log_windows[old]
        _log_windows[key] = now
        return True


def _admit_step_line(*, session: str = "", room: str = "", scope: str = "") -> bool:
    """Whether a narration line (``new_log``) for this audience may be sent now; if so, the
    audience's window starts. The audience is where the line goes: a room's view of the
    account it is sent to (``room`` and that ``scope``), else its chat (``session``), else
    every connection of an account (``scope`` alone). Keyed by that, a room turn's chat line
    and a chatless line of the same room share one window, and two accounts in one room
    have one each. Nothing for an audience of nobody.

    Named boundary: the store is per process. A line is admitted once, by the process that
    produced it; a sub-agent child posts what it admitted to ``/api/subagent/stream``, and
    the server delivers it without admitting it again. Admitting twice dropped lines that
    passed the first time: the server's own post while its loop is gone took its window here
    and was refused at its endpoint, and a child's lines admitted 0.35 s apart arrive a few
    milliseconds closer. Admitting only at the server would make every line of a child a
    post. So a chat fed by the server and by a child can get one line per window from
    each."""
    session, room, scope = (str(v or "").strip() for v in (session, room, scope))
    if room and scope:
        key: Tuple[str, ...] = ("room", room, scope)
    elif session:
        key = ("chat", session)
    elif scope:
        key = ("account", scope)
    else:
        return False
    return _take_log_window(key)


def _step_line_can_leave(web, *, chat: bool) -> bool:
    """Whether a line sent now can leave this process, checked before it takes a window: a
    window taken by a line that goes nowhere would drop the first line that could go. The
    server's loop sends every lane; without it only a chat line has the post to the server,
    unless that post is paused after a failed connect (`LOCAL_API_DOWN`)."""
    if web._get_dispatch_loop() is not None:
        return True
    return chat and not LOCAL_API_DOWN.is_down(internal_api_base())


def _deliver_log_line(web, data: dict, event) -> None:
    """One narration line (``new_log``, ``vaf.core.narration``) to the step list of its chat,
    else to the browsers of its room's proven tenant, else to every connection of its account,
    else to nobody: a line names search queries, file names and tool output, so one that
    belongs to no person is never broadcast. At most one line per ``LOG_PUSH_THROTTLE_SEC`` per
    audience (`_admit_step_line`), so one busy chat does not silence the others; a line inside
    its audience's window is dropped, never replayed, and a line that reaches nobody or cannot
    leave the process is not sent and takes no window. The chat goes through
    ``_push_session_update`` (its room lanes, and in a process without the server loop the
    synchronous post to the server)."""
    entry = data.get("entry")
    if not isinstance(entry, dict):
        return
    frame = {"type": "new_log", "entry": dict(entry)}
    session = str(event.session_id or "").strip()
    room = str(event.room_id or "").strip()
    account = str(event.user_scope_id or "").strip()
    if session:
        if not _step_line_can_leave(web, chat=True):
            return
        # A room turn's line: `_push_session_update` sends it to the room's view of the acting
        # account (`_room_turn_now` is this event's room and account), the audience a chatless
        # line of that room reaches too, so the two share that window.
        turn = (room, account) if room and account else ("", "")
        if _admit_step_line(session=session, room=turn[0], scope=turn[1]):
            web._push_session_update(session, frame)
        return
    scope = web.room_audience(room) if room else None
    if scope:
        if _step_line_can_leave(web, chat=False) and _admit_step_line(room=room, scope=scope):
            web.push_update_to_user(scope, dict(frame, roomId=room))
        return
    if (account and _step_line_can_leave(web, chat=False)
            and _admit_step_line(scope=account)):
        web.push_update_to_user(account, frame)


def _deliver_agent_event(event) -> None:
    """One agent event as the frame the browser expects; every other type is not this
    listener's (the confirmation dialog has its own lane). For the whole delivery the room
    lane reads the event's room and account (`_LISTENER_ROUTE`), reset on every exit. Never
    raises."""
    event_type = getattr(event, "type", None)
    # The framework's vocabulary, every type `publish` carries for a UI (`vaf.UI_EVENT_TYPES`):
    # this listener maps all of them and nothing else. `coder_output` is among them and sends no
    # frame.
    if not isinstance(event_type, str) or event_type not in UI_EVENT_TYPES:
        return
    token = _LISTENER_ROUTE.set((getattr(event, "room_id", None) or None,
                                 getattr(event, "user_scope_id", None) or None))
    try:
        _deliver_frame(event_type, event)
    finally:
        _LISTENER_ROUTE.reset(token)


def _deliver_frame(event_type: str, event) -> None:
    try:
        data = event.data
        web = get_web_interface()
        if event_type == "tool_update":
            # No session falls to the event's room; without one the card goes nowhere
            # (`_NEVER_BROADCAST`).
            web.emit_tool_update(data["subType"], data["name"], data["toolId"],
                                 data=data.get("data"), session_id=event.session_id,
                                 aborted=data.get("aborted"))
        elif event_type == "context_status":
            # The gauge belongs to one chat: without one there is no tab to show it in.
            if event.session_id:
                web._push_session_update(event.session_id, {"type": event_type, **data})
        elif event_type == "context_checkpoint":
            web._push_session_update(event.session_id, {"type": event_type, **data})
        elif event_type in _FILE_FRAMES:
            # A file belongs to one chat, and a frame without its path (the masking withheld
            # the event) shows nothing: neither is sent anywhere.
            if event.session_id and data.get("filePath"):
                _deliver_file_frame(web, {"type": event_type, "sessionId": event.session_id,
                                          **data})
        elif event_type in _CHAT_TEXT_FRAMES and not (event.session_id or event.room_id):
            return
        elif event_type in _REQUIRED_FIELD and _REQUIRED_FIELD[event_type] not in data:
            return
        elif event_type == "new_log":
            _deliver_log_line(web, data, event)
        elif event_type in _LIVE_VIEW_FRAMES:
            # A state key `type` overrides the event's, as the views always sent it.
            _deliver_live_view(web, {"type": event_type, **data}, event)
        elif event_type in _VIEW_COMMAND_FRAMES:
            # Never relayed, also not from a sub-agent child: the commands are an ordered
            # stream, and the relay's two workers may swap two posts. Without a server loop
            # `_push_session_update` posts synchronously, in publish order.
            _deliver_to_chat_or_room(web, {"type": event_type, **data}, event)
        elif event_type in _ACCOUNT_FRAMES:
            # The prompt X-ray, another chat's text, the lists a screen refetches, the bell,
            # the speaker question and the memory snippets: to the account's connections
            # only, and nowhere without an account - never to a chat, never a broadcast.
            if event.user_scope_id:
                web.push_update_to_user(event.user_scope_id, {"type": event_type, **data})
        elif event_type == "session_unread":
            # Every connection of every account, as the mark always went; a browser ignores
            # a chat that is not in its list. Narrowing it to the chat's account is open.
            if event.session_id:
                web.push_update({"type": "session_unread", "sessionId": event.session_id})
        elif event_type in ("memory_learning", "subagent_output"):
            # The learning banner belongs to the chat that was compacted, and a sub-agent
            # result's output block to the chat its record names: without a chat neither goes
            # anywhere. Not a live view: a block is appended, never merged, and no sub-agent
            # child publishes one, so nothing is relayed.
            if event.session_id:
                web._push_session_update(event.session_id, {"type": event_type, **data})
        elif event_type == "outbound_held":
            # To its chat, or to the room of a room turn, which has no chat; else to the
            # person's screens, and nowhere without an account.
            if event.session_id or event.room_id:
                web._push_session_update(event.session_id, {"type": event_type, **data})
            elif event.user_scope_id:
                web.push_update_to_user(event.user_scope_id, {"type": event_type, **data})
        elif event_type == "agent_message_update":
            web.emit_agent_message(role=data.get("role", "assistant"), content=data["content"],
                                   session_id=event.session_id, round=data.get("round"),
                                   answer=data.get("answer"))
        elif event_type == "agent_message_append":
            web.emit_agent_message_append(content=data["content"], session_id=event.session_id,
                                          role=data.get("role", "assistant"),
                                          kind=data.get("kind"))
        elif event_type == "clear_last_assistant":
            # A run nobody watches only ever appends: the newest bubble of the chat a person
            # has open is their own earlier answer, never this run's.
            if not event.background:
                web.emit_clear_last_assistant(event.session_id, round=data["round"])
        elif event_type == "message_complete":
            web.emit_message_complete(data.get("content", ""), session_id=event.session_id)
        elif event_type == "stats":
            web.emit_stats(data["stats"], session_id=event.session_id)
        elif event_type == "model_state" or event_type in _MODEL_DOWNLOAD_FRAMES:
            # The machine's model and its downloads: every connection, as they always went.
            web.push_update({"type": event_type, **data})
        elif event_type == "turn_left_queue":
            # The live record first: a view that opens the chat from here on is built without
            # this turn. Then the chat's viewers hear it (`CHAT_ONLY_EVENTS`): a turn that was
            # dropped while it waited has no other word, and a client counts its messages by it.
            if event.session_id:
                web.turn_left_queue(event.session_id, data.get("turnId"))
                if "dropped" in data:
                    web._push_session_update(event.session_id, {"type": event_type, **data})
        elif event_type == "status_update":
            # A turn state belongs to one chat (the terminal names its turn's): without a
            # chat it would reach every connection, so it is not sent.
            if event.session_id:
                web.update_status(data["status"], session_id=event.session_id)
    except Exception as exc:
        append_domain_log("webui", f"agent event {event_type} not delivered: {exc}")


def _chat_in_view(user_scope_id: str) -> Optional[str]:
    """The chat account ``user_scope_id`` has open in a browser, else None: among that
    account's connections whose chat the account OWNS (``_session_owner_scope``), the one that
    subscribed last. Both sides read a missing account as the local admin's, the rule every
    ownership reader applies: a task without an account, a connection without a user and a
    chat without an owner are the local admin's. The owner check is the isolation: an admin
    may open another account's chat, and a result written for the admin must not land in it.
    Registered as the port's chat-in-view resolver (``agent_events.set_chat_in_view_resolver``);
    the manager is looked up per call."""
    wi = get_web_interface()
    if not (wi and wi.connection_sessions):
        return None
    from vaf.core.config import get_local_admin_scope_id
    admin = str(get_local_admin_scope_id() or "")
    account = str(user_scope_id or "") or admin
    if not account:
        return None
    recency = getattr(wi, "connection_subscribed", None) or {}
    owners: Dict[str, Optional[str]] = {}
    best, best_rank = None, None
    for index, (ws, chat) in enumerate(list(wi.connection_sessions.items())):
        if (str(wi.connection_users.get(ws) or "") or admin) != account:
            continue
        if chat not in owners:
            owners[chat] = wi._session_owner_scope(chat)
        if owners[chat] != account:
            continue
        rank = (recency.get(ws, 0), index)
        if best_rank is None or rank > best_rank:
            best, best_rank = chat, rank
    return best


def _load_control_model() -> None:
    """Load the local model through the agent the server registered (``register_agent``, the
    runner's worker 1): nothing without one, and nothing unless it runs the local provider.
    Registered as the Composer's model loader (``composer_lane.set_local_model_loader``); the
    manager is looked up per call."""
    agent = getattr(get_web_interface(), "agent_instance", None)
    if agent is None or getattr(agent, "provider", "local") != "local":
        return
    agent.load_model(skip_download_check=True)


add_event_listener(_deliver_agent_event)
set_chat_in_view_resolver(_chat_in_view)
set_local_model_loader(_load_control_model)
