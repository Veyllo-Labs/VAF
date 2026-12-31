# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The running service as the attached terminal app meets it, without a server.

`FakeService` has the surface `ServiceBridge` uses of a `ServiceSocket` (`send(type,
**fields)`, `recv(timeout)`, `close()`) and answers the way `websocket_endpoint` in
vaf/harness/web_server.py does for the frames a test sends: `new_session` with the new chat
stored at once, a chat list and an empty `history_update`, `load_session` with the chat's `history_update` (its
waiting messages with their turns, and whether any is left; or an `error`: `access_denied`, `not_found`,
`failed`), `get_sessions` with the list, `chat` with `chat_queued` (the turn the message
became), `stop_generation` with `generation_stopped` and one `turn_left_queue` per turn it
dropped (or `access_denied`), `get_tools` with `tools_list` (`tools`), `get_models` with
`models_list` (`models`), `restore_context` with `context_restore` (`busy` while a turn of the chat
runs or waits). A refusal names the client type it answers (`command`), as the
server does; `legacy=True` plays a service started before that field, before `chat_queued` and
before the `turn_left_queue` frame: it sends none of the three, no `live` with a chat, and does not know
`restore_context` (`unknown_type`). A test pushes any other frame
with `push`, which names a turn frame's turn as the server does (`turnId`): the chat's oldest
waiting message, which counts as running from then on, else a turn of a browser's.
`subscribed` is the chat the connection gets the frames of: a load that is answered, a new chat
and a message the service takes move it, a refused or failed one does not (`unloadable`: chats
whose load is answered `failed`; `unanswered`: chats a load of which is answered nothing, as by a
service started before it answered every load). With `hold` the frames sent wait until `serve()`
handles the next one, so a test decides when the service gets to it; `delete_session` is then
answered too. `store_files=False` stores no chat file for a new chat.
`save_config` is answered as the server does, its keys written with `Config.set` first
(`save_error`: refused with that text; `save_drops`: success without writing anything, as for an
account that may not change them).
`successor` is the next connection over the same chats: to the same process, with its queue
(`running`), or to a new one, whose queue is empty. `store` is the runner's end of a
turn: the message and its answer go into the chat, stamped now and with the turn's id.
`ask` opens a confirmation in a chat, which its viewers get at once and a load of the chat brings
again; `gate_response` answers it (`gate_decision`), or nothing that is open (`gate_expired`);
`decide` answers it from elsewhere. `press` is a key of a person who has read the question.
`live` is what the chat's running turn did so far, sent as `live_replay` behind every loaded
chat's `history_update`; `job` is the machine-level job `get_maintenance_status` names.
`greeting` is what a `ServiceSocket` keeps of the first frame: which optional fields of `chat`
the service takes (`chatFields`), none of them with `legacy=True`.
`Recorder` is an events object that records every call.

