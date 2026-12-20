# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The running service as the attached terminal app meets it, without a server.

`FakeService` has the surface `ServiceBridge` uses of a `ServiceSocket` (`send(type,
**fields)`, `recv(timeout)`, `close()`) and answers the way `websocket_endpoint` in
vaf/harness/web_server.py does for the frames a test sends: `new_session` with a chat list and
an empty `history_update` of a new chat, `load_session` with the chat's `history_update` (or
`access_denied`), `get_sessions` with the list, `stop_generation` with `generation_stopped`
(or `access_denied`). A refusal names the client type it answers (`command`), as the server
does; `legacy=True` plays a service started before that field and leaves it out. A test
pushes any other frame with `push`. `Recorder` is an events object that records every call.

Not a test module: tests import it (`from attach_harness import FakeService, Recorder`), like
auth_harness.
"""
from __future__ import annotations

import queue
import threading
from typing import Any, Dict, List, Optional

_CLOSED = object()


class FakeService:
    def __init__(self, chats: Optional[Dict[str, List[dict]]] = None, *,
                 denied: tuple = (), new_id: str = "web_chat-new-0001",
                 autoload: Optional[str] = "web_chat-auto-0009",
                 autoload_messages: Optional[List[dict]] = None,
                 legacy: bool = False) -> None:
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
        # Called with every frame sent, after the service's answer was queued: a test plays
        # the reader thread finishing something while `send` has not returned yet.
        self.on_send = None
        # Frame types the service answers nothing for (a chat it cannot load sends nothing).
        self.silent: set = set()
        if autoload:
            # What every connection gets first: the list, the newest chat (autoLoad); for an
            # account with no chat the service creates an empty one (`autoload_messages=[]`).
            if autoload_messages is None:
                autoload_messages = [{"role": "user", "content": "not this chat"}]
            self.push({"type": "session_list", "sessions": self.rows()})
            self.push({"type": "history_update", "sessionId": autoload, "autoLoad": True,
                       "messages": list(autoload_messages)})

    def rows(self) -> List[dict]:
        return [{"id": sid, "title": self.titles.get(sid, f"Chat {sid[-4:]}"),
                 "date": "2026-12-01T10:00:00",
                 "messageCount": len(msgs), "source": None, "kind": "chat"}
                for sid, msgs in self.chats.items()]

    def push(self, frame: Dict[str, Any]) -> None:
        self._inbox.put(frame)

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
            self.chats[self.new_id] = []
            self.push({"type": "session_list", "sessions": self.rows()})
            self.push({"type": "history_update", "sessionId": self.new_id, "messages": []})
        elif kind == "load_session":
            sid = fields.get("id")
            if sid in self.denied or sid not in self.chats:
                self.push(self.denied_frame(kind))
            else:
                self.push({"type": "history_update", "sessionId": sid,
                           "messages": list(self.chats[sid])})
        elif kind == "stop_generation":
            sid = fields.get("sessionId")
            if sid in self.denied:
                self.push(self.denied_frame(kind))
            else:
                self.push({"type": "generation_stopped", "sessionId": sid,
                           "subagentsKept": self.subagents_kept})
        elif kind == "get_sessions":
            self.push({"type": "session_list", "sessions": self.rows()})
        if self.on_send is not None:
            self.on_send(frame)

    def recv(self, timeout: Optional[float] = None):
        try:
            frame = self._inbox.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError("no frame") from None
        if frame is _CLOSED:
            self._inbox.put(_CLOSED)
            return None
        return frame

    def close(self) -> None:
        if not self.closed.is_set():
            self.closed.set()
            self._inbox.put(_CLOSED)

    def sent_types(self) -> List[str]:
        return [f["type"] for f in self.sent]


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