Not a test module: tests import it (`from attach_harness import FakeService, Recorder`), like
auth_harness.
"""
from __future__ import annotations

import queue
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from vaf.harness.ws_protocol import PROTOCOL_VERSION

_CLOSED = object()
# The frames the server stamps with the turn they belong to.
_TURN_FRAMES = ("agent_message_update", "tool_update", "message_complete")


class FakeService:
    def __init__(self, chats: Optional[Dict[str, List[dict]]] = None, *,
                 denied: tuple = (), new_id: str = "web_chat-new-0001",
                 autoload: Optional[str] = "web_chat-auto-0009",
                 autoload_messages: Optional[List[dict]] = None,
                 legacy: bool = False, store_files: bool = True) -> None:
        self.sent: List[Dict[str, Any]] = []
        self.legacy = legacy
        # What `generation_stopped` says about the chat's sub-agents.
        self.subagents_kept = False
        self.chats = dict(chats or {})
        self.denied = set(denied)
        self.new_id = new_id
        self._inbox: "queue.Queue" = queue.Queue()
        self.closed = threading.Event()
        self.send_fails = False
        self.titles: Dict[str, str] = {}
        # The answer to `get_tools`: `tool_list_entry` dicts, and an error when set.
        self.tools: List[Dict[str, Any]] = []
        self.tools_error = ""
        # The answer to `get_models`.
        self.models: List[Any] = []
        # The files of the chats `new_session` stored, removed with the connection.
        self._stored: list = []
        # Called with every frame sent, after the service's answer was queued: a test plays
        # the reader thread finishing something while `send` has not returned yet.
        self.on_send = None
        # Frame types the service answers nothing for.
        self.silent: set = set()
        # The chat whose frames this connection gets, the chats whose load fails, and those
        # whose load an older service does not answer.
        self.subscribed = autoload or ""
        self.unloadable: set = set()
        self.unanswered: set = set()
        # Whether frames wait for `serve()`, and those that wait.
        self.hold = False
        self.waiting: List[Dict[str, Any]] = []
        self.store_files = store_files
        self.save_error = ""
        self.save_drops = False
        self._new_made = 0
        # The messages of each chat that have not ended, as turn ids, the one a worker has
        # taken per chat (a stop does not drop it), and a browser's turn a frame was pushed of.
        self.turns: Dict[str, List[str]] = {}
        self.running: Dict[str, str] = {}
        self._made = 0
        # The account the greeting names.
        self.account: Optional[str] = "ab12cd34"
        # What each turn asked.
        self.texts: Dict[str, str] = {}
        # The live record per chat (its events), and the running maintenance job's frame.
        self.live: Dict[str, List[Any]] = {}
        self.job: Dict[str, Any] = {}
        # The open confirmation per chat, as its frame.
        self.asked: Dict[str, Dict[str, Any]] = {}
        if autoload:
            self._connected(autoload, autoload_messages)

    def _connected(self, autoload: str, messages: Optional[List[dict]] = None) -> None:
        """What every connection gets first: the list, the newest chat (autoLoad); for an
        account with no chat the service creates an empty one (`messages=[]`)."""
        if messages is None:
            messages = [{"role": "user", "content": "not this chat"}]
        self.subscribed = autoload
        self.push({"type": "session_list", "sessions": self.rows()})
        self.push({"type": "history_update", "sessionId": autoload, "autoLoad": True,
                   "live": False, "messages": list(messages)})

    @property
    def greeting(self) -> Dict[str, Any]:
        """As the server greets a connection from this machine."""
        first: Dict[str, Any] = {"type": "auth_state", "authenticated": True,
                                 "accountId": self.account, "protocolVersion": PROTOCOL_VERSION}
        return first if self.legacy else dict(first, chatFields=["atFiles", "workFolder"])

    def rows(self) -> List[dict]:
        return [{"id": sid, "title": self.titles.get(sid, f"Chat {sid[-4:]}"),
                 "date": "2026-12-01T10:00:00",
                 "messageCount": len(msgs), "source": None, "kind": "chat"}
                for sid, msgs in self.chats.items()]

    def push(self, frame: Dict[str, Any]) -> None:
        if frame.get("type") in _TURN_FRAMES and "turnId" not in frame:
            sid = str(frame.get("sessionId") or "")
            frame = dict(frame, turnId=self.take(sid))
            if frame["type"] == "message_complete":
                self.end(sid)
        self._inbox.put(frame)

    def successor(self, *, running: bool = False, **changes: Any) -> "FakeService":
        """What the terminal's next connection opens (module docstring). `changes`: its
        attributes. This one stays open until the test closes it."""
        after = FakeService(self.chats, denied=tuple(self.denied), new_id=f"{self.new_id}-r",
                            legacy=self.legacy, store_files=False, autoload=None)
        after.chats, after.titles, after.texts = self.chats, self.titles, dict(self.texts)
        after.unloadable, after.unanswered = self.unloadable, self.unanswered
        after._made = self._made + 100
        if running:
            after.asked = self.asked
            after.live = {sid: list(events) for sid, events in self.live.items()}
            after.turns = {sid: list(turns) for sid, turns in self.turns.items()}
            after.running = dict(self.running)
        for name, value in changes.items():
            setattr(after, name, value)
        after._connected("web_chat-auto-0009")
        return after

    def store(self, sid: str, answer: str = "done", *, turn: str = "", asked: str = "") -> str:
        """The chat's running turn (or `turn`, a browser's) ends and is stored. Returns it."""
        turn = turn or self.take(sid)
        stamp = datetime.now().isoformat()
        self.chats[sid] = [*self.chats[sid], *(
            {"role": role, "content": text, "turnId": turn, "timestamp": stamp}
            for role, text in (("user", asked or self.texts.get(turn, "")), ("assistant", answer))
            if text)]
        self.running[sid] = turn
        self.end(sid)
        return turn

    def ask(self, sid: str, gate_id: str, **fields: Any) -> None:
        self.asked[sid] = {"type": "gate_required", "sessionId": sid, "gate_id": gate_id,
                           "tool": "host_bash", "reason": "runs on the host",
                           "args_preview": gate_id, **fields}
        if self.subscribed == sid:
            self.push(dict(self.asked[sid]))

    def decide(self, sid: str, decision: str = "cancel") -> None:
        gate = self.asked.pop(sid)
        if self.subscribed == sid:
            self.push({"type": "gate_decision", "sessionId": sid, "gate_id": gate["gate_id"],
                       "decision": decision})

    def _turn_id(self) -> str:
        self._made += 1
        return f"turn-{self._made}"

    def take(self, sid: str) -> str:
        """A worker runs a turn of this chat: the one it took, else the oldest message, else
        one a browser started. Returns its id."""
        if sid not in self.running:
            waiting = self.turns.get(sid) or [self._turn_id()]
            self.running[sid] = waiting[0]
        return self.running[sid]

    def end(self, sid: str) -> None:
        """The running turn of this chat is over."""
        turn = self.running.pop(sid, None)
        self.turns[sid] = [t for t in self.turns.get(sid, []) if t != turn]

    def left(self, sid: str, turn: str, dropped: bool = False) -> None:
        """The queue's word that a turn left it."""
        self.push({"type": "turn_left_queue", "sessionId": sid, "turnId": turn,
                   "dropped": dropped})

    def drop_waiting(self, sid: str) -> None:
        """What a Stop of any client does to the chat's waiting turns."""
        waiting = [t for t in self.turns.get(sid, []) if t != self.running.get(sid)]
        self.turns[sid] = [t for t in self.turns.get(sid, []) if t not in waiting]
        if not self.legacy:
            for turn in waiting:
                self.left(sid, turn, dropped=True)

    def denied_frame(self, command: str) -> Dict[str, Any]:
        """The server's `access_denied` for a refused `command` (`error_frame`)."""
        frame = {"type": "error", "code": "access_denied", "message": "Access denied"}
        if not self.legacy:
            frame["command"] = command
        return frame

    def send(self, kind: str, **fields: Any) -> None:
        if self.send_fails:
            raise OSError("the connection is gone")
        if self.closed.is_set():
            raise OSError("closed")
        frame = dict(fields, type=kind)
        self.sent.append(frame)
        if self.hold:
            self.waiting.append(frame)
        else:
            self._answer(kind, fields)
        if self.on_send is not None:
            self.on_send(frame)

    def serve(self) -> bool:
        """The service handles the next frame that waits (`hold`); False when none does."""
        if not self.waiting:
            return False
        frame = self.waiting.pop(0)
        self._answer(frame["type"], frame)
        return True

    def history(self, sid: str) -> Dict[str, Any]:
        """The `history_update` that answers a load of a stored chat."""
        return {"type": "history_update", "sessionId": sid,
                "isActive": bool(self.turns.get(sid)), "live": bool(self.live.get(sid) or self.turns.get(sid)),
                "messages": [*self.chats[sid], *(
                    {"role": "user", "content": self.texts.get(turn, "a message"), "turnId": turn}
                    for turn in self.turns.get(sid, []))]}

    def _answer(self, kind: str, fields: Dict[str, Any]) -> None:
        if kind in self.silent:
            pass
        elif kind == "rename_session":
            sid = fields.get("id")
            if sid in self.denied:
                self.push(self.denied_frame(kind))
            else:
                if sid in self.chats:
                    self.titles[sid] = fields.get("newName")
                self.push({"type": "session_list", "sessions": self.rows()})
        elif kind == "new_session":
            self._new_made += 1
            made = self.new_id if self._new_made == 1 else f"{self.new_id}-{self._new_made}"
            self.chats[made] = []
            self.subscribed = made
            if self.store_files:
                from vaf.core.session import Session, SessionManager
                self._stored.append(Path(SessionManager().save(Session(id=made))))
            self.push({"type": "session_list", "sessions": self.rows()})
            self.push({"type": "history_update", "sessionId": made, "messages": []})
        elif kind == "load_session":
            sid = fields.get("id")
            if sid in self.unanswered:
                pass
            elif sid in self.denied or (self.legacy and sid not in self.chats):
                self.push(self.denied_frame(kind))
            elif sid not in self.chats:
                self.push({"type": "error", "code": "not_found", "command": kind,
                           "message": "This chat does not exist any more."})
            elif sid in self.unloadable:
                self.push({"type": "error", "code": "failed", "command": kind,
                           "message": "This chat's file is there, but VAF cannot read it. "
                                      "VAF's log usually names the reason."})
            else:
                self.subscribed = sid
                self.push(self.history(sid))
                if not self.legacy:
                    self.push({"type": "live_replay", "sessionId": sid,
                               "events": list(self.live.get(sid, []))})
                if sid in self.asked:
                    self.push(dict(self.asked[sid]))
        elif kind == "gate_response":
            sid = fields.get("sessionId")
            if self.asked.get(sid, {}).get("gate_id") == fields.get("gate_id"):
                self.decide(sid, fields.get("decision"))
            else:
                self.push({"type": "gate_expired", "sessionId": sid,
                           "gate_id": fields.get("gate_id")})
        elif kind == "delete_session" and self.hold:
            sid = fields.get("id")
            gone = bool(fields.get("confirmed") or not self.chats.get(sid))
            if gone:
                self.chats.pop(sid, None)
            self.push({"type": "session_delete_result", "id": sid, "deleted": gone,
                       "needsConfirm": not gone})
            self.push({"type": "session_list", "sessions": self.rows()})
        elif kind == "chat":
            sid = fields.get("sessionId")
            if sid not in self.denied:
                self.subscribed = sid
                turn = self._turn_id()
                self.texts[turn] = str(fields.get("content") or "")
                self.turns.setdefault(sid, []).append(turn)
                if not self.legacy:
                    self.push({"type": "chat_queued", "sessionId": sid, "turnId": turn,
                               "client_id": fields.get("client_id", "")})
        elif kind == "stop_generation":
            sid = fields.get("sessionId")
            if sid in self.denied:
                self.push(self.denied_frame(kind))
            else:
                self.push({"type": "generation_stopped", "sessionId": sid,
                           "subagentsKept": self.subagents_kept})
                self.drop_waiting(sid)
        elif kind == "get_tools":
            self.push({"type": "tools_list", "tools": list(self.tools),
                       **({"error": self.tools_error} if self.tools_error else {})})
        elif kind == "restore_context":
            sid = fields.get("sessionId")
            if self.legacy:
                self.push({"type": "error", "code": "unknown_type",
                           "message": "This server does not know that message type."})
            elif sid in self.denied or sid not in self.chats:
                self.push(self.denied_frame(kind))
            else:
                busy = bool(self.turns.get(sid) or sid in self.running)
                self.push({"type": "context_restore", "sessionId": sid,
                           **({"status": "refused", "reason": "busy"} if busy
                              else {"status": "queued"})})
        elif kind == "get_models":
            self.push({"type": "models_list", "models": list(self.models)})
        elif kind == "get_maintenance_status":
            self.push({"type": "maintenance_progress", "kind": "", "active": False, "done": 0,
                       "total": 0, "pct": 0.0, "phase": "", "error": "", **self.job})
        elif kind == "get_sessions":
            self.push({"type": "session_list", "sessions": self.rows()})
        elif kind == "save_config":
            from vaf.core.config import Config
            if self.save_error:
                self.push({"type": "config_saved", "status": "error", "error": self.save_error,
                           "code": "failed", "requires_refresh": False})
                return
            for key, value in {} if self.save_drops else fields["config"].items():
                Config.set(key, value)
            self.push({"type": "config_saved", "status": "success", "requires_refresh": False})

    def recv(self, timeout: Optional[float] = None):
        try:
            frame = self._inbox.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError("no frame") from None
        if frame is _CLOSED:
            self._inbox.put(_CLOSED)
            return None
        if self.legacy and "live" in frame:
            frame = {key: value for key, value in frame.items() if key != "live"}
        return frame

    def close(self) -> None:
        if not self.closed.is_set():
            self.closed.set()
            self._inbox.put(_CLOSED)
            for path in self._stored:
                path.unlink(missing_ok=True)

    def sent_types(self) -> List[str]:
        return [f["type"] for f in self.sent]


def at_once(work, done) -> None:
    """`VafApp.off_thread` for a stand-in app: the answer is there before the call returns."""
    answer = error = None
    try:
        answer = work()
    except Exception as exc:
        error = exc
    done(answer, error)


async def arm(pilot) -> None:
    """The confirmation on screen has stood there long enough."""
    gate = pilot.app.screen
    await pilot.pause()                     # what stood above it may have gone just now
    gate._arm()


async def press(pilot, key: str) -> None:
    """Answer the confirmation on screen with `key`, as somebody who has read it."""
    gate = pilot.app.screen
    for _ in range(100):
        if pilot.app._exception is not None:
            raise AssertionError("the app has ended") from pilot.app._exception
        if gate._over or pilot.app.screen is not gate:
            return
        await arm(pilot)
        await pilot.press(key)
    raise AssertionError(f"{key} does not answer {gate}")


class Recorder:
    """Every events call, in order, as (name, *args); keyword arguments in `kwargs`."""

    def __init__(self) -> None:
        self.calls: List[tuple] = []
        self.kwargs: List[dict] = []
        self._lock = threading.Lock()

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)

        def _record(*args, **kwargs):
            with self._lock:
                self.calls.append((name,) + args)
                self.kwargs.append(kwargs)
        return _record

    def names(self) -> List[str]:
        with self._lock:
            return [c[0] for c in self.calls]

    def of(self, name: str) -> List[tuple]:
        with self._lock:
            return [c[1:] for c in self.calls if c[0] == name]
