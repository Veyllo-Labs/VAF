# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
from vaf.startup_logger import log
log("WebServer", "Module load started")

from fastapi import APIRouter, FastAPI, WebSocket, WebSocketDisconnect, Depends
from fastapi.responses import HTMLResponse, FileResponse, Response
from fastapi import HTTPException, Query
from starlette.requests import Request
import asyncio
import errno
import base64
import hashlib
import threading
import inspect
import io
import html
import os
import time
import queue
import functools
import re
import importlib
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
from collections import deque
from datetime import date as _date, datetime as _datetime
log("WebServer", "Basic imports done")

from vaf.harness.live_view import SAID_AT, TURN_EVENT_TYPES
from vaf.harness.web_interface import CHAT_ONLY_EVENTS, _chat_text, get_web_interface
from vaf.harness.ws_protocol import PROTOCOL_VERSION, error_frame, read_command, refusal_frame
from vaf.core.parent_relay import FILE_RECORD, address
from vaf.core.session import (CREATED_FILES_KEY, TURN_ID_KEY, TURN_ROUNDS_KEY, SessionManager, Session,
                              default_session_id)
from vaf.cli.autosuggest import TypedLine, autosuggest_for
# Imported for its listener: a credential forgotten here leaves the terminals' input history too.
from vaf.cli import history as _terminal_history  # noqa: F401
import json
from vaf.core.config import Config, is_admin_identity
from vaf.core import inference_profile as _inference_profile
from vaf.core.attachment_list import as_stored, document_id, match, with_ids
from vaf.core.session import MAX_ATTACHMENT_BYTES, attachments_on_disk
from vaf.core.channels import CHAT_SESSION_PREFIXES
from vaf.core.channel_secrets import has_channel_secret
from vaf import __version__
from vaf.core.log_helper import append_domain_log, get_dated_log_path, is_debug_logging_enabled
from pathlib import Path
from vaf import (PathEscape, WriteRefused, contained_path, describe_error, open_for_write,
                 safe_entry_name)
from vaf.core import path_jail as _path_jail
from vaf.core.path_jail import (FolderMoved, JudgedWalk, open_folder, open_for_read,
                                place_for_write, portable_entry_name, remove_below)
from vaf import RateWindow
from vaf.network.binding import connection_client_ip
from typing import Any, Dict, NamedTuple, Optional, List
import logging
from vaf.core.tray_context import TrayContext
log("WebServer", "VAF imports done")

log_uvicorn = logging.getLogger("uvicorn")

# This module's own routes. create_app() mounts them on each new instance, after the
# router table; no instance exists at import time.
router = APIRouter()


@router.get("/api/version")
async def api_version():
    """The running VAF version (single source of truth: vaf/version.py), and the version of the
    messages and requests a client is written against (vaf/harness/ws_protocol.py)."""
    return {"version": __version__, "protocolVersion": PROTOCOL_VERSION}

# Active model download cancel events keyed by websocket id (for cancel_model_download)
_active_model_download_cancels: dict[int, threading.Event] = {}


def cancel_model_download(ws_id: int, is_admin: bool) -> str:
    """The banner's Cancel. A download this socket started ends through its own event
    ("own"); any other one (the automatic first-run GGUF, a vLLM model of an engine switch)
    is the machine's, so only an admin may end it ("shared", or "none" when none runs);
    anyone else is refused ("refused")."""
    event = _active_model_download_cancels.get(ws_id)
    if event is not None:
        event.set()
        return "own"
    if not is_admin:
        return "refused"
    from vaf.core.model_download_state import MODEL_DOWNLOAD
    return "shared" if MODEL_DOWNLOAD.request_cancel() else "none"

# Active attachment-indexing tasks keyed by session id, so the stop button can cancel
# in-flight document indexing (the LLM RAG-indexes attachments in the background).
_active_index_tasks: "dict[str, set[asyncio.Task]]" = {}
_headless_agent_thread: Optional[threading.Thread] = None
_headless_agent_lock = threading.Lock()


def _ensure_headless_agent_runner(origin: str = "web_server") -> None:
    """
    Ensure exactly one in-process headless runner thread is alive.
    Queue producers (WebSocket/API) run in this process, so the consumer must also
    live here to avoid QUEUE_ADD without QUEUE_GET. Every start of the runner goes
    through here (the web server's Docker start and both tray starts), so its worker 1
    agent always becomes the web UI's control agent (`on_ready`: `_agent_ready`).
    """
    global _headless_agent_thread
    with _headless_agent_lock:
        if _headless_agent_thread is not None and _headless_agent_thread.is_alive():
            return
        from vaf.core.headless_runner import run_headless_agent

        _headless_agent_thread = threading.Thread(
            target=run_headless_agent,
            kwargs={"on_ready": _agent_ready},
            daemon=True,
            name="HeadlessAgent",
        )
        _headless_agent_thread.start()
        log("WebServer", f"Headless agent runner started ({origin})")


def _agent_ready(agent) -> None:
    """The runner's first agent is initialised (called on the runner's thread): register it,
    then send every open connection its account's own tool list. One that came before the agent
    has the list of the tool modules only."""
    manager.register_agent(agent)
    loop = manager._get_dispatch_loop()
    if loop is not None:
        asyncio.run_coroutine_threadsafe(_broadcast_tools_update(manager), loop)


async def json_exception_handler(request, exc):
    """Every unhandled exception answers JSON (for API clients), never an HTML page.

    An `HTTPException` answers its own status and detail. Anything else answers 500 with
    `describe_error`'s text: an operating-system error gives its reason only ("File name too
    long"), because its own text quotes the absolute path it failed on, the server's home and
    data folders included, and this answer reaches a remote room member as well as the
    account. The traceback goes to the server log with the request's path; never its query,
    which carries a room seat (docs/agents/A2A_PROTOCOL.md). create_app installs it on every
    instance."""
    from fastapi.responses import JSONResponse
    if isinstance(exc, HTTPException):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail, "error": str(exc.detail)})
    # Not inside an `except`, so the traceback is handed over explicitly: exception() alone
    # logged "NoneType: None" here.
    url = getattr(request, "url", None)
    log_uvicorn.error("Unhandled exception on %s %s", getattr(request, "method", "-"),
                      getattr(url, "path", "-"), exc_info=(type(exc), exc, exc.__traceback__))
    text = describe_error(exc, log=False)
    return JSONResponse(status_code=500, content={"ok": False, "error": text, "detail": text})


# The layers of MIDDLEWARE_STACK (below, after the security headers class).
from vaf.auth.middleware import (  # noqa: E402
    ForeignOriginGuard,
    NetworkModeLayers,
    OwnOriginCORSMiddleware,
    token_account_stands,
)

# The sidebar list's limit and its ONE projection both live with the store that
# answers them (vaf/core/session.py), so a surface that is not the web server can
# build the same rows without importing the web application.
from vaf.core.session import (SESSION_LIST_LIMIT, first_conversation_id,  # noqa: E402
                              session_list_payload)

# Max room frames painted into the browser at once. A room is a finite conversation
# by design (the named limit in the protocol doc), and every frame is a separate
# encrypted file, so the tail is what a reader wants and the whole is what
# `vaf a2a export` is for.
ROOM_TRANSCRIPT_LIMIT = 500

# How long a keypress in the room's input box counts as composing. The client
# refreshes it every ~2 seconds while keys are actually pressed and the 3s room
# poll carries it to the other viewers, so the dots die 3-6 seconds after the
# last key - a bubble that outlives the typing is the lie this replaces.
ROOM_KEYS_TYPING_WINDOW_S = 6.0

# Who is PRESSING KEYS in which room's input box, {room_id: {peer_id: last_ts}}.
# In-memory and ephemeral BY DESIGN: typing is presence, not conversation. It
# never touches the store or the wire (the protocol deliberately has no typing
# frame kind), and a restart forgetting it is correct behaviour. Written by the
# `room_typing` websocket message, read and expired by the room projection.
_ROOM_KEYS_TYPING: Dict[str, Dict[str, float]] = {}


def derive_room_presence(*, activity: Dict[str, Dict[str, float]],
                         members: Dict[str, dict], labels: Dict[str, str],
                         acting: str, keys: Dict[str, float],
                         busy_agent: str, now: float) -> "tuple[list, list]":
    """(typing, read_positions) for the room projection. Pure, so it is testable.

    Typing keeps exactly two honest signals: the host agent's TURN MARKER (it is
    composing an answer right now) and a human's KEYPRESSES in the input box.
    The old third signal - "took the newest message recently and has not
    answered" - painted every reader as composing for two minutes, which made an
    agent that merely monitors its room look permanently busy. That reading is
    not discarded, it is PROMOTED: every member's read position goes out as a
    read receipt, which says what the derivation actually knew ("has read up to
    here") instead of what it guessed ("is about to speak").
    """
    def label_of(peer: str) -> str:
        return labels.get(peer) or members[peer]["display"]

    typing: list = []
    read_positions: list = []
    for peer, facts in activity.items():
        if peer == acting or peer not in members:
            # The viewer knows what they have read; their own receipt is noise.
            continue
        if int(facts.get("read_to") or 0) > 0:
            read_positions.append({"peer": peer, "label": label_of(peer),
                                   "readTo": int(facts["read_to"]),
                                   "readAt": float(facts.get("read_at") or 0.0)})
    for peer, pressed_at in list(keys.items()):
        if (now - float(pressed_at)) > ROOM_KEYS_TYPING_WINDOW_S:
            keys.pop(peer, None)
            continue
        if peer == acting or peer not in members:
            continue
        typing.append({"peer": peer, "label": label_of(peer), "kind": "keys"})
    if busy_agent and busy_agent in members:
        typing.append({"peer": busy_agent, "label": label_of(busy_agent),
                       "kind": "turn"})
    return typing, read_positions

# The sidebar filter (channel + thinking sessions out) lives on the engine as
# SessionManager.list_ui - one rule for every surface, the terminal app's
# panel included. The channel prefixes come from the dispatch registry there;
# this file carried a private copy of both until they diverged from nothing
# but luck.


#: How long finished work stays on the LIVE board. Half an hour, which is long enough
#: to see that the thing you just asked for is done and short enough that a room does
#: not turn into its own changelog. What leaves it is not gone: it moves to the room's
#: history, which is fetched on demand rather than riding along in a payload that is
#: polled every three seconds.
#:
#: The pattern is the ordinary one (Google Tasks folds, Linear and Gmail archive,
#: monday auto-archives after N days) with one VAF-specific simplification: the archive
#: already exists and is authoritative - the transcript is write-once and
#: `vaf a2a tasks` prints every task there has ever been - so the panel needs a WINDOW,
#: never an archive of its own.
ROOM_DONE_WINDOW_S = 1800.0


def _room_board(room, *, open_cap: int = 40, done_cap: int = 8,
                done_window_s: float = ROOM_DONE_WINDOW_S) -> list:
    """The task board a browser gets: every piece of OPEN work, and what was finished
    recently.

    The cap used to be a flat slice of the whole board, which cuts by recency and
    therefore cuts the wrong end: an agent that finishes twenty things in an afternoon
    pushes the one task still running off a list sorted with finished work in it. Open
    work is what a surface is for, so it is never dropped for something that is over.

    Finished work is bounded twice, by age and by count, and neither is a deletion: the
    record lives in the transcript and in `vaf a2a tasks`, which is where a long history
    belongs. A panel is not an archive.
    """
    import time as _t
    done_states = ("completed", "failed", "rejected", "canceled")
    board = room.tasks()
    cutoff = _t.time() - float(done_window_s or 0.0)
    open_work = [t for t in board if t["status"] not in done_states]
    finished = [t for t in board if t["status"] in done_states
                and (done_window_s <= 0 or float(t.get("updated_ts") or 0.0) >= cutoff)]
    return open_work[:open_cap] + finished[:done_cap]


def _worker_card_entry(task) -> dict:
    """One worker card, the shape the reference design draws: name, status, the
    task line, progress, and WHEN it started (the meta line reads
    'Coder · 1 Worker · gestartet HH:MM')."""
    started = ""
    try:
        raw = str(getattr(task, "created_at", "") or "")
        if raw:
            from datetime import datetime as _dt2
            started = _dt2.fromisoformat(raw).strftime("%H:%M")
    except Exception:
        started = ""
    return {
        "type": str(getattr(task, "agent_type", "") or ""),
        "status": str(getattr(task, "status", "") or ""),
        "task": str(getattr(task, "task_description", "") or "")[:80],
        "done": getattr(task, "progress_done", None),
        "total": getattr(task, "progress_total", None),
        "started": started,
    }


def _viewer_agent_workers(user_scope_id) -> list:
    """The sub-agents the VIEWER'S own agent is running right now, for the room view.

    Mirrors what the chat's TasksLine already shows - the IPC active list - rather
    than inventing a second status lane. The filter is the point, and it FAILS
    CLOSED: the IPC file is global to every user and its records carry a session
    id, not a scope, so a task is shown only when its session PROVABLY belongs to
    the viewer (same ownership rule the workspace resolver applies: a scopeless
    session belongs to the local admin, never to everyone). A task with
    neither a session nor a room is never shown - its description is user
    content, and "probably mine" is not an ownership answer. A SESSIONLESS task
    that a room ordered is proven by that room's manifest instead: room turns
    may legitimately run without a session, and the room's tenant is exactly who
    the feed belongs to.

    Foreign room members never get worker cards from here: their workers run on
    their machines, which this store cannot see. A named boundary, not a gap -
    the protocol's card is where a peer may SAY what it is running.
    """
    out = []
    try:
        from vaf.core.config import get_local_admin_scope_id
        from vaf.core.subagent_ipc import get_ipc
        for task in get_ipc().get_active_tasks(None):
            sid = getattr(task, "session_id", None)
            if not sid:
                # A room turn may spawn with NO session at all (the runner's
                # room frame binds no chat). For those, the ordering room's own
                # manifest is the ownership proof - stronger than the session
                # proxy, and still fail-closed: no room, or a room whose tenant
                # is not the viewer, shows nothing.
                room_id = str(getattr(task, "room_id", "") or "").strip()
                if not room_id:
                    continue
                owner = get_web_interface().room_owner_scope(room_id)
                if owner is None or str(owner) != str(user_scope_id):
                    continue
                out.append(_worker_card_entry(task))
                continue
            try:
                session_scope = (getattr(session_mgr.load(sid), "metadata", None)
                                 or {}).get("user_scope_id")
            except Exception:
                continue
            owned = (str(session_scope) == str(user_scope_id)
                     if session_scope is not None
                     else str(user_scope_id) == str(get_local_admin_scope_id()))
            if not owned:
                continue
            out.append(_worker_card_entry(task))
    except Exception:
        return []
    return out[:8]


def _derive_or_empty(lane: str, user_scope_id, room_id: str) -> str:
    """A derived room handle, or "" when it cannot be derived. Never raises: the
    transcript must paint even for a viewer whose scope resolves nothing."""
    try:
        from vaf import derive_peer_id, participant_key
        return derive_peer_id(participant_key(lane, user_scope_id), room_id)
    except Exception:
        return ""


async def _room_invite_candidates(room, user_scope_id, *, is_admin: bool) -> dict:
    """The accounts on this machine a member could invite, NAMES ONLY, as the
    `room_invite_candidates` frame the panel reads.

    Not the admin's user table: that carries email, role and 2FA state and is
    rightly admin-only. This answers one question - who is there to invite - with
    the user name, whether they are online right now, and where they stand with
    THIS room (member, invited, or open to an invitation), so the panel can offer
    exactly one button per row and never one the room would refuse. Whether a
    non-admin may see the list at all is the operator's call
    (`a2a_room_invite_directory`); with it off, anybody else invites by typing the
    exact name, and the panel says so instead of showing an empty list.
    """
    try:
        directory = bool(Config.get("a2a_room_invite_directory", True))
    except Exception:
        directory = True
    if not directory and not is_admin:
        return {"type": "room_invite_candidates", "roomId": room.room_id, "accounts": [],
                "directory": False}
    # The directory the application registered (vaf/main.py), never the auth store
    # read from here - the same rule the allowlist resolver was built on. Off the
    # loop, because the harness's resolver may run a store lookup.
    from vaf.core.tool_dispatch import resolve_account_directory
    try:
        rows = await asyncio.get_running_loop().run_in_executor(None, resolve_account_directory)
    except Exception:
        rows = []
    online = set()
    try:
        for conn in list(getattr(manager, "active_connections", []) or []):
            try:
                scope = manager.get_connection_user(conn)
                if scope:
                    online.add(str(scope))
            except Exception:
                pass
    except Exception:
        pass
    from vaf.core.a2a.room import PARTICIPANT_LANES
    from vaf import derive_peer_id, participant_key

    def _standing():
        # Where each account stands with the room: role and invitation reads fold the
        # room's files, so this runs on the room lane's threads (`_room_lane_pool`), and
        # so does the sort and the frame around it.
        found = []
        for entry in rows:
            username, scope, active = (entry["username"], entry["user_scope_id"],
                                       entry["active"])
            if not scope or not active or scope == str(user_scope_id or ""):
                continue
            state = "open"
            expires_at = 0.0
            if any(room.role_of(derive_peer_id(participant_key(lane, scope), room.room_id))
                   for lane in PARTICIPANT_LANES):
                state = "member"
            else:
                pending = room.invitation_for(scope)
                if pending is not None:
                    state = "invited"
                    expires_at = float(pending.get("expires_at") or 0.0)
            found.append({"username": str(username), "online": scope in online,
                          "state": state, "expiresAt": expires_at})
        found.sort(key=lambda a: (a["state"] == "member", not a["online"], a["username"].lower()))
        return {"type": "room_invite_candidates", "roomId": room.room_id, "accounts": found,
                "directory": directory}

    return await asyncio.get_running_loop().run_in_executor(_room_lane_pool(), _standing)


def _room_actor(room, user_scope_id):
    """The member this viewer is in a room, by the lane the browser acts on first
    (the person's CLI lane) and their agent's lane second. None for a non-member,
    which is what an invitee is until they accept."""
    from vaf import participant_key
    for lane in ("cli", "agent"):
        try:
            identity = room.identity_for(participant_key(lane, user_scope_id))
        except Exception:
            identity = None
        if identity is not None:
            return identity
    return None


def _room_invitations(room, user_scope_id) -> list:
    """Every invitation the room handed out, shaped for the browser; [] for a
    non-member. Both doors in one list, exactly as `Room.invitations` answers it,
    and rebuilt field by field like every projection here so that a new field has
    to be named to reach the browser."""
    identity = _room_actor(room, user_scope_id)
    if identity is None:
        return []
    try:
        rows = room.invitations(identity)
    except Exception:
        return []
    return [
        {"id": r["id"], "kind": r["kind"], "display": r["display"],
         "status": r["status"], "invitedBy": r["minted_by_label"],
         "mintedAt": r["minted_at"], "expiresAt": r["expires_at"],
         "decidedAt": r["decided_at"], "acceptedAs": r["redeemed_by_label"]}
        for r in rows
    ][:60]


def _room_door_payload(room, row: dict, ack: str = "") -> dict:
    """The room as an INVITEE sees it: the door, not the transcript.

    Same message type as the transcript so the browser opens it in the same place,
    with `invited` set and no messages at all. Nothing said in the room travels
    here - not a line, not a file name: the invitee reads the room the moment they
    accept and not one poll earlier. Who is in it travels by label only, because
    the card says "3 members, among them Alice" and that much the inviter chose
    to reveal by inviting.

    `ack` names the write this door answers (its `client_id`), as the transcript's does.

    Blocking file work: built on the room lane's threads (`_room_lane_pool`).
    """
    labels = room.labels()
    members = room.members()
    frame = {
        "type": "room_transcript",
        "room": {
            "id": row.get("id") or f"room:{room.room_id}",
            "roomId": room.room_id,
            "title": row.get("name") or room.manifest.get("topic") or room.room_id,
            "roomKind": room.kind,
            "role": "",
            "closed": bool(room.closed),
            "members": len(members),
            "createdAt": room.manifest.get("created_at"),
            "topic": room.manifest.get("topic") or "",
            "mission": str(room.manifest.get("mission") or ""),
            "me": "",
            "canManage": False,
            "canInvite": False,
            "shared": bool(room.manifest.get("multi_scope")),
            "invited": {
                "by": str(row.get("invited_by") or ""),
                "expiresAt": float(row.get("expires_at") or 0.0),
                "invitationId": str(row.get("invitation_id") or ""),
            },
            "members_list": [
                {"peer": peer, "label": labels.get(peer) or record["display"],
                 "role": record["role"]}
                for peer, record in sorted(
                    members.items(), key=lambda kv: labels.get(kv[0]) or kv[1]["display"])
            ],
        },
        "messages": [],
    }
    if ack:
        frame["ack"] = ack
    return frame


async def _send_room_door(websocket, room, row: dict) -> None:
    """The door (`_room_door_payload`), built on the room lane's threads."""
    payload = await asyncio.get_running_loop().run_in_executor(
        _room_lane_pool(), _room_door_payload, room, row)
    await websocket.send_json(payload)


def _automation_wire(task) -> Dict[str, Any]:
    """An automation as the browser reads it. ONE projection: it was three hand copies
    (the list, the create reply, the update reply), which is how a field added to one
    of them silently never reached the other two. `schedule` is the rule a person
    reads; an event-driven task has no `time` and shows this instead. `foreign_record` says
    why a task nobody switched off is off: its file names another account. A flag and not
    `task.off_reason`, whose sentence is English, so every interface can say it in its own."""
    return {
        "id": task.id,
        "name": task.name,
        "description": task.description,
        "prompt": getattr(task, "prompt", "") or task.description,
        "frequency": task.frequency,
        "time": task.time,
        "weekday": task.weekday,
        "day": task.day,
        "enabled": task.enabled,
        "foreign_record": bool(task.foreign_record) and not task.enabled,
        "next_run": task.next_run_iso,
        "last_run": task.last_run,
        "schedule": task.schedule_label,
        "trigger": task.trigger,
    }


def _automations_listing(access) -> List[Dict[str, Any]]:
    """Every automation `access` (an `AutomationAccess`) sees, as the browser reads it. Run
    off the event loop: the next run of a task is read in its account's time zone, and the
    account name comes from the account directory, which the harness's resolver answers
    from the auth store. One directory read serves the sort and every row
    (`account_directory_once`)."""
    from vaf.core.tool_dispatch import account_directory_once
    with account_directory_once():
        return [_automation_wire(task) for task in access.list()]


async def _send_room_transcript(websocket, room, user_scope_id: Optional[str],
                                ack: str = "") -> None:
    """The room as the browser reads it, from the store, every time.

    One place, because three commands answer with it - opening a room, writing into
    one, closing one - and a browser that repainted from what it ASSUMED had happened
    would drift from the transcript the moment anything else wrote at the same time.
    The room has N writers; only the store knows what is in it.

    Built on the room lane's own threads (`_room_lane_pool`): every part of it is file work
    that grows with the room, and the loop it would otherwise run on serves every connection.
    """
    from vaf.core.a2a.room import CAPABILITIES, owner_tenant
    from vaf import derive_peer_id, describe_room_entry as describe, participant_key
    from vaf.core.session import _room_rows

    # Written on the loop (`room_typing`): the thread reads a copy, and what the projection
    # expired is taken out of the map here, on the loop, once the thread is done.
    typing_seen = dict(_ROOM_KEYS_TYPING.setdefault(room.room_id, {}))
    typing_keys = dict(typing_seen)

    def _build():
        row = next((r for r in _room_rows(user_scope_id) if r["room_id"] == room.room_id), {})
        # Membership is decided again HERE, where the transcript is read: the command that
        # asked was checked on the loop, and the account may have been removed (or have left
        # on another screen) while this waited for a thread. Asked of the room itself, by the
        # viewer's two lanes, so a room that was just closed still answers its closer. A
        # viewer who is only invited gets the door; anybody else gets nothing.
        if _room_actor(room, user_scope_id) is None:
            if row.get("invited"):
                return _room_door_payload(room, row, ack), ""
            return None, ""
        entries = room.transcript()[-ROOM_TRANSCRIPT_LIMIT:]
        members, labels, hosts = room.members(), room.labels(), room.host_peers()
        # Who belongs to whom, once for the whole payload rather than per member: it is a
        # derivation over the same accounts every time, and asking it per row would walk
        # the room's own member list once per member.
        try:
            pairs = room.pairs()
        except Exception:
            pairs = {}
        # The handle the browser ACTS as, which is the CLI lane - not whichever lane the
        # sidebar row happened to resolve first. Asking about the wrong one is how the
        # remove buttons stayed hidden for the host of their own room: the row answered for
        # the agent while the browser was acting as the person.
        try:
            acting = derive_peer_id(participant_key("cli", user_scope_id), room.room_id)
        except Exception:
            acting = ""
        # The name the room shows for this person is corrected the moment they LOOK at the
        # room, not only when they act in it. The heal used to live in the command branch
        # (say/close/kick/rename), which meant a member record written as the lane literal
        # by an older CLI stayed "terminal" for anyone who only ever read their room - and
        # reading is what a person does most. Every room command ends here, so this is the
        # one place that covers all of them. Admin-only by the same measure that makes it
        # safe: today the room's own tenant is the only account that can act on it at all
        # (Room._check_tenant), so the account name IS the local admin's; a per-user name
        # lookup becomes necessary exactly when cross-account rooms do.
        try:
            if acting and user_scope_id is not None:
                from vaf.core.config import (get_local_admin_scope_id,
                                             get_local_admin_username)
                record = room.store.member(acting) or {}
                if (record and str(record.get("display") or "") in ("terminal", "guest", "")
                        and str(user_scope_id) == str(get_local_admin_scope_id())):
                    wanted_name = str(get_local_admin_username() or "").strip()
                    healed = room.identity_for(participant_key("cli", user_scope_id))
                    if wanted_name and healed is not None:
                        room.introduce(healed, display=wanted_name)
                        members, labels = room.members(), room.labels()
        except Exception:
            pass
        # Who is composing, and who has read how far. Composing keeps two honest
        # signals - the host agent's turn marker (precise) and a human's keypresses
        # in the input box (reported by the browser, expired by the clock). What used
        # to be the third signal, "read the newest message recently and answered
        # nothing", is promoted into READ RECEIPTS instead of being painted as
        # typing: it made a merely-monitoring agent look busy for two minutes at a
        # time. None of this is a wire concept - see Room.activity() for why there
        # is no "typing" frame kind.
        typing = []
        read_positions = []
        try:
            import time as _time
            latest = room.store.highest_lamport()
            if latest and not room.closed:
                # The host agent's handle, needed to resolve the turn marker to a
                # peer. Only the marker may paint this agent as composing: its
                # cursor advances right after every turn, including one in which it
                # deliberately said nothing, so any cursor-based composing rule
                # would show it busy precisely when it chose to stay quiet.
                host_agent = ""
                try:
                    owner = owner_tenant(room.manifest.get("owner_scope"))
                    if owner:
                        host_agent = derive_peer_id(participant_key("agent", owner),
                                                    room.room_id)
                except Exception:
                    host_agent = ""
                busy_agent = ""
                try:
                    turn = getattr(getattr(manager, "agent_instance", None),
                                   "_room_turn", None)
                    if isinstance(turn, dict) and str(turn.get("room_id")) == room.room_id:
                        # The marker names the room, not the peer; the answering agent
                        # on this machine is the host account's agent lane.
                        busy_agent = host_agent
                except Exception:
                    busy_agent = ""
                typing, read_positions = derive_room_presence(
                    activity=room.activity(), members=members, labels=labels,
                    acting=acting,
                    keys=typing_keys,
                    busy_agent=busy_agent, now=_time.time())
        except Exception:
            typing = []
            read_positions = []
        frame = {
            "type": "room_transcript",
            "room": {
                "id": row.get("id") or f"room:{room.room_id}",
                "roomId": room.room_id,
                "title": row.get("name") or room.manifest.get("topic") or room.room_id,
                "roomKind": room.kind,
                "role": row.get("role"),
                "closed": bool(room.closed),
                "members": len(members),
                # Who is in it, by the name the ROOM resolved. A header that listed join
                # names would show two agents called "Codex" and no way to tell which is
                # which, which is the same reason the tag exists at all.
                # Whether the viewer may remove anybody here at all. Answered by the room
                # rather than guessed from the role, because the host may act beyond its
                # role and a browser that decided for itself would be a second rule.
                "createdAt": room.manifest.get("created_at"),
                "topic": room.manifest.get("topic") or "",
                "me": acting or row.get("peer"),
                # The viewer's own AGENT in this room, so the view can draw it as the
                # agent it is (the living avatar) rather than as initials. Derived the
                # same way every identity here is; empty when their agent is not a
                # member. A foreign agent never gets this treatment: an agent that is
                # not ours is a full agent of its own, never a second face of ours.
                "agentPeer": next((p for p in [
                    _derive_or_empty("agent", user_scope_id, room.room_id)] if p in members), ""),
                # How far the viewer has allowed THEIR agent to act on this room's
                # messages (observe/assist/autonomous). Shown and set from the member
                # panel; empty when their agent is not in the room.
                "agentMode": next((room.mode_of(p) for p in [
                    _derive_or_empty("agent", user_scope_id, room.room_id)] if p in members), ""),
                # The workers the viewer's agent is running RIGHT NOW - the same list
                # the chat's TasksLine reads, scoped hard to the viewer. Refreshed by
                # the 3s poll like everything else here.
                "agentWorkers": (_viewer_agent_workers(user_scope_id)
                                 if _derive_or_empty("agent", user_scope_id, room.room_id)
                                 in members else []),
                "typing": typing,
                # Read receipts: every other member's read position as facts, so the
                # view can stack each reader's face under the last message they took.
                # Remote wire peers keep their position in their own seat file and
                # never appear here - the documented protocol boundary, not a bug.
                "readPositions": read_positions,
                # The task board, derived exactly like typing is (Room.tasks): a
                # directive, or anything a report chain answers via reply_to. The 3s
                # poll keeps it fresh; nothing travels on the wire for it. Capped the
                # way the transcript is - a board is a glance, not an archive.
                "tasks": [
                    {"id": t["id"], "title": t["title"], "status": t["status"],
                     "requester": t["requester_label"], "assignee": t["assignee_label"],
                     "reports": t["reports"], "ts": t["updated_ts"],
                     # Nothing said about it for hours. Not "finished" - nobody said that -
                     # but not work in progress either, and a surface that counts it as
                     # such fills up with entries nobody is doing.
                     "quiet": bool(t.get("quiet")),
                     "silentFor": float(t.get("silent_for_s") or 0.0),
                     "result": str(t.get("result") or "")[:400],
                     # Rebuilt field by field here, so every new one has to be named
                     # or it vanishes without a word - which has shipped twice. This
                     # one is how far the work has come, from the last report that
                     # said anything about it.
                     "progress": t.get("progress")}
                    for t in _room_board(room)
                ],
                # Open votes, folded like the board is. Capped for the same reason:
                # a glance, not an archive.
                "votes": [
                    {"id": v["id"], "question": v["question"], "options": v["options"],
                     "askedBy": v["asked_by_label"], "tally": v["tally"],
                     "voted": v["voted"], "waitingFor": v["waiting_for"],
                     "closed": v["closed"],
                     # The countdown runs in the browser off this one number, rather than
                     # off a seconds-left the server recomputes every poll: a clock that
                     # only moves when a poll lands stutters, and this way the card is
                     # exact between polls and cannot drift apart from the deadline the
                     # room will actually act on.
                     "deadline": v["deadline"],
                     "everyoneVoted": v["everyone_voted"],
                     "mine": next((b["choice"] for b in v["ballots"]
                                   if b["peer"] == acting), ""),
                     "ballots": [{"label": b["label"], "choice": b["choice"]}
                                 for b in v["ballots"]][:20]}
                    # A vote leaves this list when the ROOM has said how it ended, not
                    # when the clock ran out: the card and the result message change
                    # places, so there is never a moment with neither on screen. The
                    # sweep writes that result within its own tick.
                    for v in room.votes() if not v["concluded"]
                ][:6],
                "mission": str(room.manifest.get("mission") or ""),
                "canManage": bool(acting) and (
                    acting in hosts or room.role_of(acting) == "leader"),
                # Whether the viewer may bring another ACCOUNT in: the room's own rule
                # (host or leader, `Room._check_may_admit`), asked once here so the panel
                # offers the invite tab only where the room would say yes.
                "canInvite": bool(acting) and (
                    acting in hosts or room.role_of(acting) == "leader"),
                "shared": bool(room.manifest.get("multi_scope")),
                # Who was invited and what became of it - accounts and agents in one
                # list, refreshed by the 3s poll like everything else here, so an
                # invitation accepted on another screen turns green on this one.
                "invitations": _room_invitations(room, user_scope_id),
                # Built from members(), which already resolves the role, the card and the
                # lease. Reading those out of the store again here would be a second answer
                # to "who is in this room and are they awake".
                "members_list": [
                    {
                        "peer": peer,
                        "label": labels.get(peer) or record["display"],
                        "role": record["role"],
                        "card": record.get("card") or {},
                        "stale": bool(record.get("stale")),
                        # The raw lease, so a reader can say WHEN rather than only that it
                        # lapsed. Nobody heartbeats a file-only room, so "not responding"
                        # on its own reads as a fault where none exists.
                        "lease": float((room.store.member(peer) or {}).get("lease") or 0.0),
                        # What this role may send, from the table that enforces it. An
                        # abilities list written anywhere else would be a second answer.
                        "can": sorted(CAPABILITIES.get(record["role"], ())),
                        # The room's own host handles. Sent so the view can leave the remove
                        # button off entirely rather than offer one that is refused: an
                        # action offered and then denied reads as a fault, and this is a
                        # deliberate rule with a different answer (close the room).
                        "protected": peer in hosts,
                        # WHO this member is, and whose. Derived by the room from the
                        # account each handle was built from, never claimed by the member -
                        # a `speaks_for` in a member's own file would be a peer naming its
                        # own partner, and in a room of strangers that is the one claim
                        # nobody may make. A guest that arrived on an invitation named no
                        # account and stays "unknown" rather than being guessed at.
                        "kind": (pairs.get(peer) or {}).get("kind") or "unknown",
                        "partner": (pairs.get(peer) or {}).get("partner") or "",
                        "partnerLabel": (pairs.get(peer) or {}).get("partner_label") or "",
                    }
                    for peer, record in sorted(
                        members.items(), key=lambda kv: labels.get(kv[0]) or kv[1]["display"])
                ],
            },
            "messages": [
                {"id": e["id"], "peer": e["peer"], "label": e["label"],
                 "role": e["role"], "kind": e["kind"],
                 "text": describe(e), "ts": e["ts"],
                 # Forwarded EXPLICITLY, like every field this projection carries:
                 # the handler rebuilds the row field by field, so anything not
                 # named here is silently dropped on its way to the browser - the
                 # shape that has cost this file two features already.
                 "files": e.get("files") or [],
                 # What a reader may conclude about who wrote this line. Forwarded like
                 # every other field here, and deliberately the VERDICT rather than the
                 # signature: the browser has no use for the key material and this exact
                 # rebuild has silently dropped a field twice already.
                 "verdict": e.get("verdict") or "unsigned",
                 "reply_to": e.get("reply_to") or "",   # a reaction is drawn under its target
                 "lamport": e["lamport"], "to": e.get("to") or {}}
                for e in entries
                # A check-in is the room talking to ONE agent about its own attention,
                # not something anybody said, and drawing it as a message would put
                # words in a member's mouth that no member wrote. It stays in the log
                # (and in `vaf a2a log`) where an audit can find it.
                if e["kind"] != "ping"
            ],
        }
        if ack:
            # The write this view answers (its `client_id`): the page settles that write by
            # it. Stored last, after the messages, where the page has always found it.
            frame["ack"] = ack
        return frame, acting

    loop = asyncio.get_running_loop()
    payload, acting = await loop.run_in_executor(_room_lane_pool(), _build)
    if payload is None:
        return
    live_keys = _ROOM_KEYS_TYPING.get(room.room_id)
    if live_keys is not None:
        for peer in set(typing_seen) - set(typing_keys):
            if live_keys.get(peer) == typing_seen[peer]:
                live_keys.pop(peer, None)
    await websocket.send_json(payload)

    # Looking at the room IS reading it. The person's cursor (the cli lane the
    # browser shares with the terminal) moves to the newest frame - AFTER the
    # transcript went out, never before, so an interruption costs a repeat and not
    # a swallowed line - and the sidebar badge that counts from this cursor goes
    # out with it. Needs no membership: a reading position is the reader's own
    # file. The notify fires only on actual movement, or the 3-second room poll
    # would broadcast a sidebar refresh forever.
    def _mark_read():
        try:
            if acting and room.mark_read(acting):
                try:
                    from vaf import announce_change
                    announce_change(user_scope_id, "rooms_changed")
                except Exception:
                    pass
        except Exception:
            pass
    if acting:
        await loop.run_in_executor(_room_lane_pool(), _mark_read)


log("WebServer", "Getting WebInterfaceManager...")
manager = get_web_interface()

# Live-call state per WebSocket connection (voice-agent first layer):
# {id(websocket): {"history": [...], "lang": str, "scope": str}}. Entries are removed on
# voice_call_end AND on socket teardown.
#
# A stale entry is NOT harmless any more (the comment here used to say it was, back when
# nothing read this dict as a signal). The tray's idle watchdog now treats an entry as "a
# call is live, keep the local model loaded", so a single orphan would pin the model for the
# life of the process and silently disable idle unloading. voice_call_end is sent by exactly
# one frontend site, inside endCall, so any abrupt teardown - closed tab, refresh, a wifi
# blip that makes the client reconnect on a NEW id(websocket) - would leave one behind.
# Hence the teardown pop, plus a liveness intersection at the reading end.
_VOICE_CALLS: dict = {}


def _eta_ms(info):
    """The estimate of a `vaf.WaitInfo` in whole milliseconds, truncated as /ws has always
    sent it, or None until the queue can estimate. Not fair_queue's `_ms`, which rounds."""
    return None if info.eta_s is None else int(info.eta_s * 1000)


def _wait_place(info) -> dict:
    """The place of a `vaf.WaitInfo` as every waiting frame sends it: `position`, `eta_ms`
    (null until the queue can estimate) and `waited_ms`, the seconds truncated to whole
    milliseconds. Each frame builder spreads it first and adds its own keys after it; the
    guard (tests/test_frame_payload_fields.py) follows this spread."""
    return {"position": int(info.position), "eta_ms": _eta_ms(info),
            "waited_ms": int(info.waited_s * 1000)}


def _beyond_counted(position) -> bool:
    """`more` of a chat's place: a place beyond the counted ones. `position` is then
    `PLACES_COUNTED + 1` and means "that place or later", at least PLACES_COUNTED turns
    ahead (the page says so with count = position - 1)."""
    from vaf.core.task_queue import PLACES_COUNTED
    return int(position or 0) > PLACES_COUNTED


def _stt_wait_frame(info) -> dict:
    """`stt_wait`: a dictation's place in the speech recognizer's queue."""
    return {"type": "stt_wait", **_wait_place(info)}


def _voice_call_wait_frame(info) -> dict:
    """`voice_call_wait`: a live call's turn (`stt`) or its reply (`tts`) in a speech queue."""
    return {"type": "voice_call_wait", **_wait_place(info),
            "resource": _call_resource(info.resource)}


def _chat_wait_frame(session_id: str, info) -> dict:
    """`chat_wait`: a queued web chat turn's place, for that chat's subscribers."""
    return {"type": "chat_wait", **_wait_place(info), "sessionId": session_id,
            "more": _beyond_counted(info.position)}


def _document_preview_wait_frame(name: str, session_id, info) -> dict:
    """`document_preview_wait`: an Office document's conversion in the preview queue, with the
    chat it belongs to when the upload named one."""
    frame = {"type": "document_preview_wait", **_wait_place(info), "name": name}
    if session_id:
        frame["sessionId"] = session_id
    return frame


def _queue_wait_sender(websocket, loop, frame, armed=None, *, send=None,
                       throttle_s: float = 1.0, grace_s: float = 0.0, still_waiting=None):
    """An `on_wait` for a fair queue that tells THIS socket the caller's place.

    Runs in the thread that reports (the executor thread that waits, or a queue worker), so
    the send is handed to the loop; a failed send is swallowed (the wait goes on). Throttled
    to one update per `throttle_s` seconds, except the first and the grant (position 0).
    `armed` (an asyncio.Event) is set while the caller waits, so the socket may be read
    ahead (_ReadAhead), and cleared again by the grant: the rest of the work (the call's LLM
    step) does not read ahead.

    `frame(info)` builds the payload (one of the `_*_wait_frame` builders above), and it is
    handed on unchanged. `send(payload)` returns the coroutine that delivers it (default: this
    socket's `send_json`). With `grace_s` the first place is
    held back that long and dropped when the grant comes first, and the grant is sent only
    when a place was: a queue whose idle worker takes the turn a moment later must not
    flash "place 1" before every answer. That state lives on the loop, so it needs no lock.
    `still_waiting()` is asked before that first, held-back place goes out: a turn dropped by
    Stop within the grace tells its sender nothing (the queue drops it silently), so the
    timer would otherwise show a place for a turn that no longer exists."""
    last = {"at": None}
    deliver = send if send is not None else (lambda payload: websocket.send_json(payload))

    def _send(info) -> None:
        try:
            asyncio.run_coroutine_threadsafe(deliver(frame(info)), loop)
        except Exception:
            pass

    def on_wait(info) -> None:
        now = time.monotonic()
        if info.position > 0 and last["at"] is not None and now - last["at"] < throttle_s:
            return
        last["at"] = now
        if armed is not None:
            try:
                loop.call_soon_threadsafe(armed.set if info.position > 0 else armed.clear)
            except Exception:
                pass
        _send(info)

    if grace_s <= 0:
        return on_wait

    held = {"shown": False, "done": False, "latest": None, "timer": None}

    def _show_held() -> None:
        held["timer"] = None
        if held["done"] or held["latest"] is None:
            return
        if still_waiting is not None:
            try:
                waiting = bool(still_waiting())
            except Exception:
                waiting = True
            if not waiting:
                held["done"] = True
                return
        held["shown"] = True
        on_wait(held["latest"])

    def _on_loop(info) -> None:
        if held["done"]:
            return
        if info.position <= 0:
            held["done"] = True
            if held["timer"] is not None:
                held["timer"].cancel()
                held["timer"] = None
            if held["shown"]:
                on_wait(info)
            return
        if held["shown"]:
            on_wait(info)
            return
        held["latest"] = info
        if held["timer"] is None:
            held["timer"] = loop.call_later(grace_s, _show_held)

    def on_wait_after_grace(info) -> None:
        try:
            loop.call_soon_threadsafe(_on_loop, info)
        except Exception:
            pass

    return on_wait_after_grace


# How long a queued chat turn waits before its place is shown: the idle worker polls the
# queue every 0.1 s plus its housekeeping, so a turn it takes right away shows nothing.
CHAT_WAIT_GRACE_S = 0.5


def _send_chat_wait(session_id: str, payload: dict):
    return manager.broadcast_to_session(session_id, payload)


def _chat_fields(cmd: dict, typed: str, *, this_machine: bool) -> "tuple[dict, str]":
    """``(metadata, "")`` from the optional fields of a `chat` frame that travel with the turn,
    or ``({}, why not)`` for a malformed one.

    `atFiles`: the texts of the files the message names as ``@path``, for the agent's turn; the
    message itself is stored as typed. No path of it is opened here. `workFolder`: the folder a
    terminal's message was typed in. It is a claim of the client, which the runner judges for
    the account when the turn starts, and it counts only from this machine: another one's
    folder is not here. `chatFields` in the greeting names what a connection may use."""
    fields: dict = {}
    folder, files = cmd.get("workFolder"), cmd.get("atFiles")
    if folder is not None and not isinstance(folder, str):
        return {}, "workFolder is the path of a folder, as text"
    if folder is not None and this_machine:
        fields["work_folder"] = folder          # "": the terminal's folder is gone
    if files is not None:
        from vaf.core.at_files import check_at_files
        contents, problem = check_at_files(files, typed)
        if problem:
            return {}, problem
        if contents:
            fields["at_files"] = contents
    return fields, ""


def _chat_wait_sender(loop, session_id):
    """The `on_wait` of a queued web chat turn: `chat_wait {sessionId, position, more,
    eta_ms, waited_ms}` to the connections subscribed to that chat, after the grace. The
    session id is bound HERE, when the turn is queued (the WS loop reassigns its own per
    message). Never `_push_session_update`: that one reroutes to a room owner while worker
    1's agent runs a room turn, and a place in line belongs to the chat's own viewers."""
    from vaf.core.task_queue import TaskQueue
    sid = str(session_id)
    return _queue_wait_sender(None, loop, functools.partial(_chat_wait_frame, sid),
                              send=functools.partial(_send_chat_wait, sid), throttle_s=0.0,
                              grace_s=CHAT_WAIT_GRACE_S,
                              still_waiting=functools.partial(TaskQueue().has_queued, sid))


# How long a live call's TTS waits for a slot: the reply text is already decided and goes
# out anyway, so a long wait only delays what the person can already read.
_CALL_TTS_WAIT_S = 20.0
# The synthesis budget after the slot is granted, per kind of line; the outer timeout of a
# call's TTS is the queue wait plus this, so a slot granted late still gets its full
# synthesis time (the 30/60/110 s the lines had before they waited in a queue).
_CALL_TTS_SYNTH_S = {"short": 30.0, "chime": 60.0, "reply": 110.0, "speak": 40.0}


def _call_tts_budget(kind: str) -> float:
    return _CALL_TTS_WAIT_S + _CALL_TTS_SYNTH_S[kind]


# The call's TTS work goes to the executor as functools.partial, never as a lambda: a
# lambda reads the handler's locals when the thread RUNS, and a request whose executor
# starts after its own timeout, once the next turn has rebound `_reply_gone`, `_outcome`
# and their siblings, would read that turn's event and text and synthesize for nobody.
# partial binds the text, the language and the cancel callback when the request is made.
def _call_tts_cancelled(call_cancel: threading.Event, gone: threading.Event):
    """`cancelled` for one TTS request of a call: the call hung up, or this request's own
    outer timeout passed (`gone`). A request whose executor started late can still be in
    the queue when its budget runs out; it then leaves the line instead of synthesizing
    for nobody. Its own event, not the call's: the call's next turn must still wait."""
    return lambda: call_cancel.is_set() or gone.is_set()


# Frames read ahead while one voice turn waits; the client sends one turn at a time, so a
# handful is all a live call produces in a wait (an end, a reset, a few chunks). The byte
# budget keeps a socket from parking more than a few MiB of frames (one frame may be up
# to WS_MAX_SIZE_BYTES; without read-ahead the transport holds about one).
_READ_AHEAD_MAX = 32
_READ_AHEAD_MAX_BYTES = 4 * 1024 * 1024


class _ReadAhead:
    """Lets a hang-up reach a voice turn that waits in a speech queue, without reordering.

    The receive loop handles one frame at a time and a voice turn awaits its executor hop
    inline, so a `voice_call_end` (or a disconnect) sent during the turn used to be read
    only after it. While a turn WAITS in a queue (its on_wait set `armed`), `wait()` keeps
    reading frames into a buffer; an end or a disconnect sets the call's cancel event,
    which the waiting slot polls. The grant clears `armed`, so reading ahead stops when the
    wait is over (a receive already started stays pending for the receive loop). Every
    buffered frame is handed to the receive loop afterwards, in arrival order, and a
    pending receive is never cancelled. Reading stops at _READ_AHEAD_MAX frames or
    _READ_AHEAD_MAX_BYTES. A turn that never waits never reads ahead, so an uncontended
    call behaves exactly as before.
    """

    def __init__(self, websocket) -> None:
        self._ws = websocket
        self._buffer: deque = deque()
        self._buffered_bytes = 0
        self._pending: Optional[asyncio.Future] = None

    @staticmethod
    def _size(frame: str) -> int:
        # Bytes, not characters: a frame of 4-byte characters is four times its len().
        return len(frame.encode("utf-8", "surrogatepass"))

    def _has_room(self) -> bool:
        return (len(self._buffer) < _READ_AHEAD_MAX
                and self._buffered_bytes < _READ_AHEAD_MAX_BYTES)

    async def next_frame(self) -> str:
        if self._buffer:
            item = self._buffer.popleft()
            if isinstance(item, BaseException):
                raise item
            self._buffered_bytes -= self._size(item)
            return item
        if self._pending is not None:
            pending, self._pending = self._pending, None
            return await pending
        return await self._ws.receive_text()

    async def wait(self, awaitable, armed: asyncio.Event, cancel_ev: threading.Event):
        fut = asyncio.ensure_future(awaitable)
        arm_task: Optional[asyncio.Future] = None
        reading = True
        try:
            while not fut.done():
                waiters = {fut}
                if armed.is_set():
                    if reading and self._pending is None and self._has_room():
                        self._pending = asyncio.ensure_future(self._ws.receive_text())
                    if reading and self._pending is not None:
                        waiters.add(self._pending)
                else:
                    if arm_task is None or arm_task.done():
                        arm_task = asyncio.ensure_future(armed.wait())
                    waiters.add(arm_task)
                await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
                pending = self._pending
                if pending is not None and pending.done() and not pending.cancelled():
                    self._pending = None
                    exc = pending.exception()
                    if exc is not None:
                        self._buffer.append(exc)
                        cancel_ev.set()
                        reading = False
                    else:
                        frame = pending.result()
                        self._buffer.append(frame)
                        self._buffered_bytes += self._size(frame)
                        if _is_call_end(frame):
                            cancel_ev.set()
                            reading = False
            return fut.result()
        finally:
            if arm_task is not None and not arm_task.done():
                arm_task.cancel()


def _stt_busy_payload(busy) -> dict:
    """The dictation's honest "busy": the sentence, plus a code the page shows as a toast."""
    return {"type": "stt_error", "error": str(busy), "code": "busy",
            "reason": busy.reason, "waited_ms": int(busy.waited_s * 1000)}


def _is_call_end(frame: str) -> bool:
    try:
        return (json.loads(frame) or {}).get("type") == "voice_call_end"
    except Exception:
        return False


def _call_resource(queue_name: str) -> str:
    """The resource a call's wait event names: `stt` or `tts`, never the queue's lane."""
    return "stt" if str(queue_name).startswith("stt") else "tts"


def _call_wait_hooks(websocket, loop):
    """One await of a live call: the event that arms the read-ahead, and the on_wait that
    sends `voice_call_wait` to this socket."""
    armed = asyncio.Event()
    return armed, _queue_wait_sender(websocket, loop, _voice_call_wait_frame, armed=armed)


class CommandRefused(ValueError):
    """A /ws handler's own refusal of a command it checks inside a `try` whose catch-all
    answers with the exception's text. The catch-all reads the class through `_answer_code`,
    so a missing field and a broken disk no longer carry the same code. A ValueError, so a
    caller that catches ValueError still does."""


class InvalidCommand(CommandRefused):
    """A field the command needs is missing, empty or holds a value the command does not take."""


class CommandConflict(CommandRefused):
    """The command collides with the current state (the id is taken)."""


class CommandTargetMissing(CommandRefused):
    """What the command names does not exist."""


def _answer_code(exc: BaseException) -> str:
    """The registry code (vaf/harness/ws_protocol.py) of an answer frame built from a caught
    exception: the handler's own refusals and a path that names no single entry by their
    meaning (a folder that moved under the server's check is the server's, `failed`), a busy automation or planner store as `busy` (the same command may succeed later), an old
    copy of notes or to-dos that would undo the change as `old_copy_left`, anything
    else as `failed`. Every return is a literal, which tests/test_ws_protocol.py checks."""
    if isinstance(exc, FolderMoved):
        # A link swapped in or a folder renamed on the server after the check: nothing the
        # client sent was wrong, so it is no `invalid_command` although it is a PathEscape.
        return "failed"
    if isinstance(exc, (InvalidCommand, PathEscape)):
        return "invalid_command"
    if isinstance(exc, CommandConflict):
        return "conflict"
    if isinstance(exc, CommandTargetMissing):
        return "not_found"
    try:
        from vaf.core.automation import AutomationStoreBusy
    except Exception:
        return "failed"
    from vaf.core.automation_planner import PlannerOldCopyLeft, PlannerStoreBusy
    if isinstance(exc, (AutomationStoreBusy, PlannerStoreBusy)):
        return "busy"
    if isinstance(exc, PlannerOldCopyLeft):
        return "old_copy_left"
    return "failed"


log("WebServer", "Getting SessionManager...")
session_mgr = SessionManager()
tray_context = TrayContext()


def _ws_session_owner_ok(websocket, session_id, *, loaded=None, allow_missing=False):
    """Ownership gate for WebSocket session commands (chat / load / delete / rename / hide / artifact_edit).

    Returns (allowed: bool, loaded_session_or_None). This resolves WHO is asking from the
    connection; the rule itself is `vaf.core.session.session_access_allowed`, so the HTTP
    endpoints that name a session id answer identically. Admin is `config.is_admin_identity`
    over the connection's role and scope, the rule every other gate asks. `allow_missing=True`
    passes a not-yet-created id, for the chat's first-message-into-a-new-session flow: for a
    non-admin only an id the server hands out (a minted one, or the caller's own default
    chat). An id that cannot name a session file (`check_session_id`) is refused for everyone.
    `loaded=` is a chat the caller already opened: the same rule judges that object instead
    of loading the id again, and one with no file yet (`load_or_new` for a missing id) is
    judged as a missing id, so it needs `allow_missing` like the id itself.
    """
    user_scope_id = manager.get_connection_user(websocket)
    role = manager.get_connection_user_role(websocket)
    is_admin = is_admin_identity(role, user_scope_id)
    from vaf.core.session import session_access_allowed
    return session_access_allowed(
        session_mgr,
        session_id,
        user_scope_id=user_scope_id,
        is_admin=is_admin,
        allow_missing=allow_missing,
        loaded=loaded,
    )


def _sidebar_documents_chat(websocket, session_id, user_scope_id, *, had_file,
                            first_look=False):
    """The chat `set_sidebar_documents` stores its documents in, as `(chat, None)`, or
    `(None, reason)` to refuse.

    A chat with no file is created (unsaved) for the connection's account through
    `load_or_new`. `"unreadable"` for a chat whose file exists but cannot be read, because
    storing the documents would replace it with an empty chat. `"not_owned"` for a chat the
    connection may not write, asked of the chat as loaded: the gate before the conversion saw
    only the id, and a free id can be taken by another account while the documents are
    converted. Both are measured only after the ownership gate let the caller through; the
    gate's own refusal names no cause (see the `set_sidebar_documents` branch).
    `had_file` is the gate's own answer: did it load a chat under the id. Taken from the
    gate and not from a later look at the store, because a chat written between the two
    would count as one the account was let into. The gate lets an account through without
    a loaded chat only for a missing id it may claim, so a file found there later that
    cannot be read is answered `not_owned`, as a readable one of another account is:
    `unreadable` would tell the account whether another account's new chat is intact. An
    account is told `unreadable` only when the gate loaded a chat under the id and the file
    under it cannot be read now, and an admin, who may open every chat, always (for an admin
    `had_file` is not consulted).
    Three imprecisions, all harmless and all needing a second writer inside one
    conversion: the account's own second tab creating the chat and its file then breaking is
    answered `not_owned`; the account's own chat removed during the conversion (another
    tab, the sweep) with another account's chat appearing under the id is answered by that
    file's state, which cannot be told apart from the account's own chat damaged meanwhile,
    where `unreadable` is the true answer; and the account's own chat under an id it may not
    start (``telegram_<id>``, ``whatsapp_<user>_<jid>``) removed during the conversion is
    answered `not_owned` and not created again, the answer the gate gives such a missing id.
    `first_look` is the look before the conversion: it moves no current chat and restores
    no state, because the chat is opened again for the save.
    """
    from vaf.core.log_helper import log_attachment
    try:
        chat = session_mgr.load_or_new(session_id, user_scope_id=user_scope_id,
                                       name=f"Session {session_id}",
                                       restore_state=not first_look, repoint=not first_look)
    except Exception as err:
        log_attachment("SESSION_LOAD_FAILED", session=session_id, error=str(err))
        log("WebServer", f"set_sidebar_documents: chat {session_id} cannot be read "
                         f"({err!r}); the documents are not stored")
        if not had_file and not is_admin_identity(manager.get_connection_user_role(websocket),
                                                  manager.get_connection_user(websocket)):
            return None, "not_owned"
        return None, "unreadable"
    # allow_missing: for a free id `chat` is the unsaved one `load_or_new` opened, judged
    # as that missing id, as the gate before the conversion judged it.
    if not _ws_session_owner_ok(websocket, session_id, loaded=chat, allow_missing=True)[0]:
        log("API", f"Access denied: set_sidebar_documents {session_id} belongs to another account")
        return None, "not_owned"
    return chat, None


def _session_record_exists(session_id) -> bool:
    """Is there a file for this chat at all?

    The ownership gate cannot answer it: a record that is missing and one that
    cannot be READ both come back as `(allowed, None)`, and the two need
    opposite treatment when a delete arrives without a confirmation. An
    unreadable record must be asked about; an absent one has nothing to ask
    about, and a dialog for a chat that is already gone (a double-clicked trash
    icon, a second tab) would be a question with no subject.

    A name too long for the filesystem counts as absent, since no file can carry
    it; every other stat failure is "cannot tell" and asks.
    """
    from vaf.core.session import InvalidSessionId, existing_session_files
    try:
        return bool(existing_session_files(session_mgr.storage_dir, session_id, first=True))
    except InvalidSessionId:
        return False         # no file can live under it; the gate refuses it anyway
    except Exception:
        return True          # cannot tell -> treat as present -> ask


# The engine streamed reasoning as Rich markup, `[white dim]...[/]`, until 2026-01-29, and copies
# stored from that stream kept it; no writer has stored it since. A chat message dated before
# this day can hold it, a later one cannot, so `[dim]` in a later reply is text the model wrote.
_LEGACY_DIM_BEFORE = _date(2026, 2, 1)
_LEGACY_DIM_OPEN = re.compile(r"\[(?:white )?dim\]", re.IGNORECASE)
_LEGACY_DIM_CLOSE = re.compile(r"\[/(?:dim)?\]", re.IGNORECASE)


def _legacy_dim_pairs(text: str) -> str:
    """Each `[dim]` or `[white dim]` opener paired with the next `[/dim]` or `[/]` after it,
    the span turned into a `<think>` block; an opener with no closer after it, and everything
    after it, stays as written. One pass: the stored text is read whole, and a single regex
    with a lazy body rescans the rest of the text for every opener that has no closer, which
    is quadratic in the number of openers. Once one opener has no closer after it, no later
    one can have one, so the scan stops there."""
    out = []
    pos = 0
    while True:
        opener = _LEGACY_DIM_OPEN.search(text, pos)
        if opener is None:
            break
        closer = _LEGACY_DIM_CLOSE.search(text, opener.end())
        if closer is None:
            break
        out.append(text[pos:opener.start()])
        out.append(f"<think>{text[opener.end():closer.start()]}</think>")
        pos = closer.end()
    out.append(text[pos:])
    return "".join(out)


def _stored_before_legacy_dim_end(timestamp) -> bool:
    """True when a stored message's timestamp is an ISO date before `_LEGACY_DIM_BEFORE`;
    False for a later one, a missing one and one that cannot be read."""
    if not timestamp:
        return False
    try:
        return _datetime.fromisoformat(str(timestamp)).date() < _LEGACY_DIM_BEFORE
    except (TypeError, ValueError, OverflowError):
        return False


def _stored_reply_text(text, timestamp=None) -> str:
    """A stored assistant reply, or a stored round's text, as the reloaded chat shows it: as
    it was written, so the reload shows what the live chat showed (`arr[i]`, a Markdown link,
    a task list's `[x]`, the stop notice). Three things are done to it, all for chats stored
    before the stored copies were cleaned at write time:

    - a leading control head (`[ASYNC_ACK]`, `[SYSTEM_LOG_ONLY]`, `completion.split_control_head`)
      is taken off: a copy of the turn's return value kept it before `returned_turn_copy`;
    - VAF's own file link shows as the path it opens (`own_links_as_labels`), as the live chat
      showed it;
    - in a message dated before `_LEGACY_DIM_BEFORE`, each balanced `[dim]...[/dim]` or
      `[white dim]...[/]` pair becomes a `<think>` block.

    Nothing else is removed, escaped or converted."""
    if not text:
        return ""
    from vaf.core.completion import split_control_head
    from vaf import own_links_as_labels
    text = own_links_as_labels(split_control_head(text)[1])
    if _stored_before_legacy_dim_end(timestamp):
        text = _legacy_dim_pairs(text)
    return text


def _round_timestamp(timestamp, offset_ms: int):
    """The stored timestamp moved by `offset_ms` milliseconds, so the round entries of one
    turn carry distinct times; the stored value unchanged when it cannot be read."""
    if not offset_ms or not timestamp:
        return timestamp
    from datetime import datetime as _dt, timedelta as _td
    try:
        return (_dt.fromisoformat(str(timestamp)) + _td(milliseconds=offset_ms)).isoformat()
    except (TypeError, ValueError, OverflowError):
        return timestamp


# A turn has one round per provider call, bounded by the loop budget (`max_tool_turns_per_step`,
# default 75) plus a few guard retries. A stored number outside this range is not one the
# engine wrote, and it is read as "unknown" (0) rather than trusted.
_MAX_ROUND_NUMBER = 100_000


def _round_number(r: dict) -> int:
    try:
        number = int(r.get("round") or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    return number if 0 < number <= _MAX_ROUND_NUMBER else 0


def _round_call_ids(r: dict) -> list:
    ids = r.get("tool_call_ids")
    return [str(i) for i in ids if i is not None] if isinstance(ids, (list, tuple)) else []


def _round_entry(answer: dict, text: str, number: int, is_answer: bool) -> dict:
    """One round of a turn stored per round, as a transcript element (`history_message`): the
    answer's timestamp moved by `number - 1` ms, and the answer's turn id when it has one."""
    entry = {
        "role": "assistant",
        "content": text,
        "timestamp": _round_timestamp(answer.get("timestamp"), max(number - 1, 0)),
        "round": number,
        "roundAnswer": is_answer,
    }
    if answer.get("turnId"):
        entry["turnId"] = answer["turnId"]
    return entry


def _expand_turn_rounds(out: list, aux: list) -> list:
    """Lay out every turn whose stored answer carries its rounds (`TURN_ROUNDS_KEY`).

    For such an answer, the turn's entries since its user message are rebuilt: the stored
    tool-call messages whose calls all belong to the rounds are replaced by the rounds
    themselves, one assistant entry per round with text (`round`, `roundAnswer`, the answer's
    timestamp plus `round - 1` ms), each directly followed by the tool cards of its calls in
    stored order. Everything else of the turn (a tool no round names, a context row) keeps
    its stored order ahead of the first round. A round whose tool is missing from the store
    (the turn-end squash keeps a summary instead) is shown without the card. The rounds are
    read from a stored file, so every field is checked for its shape (`_round_number`,
    `_round_call_ids`); `_history_projection` falls back to the stored order if anything
    still fails.
    """
    if not any(a.get("rounds") for a in aux):
        return out
    result: list = []
    result_aux: list = []
    for entry, info in zip(out, aux):
        rounds = info.get("rounds")
        if not (isinstance(rounds, list) and rounds):
            result.append(entry)
            result_aux.append(info)
            continue
        start = len(result)
        while start > 0 and result[start - 1].get("role") != "user":
            start -= 1
        covered = {i for r in rounds if isinstance(r, dict) for i in _round_call_ids(r)}
        head, tools = [], {}
        for prior, prior_info in zip(result[start:], result_aux[start:]):
            calls = prior_info.get("tool_call_ids") or ()
            if prior.get("role") == "assistant" and calls and all(c in covered for c in calls):
                continue   # the stored tool-call message: its round stands in for it
            if prior.get("role") == "tool" and str(prior.get("toolId")) in covered:
                tools.setdefault(str(prior.get("toolId")), []).append(prior)
                continue
            head.append(prior)
        laid_out = list(head)
        for r in rounds:
            if not isinstance(r, dict):
                continue
            number = _round_number(r)
            text = _stored_reply_text(str(r.get("text") or ""), entry.get("timestamp"))
            if text.strip():
                laid_out.append(_round_entry(entry, text, number, bool(r.get("answer"))))
            for call_id in _round_call_ids(r):
                laid_out.extend(tools.pop(call_id, []))
        del result[start:]
        del result_aux[start:]
        result.extend(laid_out)
        result_aux.extend({} for _ in laid_out)
    return result


def _projected_image(img) -> Optional[dict]:
    """One stored image as the `{url, name}` entry the chat renders (`history_image`): a file
    on disk through /api/file (per-user isolation enforced there), a legacy inline one as a
    data URL; None for anything else."""
    if not isinstance(img, dict):
        return None
    if img.get("path"):
        from urllib.parse import quote as _urlquote
        return {"url": f"/api/file?path={_urlquote(str(img['path']))}",
                "name": img.get("name", "image")}
    if img.get("data"):
        return {"url": f"data:{img.get('mime_type', 'image/jpeg')};base64,{img['data']}",
                "name": img.get("name", "image")}
    return None


def _projected_images(images) -> list:
    """A user message's stored images as the `{url, name}` entries the chat renders, in stored
    order, the ones `_projected_image` cannot show left out. One helper for the transcript, the
    regenerate repaint and the in-flight prompt."""
    return [image for image in map(_projected_image, images or []) if image is not None]


def _file_chip(f: dict) -> dict:
    """One file a chat announced, as the chip on its answer (`history_file`): `path`, `name`
    (the file's own name when none was given), and `purpose` and `toolId` when the file has
    them."""
    chip = {"path": str(f["path"]), "name": str(f.get("name") or Path(str(f["path"])).name)}
    if f.get("purpose"):
        chip["purpose"] = str(f["purpose"])
    if f.get("toolId"):
        chip["toolId"] = str(f["toolId"])
    return chip


def _prompt_entry(content, timestamp, images=None) -> dict:
    """A message of the person the stored transcript does not hold yet, as a transcript element
    (`history_message`): a typed prompt of a queued turn, the question a regenerate asks again,
    a thinking chat's reply. `images` are the stored images (`_projected_images`)."""
    entry = {"role": "user", "content": content, "timestamp": timestamp}
    if images:
        entry["images"] = _projected_images(images)
    return entry


def _attach_created_files(out: list, created) -> list:
    """Put each file a chat announced (`runtime_state["created_files"]`) on the answer it came
    with, as `files` (`[{path, name, purpose?, toolId?}]`).

    A file with a `turnId` goes on the LAST assistant entry of that turn (round entries
    included), the bubble the live chat put it on. A file whose turn is not in the
    transcript is left out: its answer was discarded by a regenerate, or its turn still runs
    and the live replay brings it. A file without a turn (announced outside any turn) goes on
    the last assistant entry not newer than the file, the rule the live chat applies.
    """
    if not created:
        return out
    last_of_turn: Dict[str, int] = {}
    assistants: List[int] = []
    for i, entry in enumerate(out):
        if entry.get("role") != "assistant" or entry.get("kind"):
            continue
        assistants.append(i)
        tid = entry.get("turnId")
        if tid:
            last_of_turn[str(tid)] = i
    for f in created:
        if not isinstance(f, dict) or not f.get("path"):
            continue
        tid = f.get("turnId")
        if tid:
            idx = last_of_turn.get(str(tid))
        else:
            ts = str(f.get("ts") or "")
            idx = None
            for i in assistants:
                if not ts or str(out[i].get("timestamp") or "") <= ts:
                    idx = i
        if idx is None:
            continue
        chip = _file_chip(f)
        files = out[idx].setdefault("files", [])
        if not any(c.get("path") == chip["path"] for c in files):
            files.append(chip)
    return out


def _stored_entry(msg, role, content, timestamp, meta) -> dict:
    """One stored message as a transcript element (`history_message`): `role`, `content` and
    `timestamp`, the proactive bubble's `kind`, a user message's `images`, the `turnId` of a
    question and of its answer, and a tool card's `toolName`, `toolId` and `toolStatus`. `msg` is the stored
    message (a dict or a `Message`), the other four already read off it."""
    if role == "assistant":
        content = _stored_reply_text(content, timestamp)
    entry = {"role": role, "content": content, "timestamp": timestamp}
    _kind = msg.get("kind") if isinstance(msg, dict) else getattr(msg, "kind", None)
    if _kind:
        entry["kind"] = _kind   # proactive bubble tag drives the avatar animation on reload
    if role == "user" and meta and meta.get("images"):
        entry["images"] = _projected_images(meta["images"])
    if role in ("user", "assistant") and isinstance(meta, dict) and meta.get(TURN_ID_KEY):
        # Which exchange the message belongs to: live file events of the answer carry the same
        # id, and a client that sent the question finds its turn by it. The question has it
        # while it waits too (the live record's prompt), so storing it takes nothing away.
        entry["turnId"] = str(meta[TURN_ID_KEY])
    if role == "tool":
        # Metadata dict first, then the top-level keys the backend actually stores.
        tool_name = (meta.get("toolName") if meta else None) or (
            msg.get("name") if isinstance(msg, dict) else getattr(msg, "name", None))
        tool_id = (meta.get("toolId") if meta else None) or (
            msg.get("tool_call_id") if isinstance(msg, dict) else getattr(msg, "tool_call_id", None))
        tool_status = (meta.get("toolStatus") if meta else None)
        if tool_name is not None:
            entry["toolName"] = tool_name
        if tool_id is not None:
            entry["toolId"] = tool_id
        # Content present means the tool answered - unless the answer is a bounded run's
        # abort sentinel: stopped or out of time, its outcome is unknown.
        from vaf.core.tool_dispatch import abort_kind as _abort_kind
        entry["toolStatus"] = tool_status or (
            ("unknown" if _abort_kind(content) else "completed") if content else "running")
    return entry


def _history_projection(loaded, sid, prompts=()) -> list:
    """The stored session as the chat transcript the web UI renders.

    One function because there were two hand copies of this loop, and they had
    already drifted: only one of them turned a user message's images back into
    URLs, so the same chat showed its own attachments on one path and not on the
    other. Every surface that repaints a transcript goes through here.

    Not pure: for a thinking session it POPS the stored user reply, which is
    what makes that reply appear exactly once. Both copies did this, and moving
    it here keeps that property rather than duplicating the side effect.

    A turn stored per generation round (`TURN_ROUNDS_KEY` on its answer) is shown
    the way it streamed: one entry per round, each followed by the tool cards of
    the calls it made (`_expand_turn_rounds`). Every other message projects as it
    always did.

    `prompts` are messages the store does not hold yet (`_prompt_entry` results, or the live
    record's prompts of running turns, `_unstored_prompts`); they go last.
    """
    out = []
    # Per entry of `out`: the ids of the tool calls a stored assistant message made, and the
    # rounds its metadata carries. Kept beside `out`, not in it: the entries are the wire
    # shape, and these two only decide how a turn stored per round is laid out.
    aux = []
    for msg in getattr(loaded, "messages", None) or []:
        role = msg.get("role") if isinstance(msg, dict) else getattr(msg, "role", "user")
        content = msg.get("content") if isinstance(msg, dict) else getattr(msg, "content", "")
        timestamp = msg.get("timestamp") if isinstance(msg, dict) else getattr(msg, "timestamp", None)
        meta = (msg.get("metadata") if isinstance(msg, dict) else getattr(msg, "metadata", None)) or {}
        out.append(_stored_entry(msg, role, content, timestamp, meta))
        _calls = (msg.get("tool_calls") if isinstance(msg, dict) else getattr(msg, "tool_calls", None)) or []
        aux.append({
            "tool_call_ids": tuple(str(c.get("id")) for c in _calls if isinstance(c, dict) and c.get("id")),
            "rounds": meta.get(TURN_ROUNDS_KEY) if (role == "assistant" and isinstance(meta, dict)) else None,
        })

    # Display only: a stored rounds entry this cannot lay out must never cost the chat its
    # history, so the stored order is kept and the reason is logged.
    try:
        out = _expand_turn_rounds(out, aux)
    except Exception as exc:
        append_domain_log("webui", f"turn rounds not laid out for {sid}: {type(exc).__name__}: {exc}")
    # Display only, like the rounds: files that cannot be placed never cost the transcript.
    try:
        out = _attach_created_files(
            out, (getattr(loaded, "runtime_state", None) or {}).get(CREATED_FILES_KEY))
    except Exception as exc:
        append_domain_log("webui", f"created files not placed for {sid}: {type(exc).__name__}: {exc}")

    if sid and str(sid).startswith("thinking_"):
        try:
            from vaf.core.thinking_mode import pop_user_reply_for_session
            reply_data = pop_user_reply_for_session(sid)
            if reply_data:
                preview = (reply_data.get("reply") or "").strip()
                if preview:
                    out.append(_prompt_entry(f"User replied: {preview}", reply_data.get("at")))
        except Exception:
            pass
    out.extend(prompts)
    return out


def _session_is_active(session_id, besides=()) -> bool:
    """Is a turn running or queued in THIS chat - the queue is the authority. `besides`: turn
    ids that do not count (`_Unstored.over`).

    The former construction (registered agent's _session_id plus the global
    latest_state status) could not answer this: only worker 1 is registered,
    latest_state.status is one field for the whole process and the headless
    product path never writes it, so parallel workers made the answer wrong in
    both directions. TaskQueue.is_busy_for_session reads the same in-flight
    set the workers maintain, so it is right for every worker and every user.
    """
    if not session_id:
        return False
    try:
        from vaf.core.task_queue import TaskQueue
        return TaskQueue().is_busy_for_session(str(session_id), besides=besides)
    except Exception:
        return False


def _session_chat_wait(session_id):
    """`{position, eta_ms, more}` of this chat's first queued turn (the `chat_wait_place`
    shape of vaf/harness/ws_protocol.py), or None: a reload or a chat switch shows the place
    again at once instead of waiting for the next change."""
    if not session_id:
        return None
    try:
        from vaf.core.task_queue import TaskQueue
        info = TaskQueue().wait_for_session(str(session_id))
    except Exception:
        return None
    if info is None:
        return None
    position = int(info.position)
    return {"position": position, "eta_ms": _eta_ms(info), "more": _beyond_counted(position)}


def _session_activity(session_id, besides=()) -> dict:
    """The activity fields of a `history_update`: is a turn running or queued, its status
    label, and the queued turn's place. One helper for every history_update built from the
    stored transcript, so a new field reaches all of them. `besides`: turns that are over for
    the transcript being sent, although the queue still holds them for a moment."""
    sid = str(session_id or "")
    active = _session_is_active(sid, besides)
    return {"isActive": active,
            "currentStatus": _session_status_label(sid) if active else "idle",
            "chatWait": _session_chat_wait(sid)}


def _stored_turn_ids(loaded) -> set:
    """The turn ids the stored transcript carries (`TURN_ID_KEY` on the person's message and on
    the answer)."""
    out = set()
    for msg in getattr(loaded, "messages", None) or []:
        meta = (msg.get("metadata") if isinstance(msg, dict) else getattr(msg, "metadata", None)) or {}
        if isinstance(meta, dict) and meta.get(TURN_ID_KEY):
            out.add(str(meta[TURN_ID_KEY]))
    return out


def _unstored_prompts(prompts: list, loaded) -> list:
    """The prompts of running or queued turns that the stored transcript does not have yet.
    The record keeps a prompt until its turn leaves the queue, which is after the runner saved
    it, so for a moment a prompt is in both; the stored copy wins. Matched by turn id, never by
    text: two identical questions queued in a row are two turns."""
    stored = _stored_turn_ids(loaded)
    return [p for p in prompts or [] if str(p.get("turnId") or "") not in stored]


def _chat_owner(loaded) -> Optional[str]:
    """The account that owns a chat, the rule every ownership reader applies: its recorded
    scope, and a scopeless legacy chat is the local admin's."""
    scope = (getattr(loaded, "metadata", None) or {}).get("user_scope_id")
    if scope is not None:
        return str(scope)
    try:
        from vaf.core.config import get_local_admin_scope_id
        return str(get_local_admin_scope_id())
    except Exception:
        return None


# ── Opening a chat: a turn is in the history or in the replay, never in both, never in neither
#
# The runner ends a turn in four steps on its own thread: it publishes the end, stores the chat,
# says that the turn left the queue (its live record goes) and frees the chat. A view is read in
# two parts, the transcript and the record, so any of those steps can fall between them. What
# decides is the transcript that is being sent: a turn it holds is over for this view, and a
# turn it does not hold is replayed, also when the queue is done with it by now. Between the two
# frames nothing of the chat goes out live (`WebInterfaceManager.opening`).


class _NoLongerAllowed(Exception):
    """The chat was read once more and the ownership gate refused what it found."""


class _Look(NamedTuple):
    """One look at a chat's turns. The queue is asked first: a turn that is off the record after
    the queue still named it has been stored since, never the other way round."""

    busy: bool          # a turn the transcript does not hold runs or waits
    snap: dict          # the live record of the chat (`LiveViewLedger.snapshot`), turns included


class _Stored:
    """The transcript that is being sent, as far as the live record is judged by it. Read once
    for all the looks at the record: hiding the credentials in every stored answer costs half a
    second in a chat that holds many of them."""

    def __init__(self, loaded, sid: str) -> None:
        self.loaded, self.sid = loaded, sid

    @functools.cached_property
    def turns(self) -> set:
        return _stored_turn_ids(self.loaded)

    @functools.cached_property
    def words(self) -> dict:
        """The answers that carry no turn id, as the live record has them, each with the time it
        was stored last (seconds; never too old when the file names none)."""
        out: dict = {}
        for msg in getattr(self.loaded, "messages", None) or []:
            read = msg.get if isinstance(msg, dict) else lambda key, _m=msg: getattr(_m, key, None)
            meta = read("metadata") or {}
            if read("role") == "assistant" and not (isinstance(meta, dict) and meta.get(TURN_ID_KEY)):
                text = str(_chat_text(read("content"), self.sid) or "").strip()
                try:
                    at = _datetime.fromisoformat(str(read("timestamp"))).timestamp()
                except (ValueError, OSError, OverflowError):
                    at = float("inf")
                out[text] = max(at, out.get(text, at))
        return out


class _Unstored(NamedTuple):
    """What the live record has beyond a transcript."""

    events: list        # the record's events without those of the turns that are over
    over: frozenset     # those turns, "" for VAF's own words
    words_ended: bool   # VAF's own words have ended, and the transcript does not hold them


def _look_at_turns(stored: _Stored, kept=None) -> _Look:
    """`kept`: what the turns that left since had shown (`keep_leaving`), read with the record."""
    busy = _session_is_active(stored.sid, stored.turns)
    return _Look(busy, manager.live_view.snapshot(
        stored.sid, active=True, owner=_chat_owner(stored.loaded), kept=kept))


def _own_words(event) -> bool:
    """An event of a turn that names none: VAF speaks by itself, about a helper that is done
    (the runner's drain, which holds the chat by a claim and never leaves the queue)."""
    return event.get("type") in TURN_EVENT_TYPES and not event.get("turnId")


def _stored_words_end(events: list, stored: _Stored) -> int:
    """The index of the last event of VAF's own words that the transcript holds already, -1 when
    it holds none. They carry no turn id, neither live nor stored, so the text of their end
    decides, and its time: "Done." stored before this end was heard is an earlier message of the
    same words. The runner stores a message right after its end, and the loop can record that
    end a moment later (SAME_WORDS_S). Words longer than the record's limit are cut there, match nothing and are
    replayed."""
    for i in range(len(events) - 1, -1, -1):
        if events[i].get("type") == "message_complete" and _own_words(events[i]):
            said = str(_chat_text(events[i].get("content"), stored.sid) or "").strip()
            if said and stored.words.get(said, 0.0) >= float(
                    events[i].get(SAID_AT) or 0.0) - SAME_WORDS_S:
                return i
    return -1


# How late the loop may record an end after its message was stored, in seconds. Two messages of the
# same words are further apart than that: the model writes the second one in between.
SAME_WORDS_S = 2.0


def _unstored(events: list, stored: _Stored, left=()) -> _Unstored:
    """`events` of the live record judged against the stored transcript. `left`: turns the queue
    is done with, stored or not."""
    cut = _stored_words_end(events, stored)
    kept = [e for i, e in enumerate(events) if e.get("type") not in TURN_EVENT_TYPES
            or (str(e["turnId"]) not in stored.turns if e.get("turnId") else i > cut)]
    words = {e["type"] for e in kept if _own_words(e)}
    over = stored.turns | {str(tid) for tid in left}
    if cut >= 0 and not words & {"agent_message_update", "tool_update", "message_complete"}:
        over.add("")
    return _Unstored(kept, frozenset(over), "message_complete" in words)


def _stored_meanwhile(look: _Look, stored: _Stored, seen) -> bool:
    """Was something stored between the load of the transcript and this look at the record? A
    turn that was on record before the load (`seen`) and is in neither now, or VAF's own words
    that have ended in a chat where nothing runs any more."""
    on_record = {str(e.get("turnId") or "") for e in look.snap["events"]
                 if e.get("type") in TURN_EVENT_TYPES}
    on_record |= {str(p.get("turnId") or "") for p in look.snap["prompts"]}
    if set(seen) - on_record - stored.turns:
        return True
    return not look.busy and _unstored(look.snap["events"], stored).words_ended


def _claimed_after(ended: Optional[float], sid: str) -> bool:
    """Is the chat held by a claim made after VAF's words on record ended? Then a second helper
    is being summed up and nothing was said about it yet: the stored words do not end that."""
    from vaf.core.task_queue import TaskQueue
    since = TaskQueue().claimed_since(sid)
    return since is not None and ended is not None and since > ended


def _live_history_update(loaded, sid: str, *, auto_load: bool = False,
                         stored: Optional[_Stored] = None, look: Optional[_Look] = None) -> dict:
    """The `history_update` of a chat a connection opens: the stored transcript, the prompts
    of its running turns appended (the runner stores them only with the answer, the
    regenerate repaint's precedent), and `live` when a running turn is on record, whose
    events the `live_replay` sent right after it brings (`_send_live_view`). `isActive` and
    `live` count no turn that this transcript holds already. `auto_load` adds `autoLoad: true`,
    last: the server picked this chat at connect. `stored` and `look`: the ones the caller
    judged the transcript by."""
    stored = stored or _Stored(loaded, sid)
    look = look or _look_at_turns(stored)
    prompts = look.snap["prompts"] if look.busy else []
    events, over, _ended = _unstored(look.snap["events"], stored, look.snap["left"])
    if "" in over and _claimed_after(look.snap["words_ended"], sid):
        over -= {""}
    activity = _session_activity(sid, over)
    on_record = (any(str(p.get("turnId") or "") not in over for p in prompts)
                 or any(e.get("type") in TURN_EVENT_TYPES for e in events))
    frame = {"type": "history_update",
             "messages": _history_projection(loaded, sid, _unstored_prompts(prompts, loaded)),
             "sessionId": sid, **activity, "live": bool(activity.get("isActive") and on_record)}
    if auto_load:
        frame["autoLoad"] = True
    return frame


def _replay_events(stored: _Stored, before: _Look, kept) -> tuple:
    """The events of the `live_replay` that belongs to the transcript `stored`: the worker views
    and the preview place as they are, and the events of every turn the transcript does not
    hold, those of the turns that left the queue since the history was built (`kept`) first,
    because they ran first. `before`: the look the history was built on. A turn that was on
    record then and that no queue knows, then or now, is not replayed: nothing would ever end
    it. And the number of the newest event the record had by then."""
    look = _look_at_turns(stored, kept)
    ran = look.busy or before.busy
    events = look.snap["gone"] + [
        e for e in look.snap["events"] if ran or e.get("type") not in TURN_EVENT_TYPES
        or e not in before.snap["events"]]
    return ([{k: v for k, v in e.items() if k != SAID_AT}
             for e in _unstored(events, stored).events], look.snap["number"])


def _why(exc: BaseException) -> str:
    """The class and the text of an exception, for the log."""
    return f"{type(exc).__name__}: {exc}"


# What a chat that cannot be opened is answered with, to a load and to a message for it.
CHAT_UNREADABLE = ("This chat's file is there, but VAF cannot read it. VAF's log usually names the "
                   "reason.")


def _why_unreadable(loaded, sid) -> Optional[str]:
    """Why this chat cannot be opened, for the log; None when it can, or when it has no file yet
    (the first message creates it). `loaded`: the chat as the ownership gate read it. The
    history is built and thrown away, as a load builds it: an answer could not be stored in a
    file nobody can read, and the agent would fail on a message the history fails on."""
    try:
        if loaded is None:
            if not _chat_file_exists(sid):
                return None
            loaded = session_mgr.load(sid, repoint=False)
        _history_projection(loaded, None)       # no id: nothing is taken out of its store
    except Exception as exc:
        return _why(exc)
    return None


def _chat_file_exists(sid) -> bool:
    """Is there a file under this chat's id. True when nobody can tell."""
    from vaf.core.session import existing_session_files
    try:
        return bool(existing_session_files(session_mgr.storage_dir, sid, first=True))
    except Exception:
        return True


# How many chats of the list the server tries at connect before it opens a new one.
AUTO_LOAD_TRIES = 3


def _frame_text(payload: dict) -> str:
    """A frame as the text `send_json` sends, byte for byte. That text can hold half a surrogate
    pair (a stored chat file or a tool's output can), which no text frame can carry: such a
    frame goes out with escapes, which every JSON reader takes."""
    text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    if not text.isascii():
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            text = json.dumps(payload, separators=(",", ":"))
    return text


def _live_view_text(stored: _Stored, before: _Look, kept) -> tuple:
    """The chat's live record as the one `live_replay` frame behind its `history_update`: always
    exactly one, empty when nothing is on record or when it cannot be built, so the page can
    draw a running chat's transcript and its live events together instead of guessing whether
    more is coming.

    Only ever for a connection that already passed the chat's ownership gate and is subscribed
    to it, and with the chat's current owner, so a record kept for another account is never
    sent. The arguments, and the number that comes with the text: `_replay_events` (0 when the
    replay is empty because it could not be built)."""
    sid = stored.sid
    try:
        events, number = _replay_events(stored, before, kept)
        return _frame_text({"type": "live_replay", "sessionId": sid, "events": events}), number
    except Exception as exc:
        append_domain_log("webui", f"live record of {sid} not replayed: {_why(exc)}")
        return _frame_text({"type": "live_replay", "sessionId": sid, "events": []}), 0


def _open_question(loaded, sid: str) -> Optional[dict]:
    """The confirmation the chat is waiting on, if any, sent after its history and its live
    record: the browser opened the chat after the dialog was pushed (a reload, a second
    window, a dropped connection). Only for a connection that was just sent this chat's
    history, so the question goes to nobody else."""
    from vaf import pending_confirmation
    return pending_confirmation(sid)


def _sidebar_restored(loaded, sid: str) -> Optional[dict]:
    """The chat's sidebar documents, without their base64 data (too large): the page shows the
    attached names again from these slim entries."""
    saved = _stored_sidebar_documents(loaded)
    if not saved:
        return None
    return {
        "type": "sidebar_documents_restored",
        "contents": [as_stored(d) for d in saved],
        "sessionId": sid,
    }


async def _open_chat_view(websocket, sid: str, loaded, seen, *, auto_load: bool = False):
    """Send a chat to the connection that opens it (`load_session`, and the chat the server
    picks at connect): its `history_update`, one `live_replay`, then its artifact, its open
    question and its sidebar documents. Returns the transcript that was sent and the frame.

    `loaded` passed the ownership gate, or is the connection's own newest chat. `seen`: the turns
    on record before `loaded` was read (`turn_ids`).

    What fails before the first frame leaves the connection on the chat it had and is raised for
    the caller to answer. Once the connection is subscribed nothing raises: the chat is on
    screen, and a part that fails costs only itself."""
    with manager.live_view.keep_leaving(sid, _chat_owner(loaded)) as kept:
        stored = _Stored(loaded, sid)
        look = _look_at_turns(stored)
        if _stored_meanwhile(look, stored, seen):
            # Read once more, and never in a loop: every turn of this look was on record before
            # this read, so it is in the one or in the other.
            loaded = session_mgr.load(sid)
            if not _ws_session_owner_ok(websocket, sid, loaded=loaded)[0]:
                raise _NoLongerAllowed(f"chat {sid} changed its owner while it was opened")
            stored = _Stored(loaded, sid)
        frame = _live_history_update(loaded, sid, auto_load=auto_load, stored=stored, look=look)
        text = _frame_text(frame)
        # Subscribed once the frame stands, with no await in between: an event of this chat
        # reaches the connection behind its history. And behind its replay (`opening`), which is
        # read right before its own send: an event recorded by then is in it, and a later one
        # goes out after it, so none is lost and none comes before what it belongs to.
        manager.subscribe_to_session(websocket, sid)
        view = manager.opening(websocket, sid, _chat_owner(loaded))
        try:
            await websocket.send_text(text)
            text, view.number = _live_view_text(stored, look, kept)
            await websocket.send_text(text)
            manager.release(websocket, view)
        except Exception as exc:
            manager.release(websocket, view, sent=False)
            append_domain_log("webui", f"chat {sid} not sent: {_why(exc)}")
            return loaded, frame
    for build in (_build_artifact_payload, _open_question, _sidebar_restored):
        try:
            payload = build(loaded, sid)
            if payload:
                await websocket.send_text(_frame_text(payload))
        except Exception as exc:
            append_domain_log("webui", f"{build.__name__} of {sid} not sent: {_why(exc)}")
    return loaded, frame


def _recording_notify(send, session_id):
    """`notify` for an upload whose preview events go to the uploading socket only: the chat's
    record keeps the preview's place too, so a reconnect or another tab shows it."""
    async def _notify(payload: dict):
        if session_id and isinstance(payload, dict):
            manager.record_live(session_id, {**payload, "sessionId": session_id})
        return await send(payload)
    return _notify


def _session_status_label(session_id) -> str:
    """Status text for an ACTIVE session's history_update.

    latest_state.status is process-global, so it may only be shown when the one
    registered agent is provably on this session (its chat, ``current_session_id``;
    ``_session_id`` is the agent's tracking id and never a chat's); any other busy
    session gets the neutral label rather than another chat's status.
    """
    try:
        if (manager.agent_instance and
                getattr(manager.agent_instance, "current_session_id", None) == str(session_id)):
            return manager.latest_state.get("status", "working")
    except Exception:
        pass
    return "working"


def _refresh_after_forget(session_id=None, transcript_scrubbed=False, **_):
    """A save of this chat has just replaced a credential the agent stored
    (vaf/core/forget_secrets.py). The browser still holds the person's message as typed, on
    screen and in its local cache: drop the cache and hand every view of the chat the
    stored transcript, the same two events a regenerated answer sends."""
    if not transcript_scrubbed or not session_id:
        return
    try:
        loaded = session_mgr.load(str(session_id))
    except Exception:
        return
    sid = str(session_id)
    _send_to_chat_viewers(sid, {"type": "context_checkpoint", "session_id": sid})
    _send_to_chat_viewers(sid, {
        "type": "history_update",
        "messages": _history_projection(loaded, sid),
        **_session_activity(sid),
    })


def _send_to_chat_viewers(session_id: str, payload: dict) -> None:
    """From any thread, to the connections subscribed to this chat and nobody else. The
    forget refresh carries the whole transcript, so it must not take `_push_session_update`:
    that one reroutes to the room owner while worker 1's agent runs a room turn (or the chat
    has a room-ordered task), which with several workers is another chat's room. Without a
    live server loop there is no connection to refresh."""
    wi = get_web_interface()
    loop = wi._get_dispatch_loop()
    if loop is None:
        return
    payload["sessionId"] = session_id
    try:
        asyncio.run_coroutine_threadsafe(wi.broadcast_to_session(session_id, payload), loop)
    except Exception:
        pass


from vaf.core.forget_secrets import add_listener as _add_forget_listener
_add_forget_listener(_refresh_after_forget)


class RouterRow(NamedTuple):
    """One row of ROUTER_TABLE: which router a new instance mounts, and how."""

    label: str                  # names the row in the log lines
    module: str                 # imported when an instance is built
    attr: str = "router"        # the APIRouter in that module
    mount: Optional[Dict[str, Any]] = None  # include_router keyword arguments
    when: Optional[tuple] = None  # (config key, default): mounted only when true at build time


# The routers every instance mounts, in mount order. Each router keeps its own internal
# order; between the routers and this module's own `router` no path template matches
# another's path with the same method, so the order of the rows does not change routing.
# A row that fails to import or to mount is logged and skipped, and the other rows still
# mount: one broken integration must not take the whole server down.
ROUTER_TABLE: "tuple[RouterRow, ...]" = (
    RouterRow("Memory system", "vaf.memory.routes", "memory_router",
              {"prefix": "/api/memory", "tags": ["memory"]}, when=("memory_enabled", True)),
    RouterRow("Discord integration", "vaf.api.discord_routes"),
    RouterRow("Telegram integration", "vaf.api.telegram_routes"),
    RouterRow("WhatsApp integration", "vaf.api.whatsapp_routes"),
    # The central contact list with its personal file.
    RouterRow("Contacts", "vaf.api.contact_routes"),
    # Settings, Connections: which channels let contacts in.
    RouterRow("Front Office", "vaf.api.front_office_routes"),
    # The inbox window and the footer badge (docs/integrations/INBOX.md).
    RouterRow("Inbox", "vaf.api.inbox_routes"),
    # What the agent prepared and the person has not sent yet.
    RouterRow("Outbox", "vaf.api.outbox_routes"),
    # The caller's own secrets for their agent's commands; names only.
    RouterRow("Secrets", "vaf.api.secrets_routes"),
    # The caller's own SSH key and confirmed servers; nothing secret.
    RouterRow("SSH", "vaf.api.ssh_routes"),
    # The caller's own confirmed FTP servers; nothing secret.
    RouterRow("FTP", "vaf.api.ftp_routes"),
    # The caller's own sandbox environments; admins may see all.
    RouterRow("Sandbox environment", "vaf.api.sandbox_routes"),
    # Each account signs in to an MCP server on its own (mcp_oauth.py).
    RouterRow("MCP sign-in", "vaf.api.mcp_routes"),
    # Pairing for the caller's own account, devices, the relay switch, and the direct
    # WebSocket /api/app-link (inner TLS only; vaf/core/app_link).
    RouterRow("Veyllo App", "vaf.api.app_link_routes"),
    RouterRow("Auth", "vaf.api.auth_routes"),
    # Admin only.
    RouterRow("User management", "vaf.api.user_routes"),
    # Topology, status.
    RouterRow("Network", "vaf.api.network_routes"),
    RouterRow("User persona", "vaf.api.user_persona_routes"),
    # The onboarding's connections step; the config is also available over the WebSocket.
    RouterRow("Config REST API", "vaf.api.config_routes"),
    RouterRow("TTS", "vaf.api.tts_routes"),
    # Admin only; the ElevenLabs model and voice pickers.
    RouterRow("Voice catalog", "vaf.api.voice_routes"),
    # OAuth2 PKCE and the accounts.
    RouterRow("Email integration", "vaf.api.email_routes"),
    # The mail engine (docs/integrations/EMAIL_CLIENT.md).
    RouterRow("Mail", "vaf.api.mail_routes"),
    # OAuth2 PKCE, sync and the accounts.
    RouterRow("Cloud storage", "vaf.api.cloud_routes"),
    # OAuth2 and the accounts.
    RouterRow("GitHub integration", "vaf.api.github_routes"),
    # Status and events; the same OAuth as email.
    RouterRow("Calendar", "vaf.api.calendar_routes"),
    # Admin only: the debug log reader.
    RouterRow("Logs", "vaf.api.logs_routes"),
    # The live sub-agent units and their kill.
    RouterRow("Supervisor", "vaf.api.supervisor_routes"),
    # Admin only: the protection modules' status.
    RouterRow("Security", "vaf.api.security_routes"),
    # Admin only: service status, repair and update.
    RouterRow("System", "vaf.api.system_routes"),
    # Admin only: the background agent's status (Logs, Overview).
    RouterRow("Thinking status", "vaf.api.thinking_routes"),
    # Working memory, plan, intent, team state.
    RouterRow("Agent Brain", "vaf.api.brain_routes"),
)


def _mount_routers(app: FastAPI, label: str) -> int:
    """Mount every ROUTER_TABLE row on `app`; return how many were mounted."""
    mounted = 0
    switched_off = 0
    for row in ROUTER_TABLE:
        if row.when is not None and not Config.get(*row.when):
            log("WebServer", f"{row.label} routes not mounted: {row.when[0]} is off")
            switched_off += 1
            continue
        try:
            module = importlib.import_module(row.module)
            app.include_router(getattr(module, row.attr), **(row.mount or {}))
            mounted += 1
        except ImportError as e:
            log("WebServer", f"{row.label} routes not available: {e}")
        except Exception as e:
            log("WebServer", f"Failed to mount {row.label} routes: {e}")
    # A row switched off by its setting is not a failure; the count says so apart, so that a
    # short count without it points at a row that failed to mount.
    off = f" ({switched_off} switched off)" if switched_off else ""
    log("WebServer", f"{label}: mounted {mounted} of {len(ROUTER_TABLE)} route groups{off}")
    return mounted


# Security headers middleware (always active, stronger in network mode)
from starlette.middleware.base import BaseHTTPMiddleware as _BaseHM
from starlette.requests import Request as _Req
from starlette.responses import Response as _Resp

class _SecurityHeadersMiddleware(_BaseHM):
    """Add security headers to all responses: the API set to the backend's own paths, the page
    set (vaf.harness.ui_bundle.PAGE_SECURITY_HEADERS: no Permissions-Policy, which would switch
    off the web interface's microphone) to every path of the web interface
    (vaf.auth.middleware.is_ui_path)."""

    # The one lane that is MEANT to be framed, and only by us. The interactive
    # browser's viewer is a page served by this server and displayed inside the
    # web UI's own browser window; a blanket DENY makes the browser fetch it
    # (200 in the access log) and then refuse to paint it, which reads as a
    # window that loads and dies. SAMEORIGIN rather than dropping the header:
    # the viewer travels the same front door as the UI framing it, so an
    # embedder on any other origin is still refused. Everything else keeps DENY.
    _FRAMEABLE_PREFIX = "/api/browser-vnc/"

    async def dispatch(self, request: _Req, call_next):
        response: _Resp = await call_next(request)
        _path = request.scope.get("path") or ""
        from vaf.auth.middleware import is_ui_path
        if is_ui_path(_path):
            from vaf.harness.ui_bundle import PAGE_SECURITY_HEADERS
            for _name, _value in PAGE_SECURITY_HEADERS:
                response.headers[_name] = _value
        else:
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["X-Frame-Options"] = (
                "SAMEORIGIN" if _path.startswith(self._FRAMEABLE_PREFIX) else "DENY"
            )
            response.headers["X-XSS-Protection"] = "1; mode=block"
            response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
            response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        # HSTS only when TLS is active, and a year only for a dialled DNS name that is neither
        # localhost nor one of this machine's own names (binding.hsts_for_host: a year there
        # would upgrade every plain-HTTP port of that name, the Web UI's included; those get
        # max-age=0; never includeSubDomains). Behind the integrated proxy the dialled host
        # arrives as X-Forwarded-Host.
        if Config.get("local_network_tls_enabled", False):
            from vaf.network.binding import hsts_for_host
            _hsts = hsts_for_host(request.headers.get("x-forwarded-host")
                                  or request.headers.get("host"))
            if _hsts:
                response.headers["Strict-Transport-Security"] = _hsts
        return response


# The middleware stack, OUTERMOST FIRST. The order is a security decision
# (docs/setup/NETWORK_FEATURES.md, Middleware Execution Order), pinned literally per instance
# by tests/test_network_mode_layers.py:
# - _SecurityHeadersMiddleware, outermost: every answer of the layers inside it, a 403 of the
#   guard included, carries the headers.
# - ForeignOriginGuard, always on, in every mode: a page that is not VAF's own gets neither
#   the tokenless owner trust nor the cookie's. Outside the network layers and CORS, so it
#   decides before either (vaf/auth/middleware.py, ForeignOriginGuard).
# - NetworkModeLayers: the address check, the sign-in check and the rate limit, chosen on
#   every request from the Local Network setting, so a toggle takes effect without a new
#   instance, and with the setting off only this machine is served (the docstring in
#   vaf/auth/middleware.py has the whole stack). The layers are imported at module level
#   there: a failure fails this import, it never leaves network mode without its checks.
# - OwnOriginCORSMiddleware, innermost. CORS admits at most one origin: the web interface's
#   development server, and only when VAF_WEB_UI_DEV_ORIGIN names it (binding.
#   is_own_frontend_origin); without it the list is empty. The pages VAF ships are served by
#   this server and reach the API same-origin, and LAN browsers come through the HTTPS proxy
#   same-origin too. The guard refuses a foreign preflight before this could answer it
#   (docs/setup/NETWORK_FEATURES.md, CORS Configuration).
MIDDLEWARE_STACK = (
    _SecurityHeadersMiddleware,
    ForeignOriginGuard,
    NetworkModeLayers,
    OwnOriginCORSMiddleware,
)


def install_middleware(app: FastAPI) -> None:
    """Add MIDDLEWARE_STACK to `app`. Starlette makes the middleware added LAST the outermost,
    so the stack is added innermost first."""
    for layer in reversed(MIDDLEWARE_STACK):
        app.add_middleware(layer)


log("WebServer", "Module initialization complete")


def _mcp_servers_payload(agent, *, admin: bool) -> list:
    """
    Build the MCP-server list shown in the Settings UI: each configured server from the manifest,
    merged with its live connection status (connected / tool_count / error) from the agent's last
    discovery. Used by `get_mcp_servers` and returned directly in create/update/delete replies so
    the UI list updates without a separate refetch round-trip. An account that is no
    administrator gets names and state only: a command or an address can hold a token.
    """
    # The framework builds it (vaf.core.mcp_registry.servers_for_display): env names without
    # values and whether a token is stored, never a secret. This list used to send the
    # manifest's env as it was, API keys included, to the admin's browser.
    from vaf.core.mcp_registry import servers_for_display
    return servers_for_display(getattr(agent, "_mcp_server_status", {}) or {}, admin=admin)


def _attach_learned_states(tools_list: list) -> list:
    """Annotate each tool entry with its Whare Wananga learned_state (best-effort).

    learned_state in {"unlearned","learning","learned","stale"} (derived from the
    tool_knowledge store). Surfaced in the Settings tool list. Never raises.
    """
    try:
        from vaf.whare_wananga import learned_states
        from vaf.whare_wananga.preconditions import tool_precondition
        names = [e.get("name", "") for e in tools_list]
        states = learned_states(names)
        for e in tools_list:
            nm = e.get("name", "")
            e["learned_state"] = states.get(nm, "unlearned")
            pc = tool_precondition(nm)
            e["requires_config"] = pc["requires_config"]
            e["configured"] = pc["configured"]
    except Exception:
        pass
    return tools_list


class _ToolsUnreadable(RuntimeError):
    """What an account may use could not be read, so there is no list to send it."""


def _tools_list_for(agent, scope, role) -> List[dict]:
    """The tool list ONE account is offered: only what it may see and use.

    It feeds the '/' suggestions, the sub-agent hotbar and Settings. Left out are the custom
    tools shared with others and what the admin took away from the account; the exemptions (no
    scope, admin) live inside `account_allows_tool`, so this cannot drift from the funnel's own
    answer. An answer that cannot be read raises `_ToolsUnreadable`: the caller sends an empty
    list, never an unrestricted one, and asks again later (`_send_tools_list`).

    Without an agent (the server is starting) the tool modules answer, under the same account
    question. Never call it on the event loop: the account's list is read from the database,
    and the loop would stand still for as long as that takes."""
    from types import SimpleNamespace

    from vaf import account_allows_tool
    from vaf.core.custom_tools_registry import (
        get_all_custom_tool_names,
        get_tool_manifest_entry,
        get_visible_tool_names_for_user,
    )
    from vaf.core.tool_contract import tool_list_entry

    def allowed(name: str, tool) -> bool:
        try:
            return account_allows_tool(name, scope, role, tool=tool)
        except Exception as exc:
            raise _ToolsUnreadable(name) from exc

    if not (agent and hasattr(agent, "tools")):
        return [entry for entry in _scan_tool_modules()
                if allowed(entry["name"], SimpleNamespace(
                    account_opt_in=entry.get("account_opt_in", False)))]

    is_admin = is_admin_identity(role, scope)
    all_custom = set(get_all_custom_tool_names())
    # None asks for every custom tool, which is the admin's view.
    visible_custom = set(get_visible_tool_names_for_user(None if is_admin else scope))
    tools_list = []
    for name, tool in list(agent.tools.items()):
        is_custom = name in all_custom
        if is_custom and not is_admin and name not in visible_custom:
            continue
        if not allowed(name, tool):
            continue
        entry = {
            **tool_list_entry(name, tool),
            # The page renders its management controls from these two.
            "is_custom": is_custom,
            "can_manage": is_admin,
        }
        meta = get_tool_manifest_entry(name) if is_custom else None
        if meta:
            entry["shared_with"] = meta.get("shared_with", ["*"])
            entry["created_by"] = meta.get("created_by", "")
            entry["updated_at"] = meta.get("updated_at", "")
        tools_list.append(entry)
    return _attach_learned_states(tools_list)


# Counts the changes `_broadcast_tools_update` was called for. Event loop only.
_tools_change = 0


async def _send_tools_list(manager, websocket) -> None:
    """Send one connection its account's tool list. The only sender of `tools_list`.

    Built on a thread, where the account's permissions can be read from the database. When the
    tools changed meanwhile (`_broadcast_tools_update`), it is built again: sent last, the
    older list would replace the newer one.

    Permissions that cannot be read (the database is still starting) give an empty list, and
    the right one follows without the client asking (`_send_tools_again_later`)."""
    scope = manager.get_connection_user(websocket)
    role = manager.get_connection_user_role(websocket)
    while True:
        change = _tools_change
        try:
            tools_list = await asyncio.to_thread(_tools_list_for, manager.agent_instance, scope, role)
        except _ToolsUnreadable:
            tools_list = []
            _send_tools_again_later(manager)
        if change == _tools_change:
            break
    await websocket.send_json({"type": "tools_list", "tools": tools_list})


# The one pending `_broadcast_tools_update` after an unreadable permission. Event loop only.
_tools_retry: Optional[asyncio.Task] = None


def _send_tools_again_later(manager) -> None:
    """Send every connection its list again once the auth store may be asked again. One
    pending task however many lists failed; a list that fails then asks for the next one, and
    with no connection left nothing does."""
    global _tools_retry
    if (_tools_retry is not None and not _tools_retry.done()
            and _tools_retry.get_loop() is asyncio.get_running_loop()):
        return

    async def _later() -> None:
        global _tools_retry
        from vaf.auth import permissions
        await asyncio.sleep(permissions._STORE_DOWN_S + 1.0)
        _tools_retry = None
        await _broadcast_tools_update(manager)

    _tools_retry = asyncio.create_task(_later())


async def _broadcast_tools_update(manager) -> None:
    """
    Send every connection its own account's tool list again: after a custom-tool or MCP
    server change, and when the agent becomes ready. One list per connection, never one
    payload for all.

    A connection that is still being set up has no account yet, and no account reads as
    unrestricted. It is passed over: its first list follows as soon as it has one.
    """
    global _tools_change
    if not manager:
        return
    _tools_change += 1
    for ws in list(manager.active_connections):
        try:
            if manager.get_connection_user(ws):
                await _send_tools_list(manager, ws)
        except Exception as exc:
            # A connection that is gone, or one list that failed: the others get theirs.
            log_uvicorn.debug("tools_list not sent: %s", exc)


async def _broadcast_skills_update(manager) -> None:
    """
    Push a refreshed skills_list to every connected WebSocket client after any
    skill mutation (create / update / delete / permissions / upload). Like
    _broadcast_tools_update, each client gets a list filtered by their own
    scope/role, so we send individual responses rather than one payload.
    """
    if not manager:
        return
    try:
        from vaf.skills.templates import list_skills

        for ws in list(manager.active_connections):
            try:
                _scope = manager.get_connection_user(ws)
                _role  = manager.get_connection_user_role(ws)
                _is_admin = is_admin_identity(_role, _scope)
                _filter_scope = None if _is_admin else _scope
                # Admins manage all and also see invalid skills (so they can fix them).
                skills = list_skills(user_scope_id=_filter_scope, include_invalid=_is_admin)
                if _is_admin:
                    from vaf.core import skills_registry as _skr_b
                    for s in skills:
                        s["can_manage"] = True
                        s["source"] = _skr_b.get_skill_md_source(s["id"]) or ""
                else:
                    for s in skills:
                        s["can_manage"] = False
                await ws.send_json({"type": "skills_list", "skills": skills})
            except Exception:
                pass  # Ignore disconnected / errored sockets
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning(
            "_broadcast_skills_update failed: %s", exc
        )


def _scan_tool_modules() -> List[dict]:
    """
    Fallback tool list based on available Python modules.
    Tries to find Tool classes without full Agent initialization.
    """
    try:
        import pkgutil
        import importlib
        import inspect
        from vaf import BaseTool
        from vaf.core.tool_contract import tool_list_entry
        import vaf.tools
        
        tools = []
        package_path = os.path.dirname(vaf.tools.__file__)
        excluded_mods = {"__init__", "base"}
        
        for _, name, _ in pkgutil.iter_modules([package_path]):
            if name in excluded_mods or name.startswith("_"):
                continue
            try:
                module = importlib.import_module(f"vaf.tools.{name}")
                for _, obj in inspect.getmembers(module):
                    if inspect.isclass(obj) and issubclass(obj, BaseTool) and obj is not BaseTool:
                        tools.append(tool_list_entry(getattr(obj, "name", name), obj,
                                                     default_description="Python tool"))
            except Exception:
                # Fallback to module name if import fails
                tools.append({
                    "name": name,
                    "description": "Python tool module (load failed)",
                    # Modul liess sich nicht laden - es gibt keine Klasse,
                    # an der eine Kategorie haengen koennte.
                    "category": "general"
                })
        return sorted(tools, key=lambda t: t["name"])
    except Exception:
        return []

# The commands that change the installation's one list of trusted sources, which every
# account's trusted-only search reads: administrators only.
TRUSTED_SOURCE_WRITES = ("add_trusted_source", "create_trusted_category",
                         "delete_trusted_category", "remove_trusted_source")

# Names a country's registry uses as the second level (`co.uk`, `gob.mx`, `go.jp`): below them
# are other people's sites, as below a top-level domain.
_REGISTRY_LABELS = frozenset({"ac", "co", "com", "edu", "go", "gob", "gouv", "gov", "govt", "gv",
                              "ne", "net", "or", "org"})


def _trusted_source_domain(url: str) -> Optional[str]:
    """The domain a trusted source is stored under, or None when `url` names no web host.

    The domain is written into search queries as `site:<domain>`, so nothing but a host name
    may come out: no blank, quote, bracket or second operator. One leading `www.` is left out,
    unless only a top-level domain (`www.de` is a site, `de` is a country) or a country's
    registry (`www.gov.uk` is a site, `gov.uk` is every authority) would remain. A name with
    letters outside ASCII is stored as the `xn--` form the network uses, by the strict `idna`
    rules: a look-alike character is refused, not silently turned into another name. So is an
    address with a backslash, which a browser reads as `/` and this parser does not."""
    import unicodedata
    from urllib.parse import urlsplit

    import idna

    from vaf.core.ssh import _HOST_RE
    if "\\" in url:
        return None
    try:
        parts = urlsplit(url if "://" in url else "https://" + url)
        host = parts.hostname or ""
        parts.port                  # raises when there is one that is no port
        if len(host) > 253:
            return None
        if not parts.netloc.isascii():
            if unicodedata.normalize("NFKC", parts.netloc) != parts.netloc:
                return None
            if not host.isascii():
                host = idna.encode(host).decode("ascii")
    except ValueError:              # a broken address, and IDNAError
        return None
    bare = host.removeprefix("www.")
    first, dot, rest = bare.partition(".")
    if dot and not (len(rest) == 2 and rest.isalpha() and first in _REGISTRY_LABELS):
        host = bare
    return host if _HOST_RE.fullmatch(host) else None


# The four changes of the list. Each reads, changes and saves under the settings lock, so two
# administrators, or this process and another one, lose nothing of each other. The lock can
# take a moment: called on a thread.

def _add_trusted_source(category_id: str, name: str, url: str, domain: str) -> None:
    with Config._locked():
        cfg = Config.load()
        custom = cfg["trusted_sources_custom"] = dict(cfg.get("trusted_sources_custom") or {})
        custom[category_id] = [*custom.get(category_id, []), {
            "name": name, "url": url, "domains": [domain], "trust_score": 6}]
        Config.save(cfg)


def _create_trusted_category(name: str) -> bool:
    """False when a category, VAF's own ones included, has this name."""
    with Config._locked():
        if name in {(c.get("name") or c.get("id") or "").strip()
                    for c in _get_trusted_sources_for_ui().get("categories", [])}:
            return False
        cfg = Config.load()
        cfg["trusted_sources_custom"] = {**(cfg.get("trusted_sources_custom") or {}), name: []}
        Config.save(cfg)
    return True


def _delete_trusted_category(category_id: str) -> bool:
    """False when no administrator created this category."""
    with Config._locked():
        cfg = Config.load()
        custom = cfg["trusted_sources_custom"] = dict(cfg.get("trusted_sources_custom") or {})
        if category_id not in custom:
            return False
        del custom[category_id]
        Config.save(cfg)
    return True


def _remove_trusted_source(domain: str, is_custom: bool) -> None:
    """Take an own source out of its categories, or switch one of VAF's own off."""
    with Config._locked():
        cfg = Config.load()
        if is_custom:
            cfg["trusted_sources_custom"] = {
                category: [s for s in sources if domain not in (s.get("domains") or [])]
                for category, sources in (cfg.get("trusted_sources_custom") or {}).items()}
        else:
            disabled = list(cfg.get("trusted_sources_disabled") or [])
            cfg["trusted_sources_disabled"] = (
                disabled if domain in disabled else [*disabled, domain])
        Config.save(cfg)


def _get_trusted_sources_for_ui():
    """
    Build trusted sources list for Web UI from vaf/sources/*.json and config overrides.
    Order: custom categories first (right after creation box), then predefined from JSON.
    Returns: { "categories": [ { "id", "name", "description", "is_custom", "sources": [...] } ] }
    """
    import json as _json
    try:
        from vaf.core import sources as _sources_mod
        sources_dir = Path(_sources_mod.__file__).resolve().parent.parent / "sources"
    except Exception:
        sources_dir = Path(__file__).resolve().parents[1] / "sources"
    disabled = set(Config.get("trusted_sources_disabled") or [])
    custom = Config.get("trusted_sources_custom") or {}
    custom_only = []
    predefined = []
    seen_category_ids = set()
    # 1) Custom-only categories first (so they appear right after the creation box)
    for cid, cust_list in custom.items():
        custom_only.append({
            "id": cid,
            "name": cid if isinstance(cid, str) else cid.replace("_", " ").title(),
            "description": "Custom category",
            "is_custom": True,
            "sources": [
                {"name": c.get("name", ""), "url": c.get("url", ""), "domains": c.get("domains") or [], "trust_score": c.get("trust_score", 6), "is_custom": True}
                for c in (cust_list or [])
            ],
        })
        seen_category_ids.add(cid)
    # 2) Predefined categories from JSON
    if sources_dir.exists():
        for jpath in sources_dir.glob("*.json"):
            try:
                with open(jpath, "r", encoding="utf-8") as f:
                    data = _json.load(f)
                for cid, cdata in (data.get("categories") or {}).items():
                    if cid in seen_category_ids:
                        continue
                    seen_category_ids.add(cid)
                    sources_list = []
                    for s in (cdata.get("sources") or []):
                        doms = s.get("domains") or []
                        if any(d.lower() in disabled for d in doms):
                            continue
                        sources_list.append({
                            "name": s.get("name", ""),
                            "url": s.get("url", ""),
                            "domains": doms,
                            "trust_score": s.get("trust_score", 5),
                            "is_custom": False,
                        })
                    for cust in (custom.get(cid) or []):
                        doms = cust.get("domains") or []
                        sources_list.append({
                            "name": cust.get("name", ""),
                            "url": cust.get("url", ""),
                            "domains": doms,
                            "trust_score": cust.get("trust_score", 6),
                            "is_custom": True,
                        })
                    predefined.append({
                        "id": cid,
                        "name": cdata.get("name", cid),
                        "description": cdata.get("description", ""),
                        "is_custom": False,
                        "sources": sources_list,
                    })
            except Exception:
                continue
    categories_out = custom_only + predefined
    return {"categories": categories_out}


@dataclass(frozen=True)
class AppSettings:
    """What one listener's instance is for.

    `label` names the instance in the log lines. `starts_services` decides whether this
    instance's lifespan starts the process's background services (schedulers, sync
    supervisors, bridges, the Veyllo App link, the one-time repairs) and stops what has to
    stop at its end. One listener per process carries it: in TLS mode the tray's 8001 does,
    and the internal 8005 channel only prepares what it needs to serve. Two instances that
    both started them ran two cloud sync loops and two WhatsApp reconnectors, and ending the
    internal channel alone stopped the app link for the whole process.
    """

    label: str = "backend"
    starts_services: bool = True


_auth_db_init_task = None  # module-level ref so the background retry task is not garbage collected
_auth_db_init_gate = threading.Lock()  # a tray restart runs a new lifespan in the same process
_account_end_task = None  # held for the same reason (_resume_account_ends)
_legacy_claim_done = False  # the one-time repairs run once per process, not once per lifespan


async def _start_early_services() -> None:
    """The process services that start before the auth database is ready."""
    # The sandbox environments' reaper (expired temporary environments removed, idle
    # project ones stopped, crash leftovers cleared) and the revocation listener that
    # stops a revoked account's environments. The web server is the long-lived process
    # on the product path; start_reaper is idempotent, as a tray restart needs.
    try:
        from vaf import get_environment_manager
        get_environment_manager().start_reaper()
    except Exception as e:
        log("WebServer", f"Sandbox environment housekeeping not started: {e}")

    # The Veyllo App's link manager: its sweep (removed devices cut off, handshake and
    # transfer timeouts, the pairing confirmation's 120 s, idle devices expired) and, with
    # it imported, the revocation listener that removes a locked or deleted account's
    # devices. _stop_process_services stops both at this instance's end, and a tray
    # restart starts them again.
    try:
        from vaf.core.app_link import bridge as app_link_bridge
        from vaf.core.app_link import relay as app_link_relay
        app_link_bridge.start()
        # Idle (no connection at all) until a relay QR is claimed or a device uses the relay.
        app_link_relay.start()
    except Exception as e:
        log("WebServer", f"Veyllo App link manager not started: {e}")

    # Periodic skill re-scan (post-install tamper detection for the security
    # dashboard). start_periodic_rescan is idempotent, as a tray restart needs.
    try:
        from vaf.skills.rescan import start_periodic_rescan
        if start_periodic_rescan():
            log("WebServer", "Skills periodic re-scan armed")
    except Exception as e:
        log("WebServer", f"Skills re-scan not armed: {e}")


async def _stop_process_services() -> None:
    """What has to stop when the services instance ends."""
    # The relay connection closes with 1000 and every app session gets its bye, instead of
    # the process ending under them.
    try:
        from vaf.core.app_link import bridge as app_link_bridge
        from vaf.core.app_link import relay as app_link_relay
        app_link_relay.stop()
        app_link_bridge.stop()
        # Said out loud: when the listener fails to bind (port 8001 taken), uvicorn runs the
        # lifespan and then ends it, and in TLS mode the internal channel keeps serving the UI,
        # so this line is the only sign of why a paired device no longer connects.
        log("WebServer", "Veyllo App link stopped: the server that runs it has ended; "
                         "the next start of the server starts it again")
    except Exception as e:
        log("WebServer", f"Veyllo App link manager not stopped cleanly: {e}")


async def _init_auth_db(spawn_retry: bool) -> None:
    """Every listener tries the idempotent table setup before it serves; only the services
    instance (`spawn_retry`) starts the background retry lane when the first try fails."""
    # Initialize auth database tables (creates if not exist). The Docker stack starts in a
    # thread parallel to this server, so PostgreSQL may still be booting here - a failed
    # first attempt must self-heal in the background instead of leaving the auth tables
    # uncreated until the next restart (a fresh install then shows login instead of setup).
    try:
        from vaf.auth.database import init_auth_db
        await init_auth_db()
        log("WebServer", "Auth database tables initialized")
    except Exception as e:
        if not spawn_retry:
            log("WebServer", f"Auth database not ready yet ({e}); the main server retries in the "
                             "background")
            return
        log("WebServer", f"Auth database not ready yet ({e}); retrying in background")

        async def _bg_auth_init():
            from vaf.auth.database import init_auth_db_with_retry
            await init_auth_db_with_retry()
            log("WebServer", "Auth database tables initialized (background retry)")
            # The claims at the start asked for the accounts while the database was still booting
            # and left everything as it was. The bridges run by now, so the WhatsApp login moves
            # the way the browser set-up moves it.
            from vaf.api.auth_routes import _bring_whatsapp_along
            from vaf.auth.permissions import invalidate_permissions_cache
            invalidate_permissions_cache()
            await _claim_for_the_owner(move_login=False)
            await asyncio.to_thread(_bring_whatsapp_along)

        # ONE retry lane per process; a task stranded on a stopped loop (a tray restart)
        # counts as stale.
        global _auth_db_init_task
        with _auth_db_init_gate:
            t = _auth_db_init_task
            if t is None or t.done() or not t.get_loop().is_running():
                _auth_db_init_task = asyncio.create_task(_bg_auth_init())
            else:
                log("WebServer", "Auth DB background retry already running - not spawning a duplicate")


async def _resume_account_ends() -> bool:
    """Finish deletions of accounts that a crash cut short (vaf/core/account_end.py). Tried a
    few times: the account store can still be starting, and while it answers nothing nothing is
    decided. A try that raises (the lock is busy, the record is refused for a moment) is a try
    like one that found nothing. Whether nothing is left to finish."""
    import vaf.api.whatsapp_bridge  # noqa: F401  registers its step at the end of an account
    from vaf import resume_account_ends
    for wait in (0, 30, 120, 600):
        await asyncio.sleep(wait)
        try:
            if not await asyncio.to_thread(resume_account_ends):
                return True
        except Exception as e:
            log("WebServer", f"Unfinished account deletions not resumed yet: {e}")
    log("WebServer", "An account deletion is still not finished; the next start tries again")
    return False


def _spawn_account_ends() -> None:
    """One recovery per process, but a living one: a task that a stopped loop (a tray restart)
    left behind, that was cancelled or that gave up is replaced, like the auth database's retry."""
    global _account_end_task
    with _auth_db_init_gate:
        t = _account_end_task
        if t is None or t.cancelled() or (
                t.exception() is not None or not t.result() if t.done()
                else not t.get_loop().is_running()):
            _account_end_task = asyncio.create_task(_resume_account_ends())


async def _claim_for_the_owner(move_login: bool) -> None:
    """The machine owner's chats and what is kept under the owner's former name. A repeat finds
    nothing to do."""
    # A data repair for chats without an owner (from before scope stamping, or
    # saved by a lane that records none; see SessionManager.claim_unscoped):
    # the owner rule already makes them the machine owner's, the claim writes
    # that owner into the files.
    try:
        from vaf.core.config import get_local_admin_scope_id
        claimed = await asyncio.to_thread(
            session_mgr.claim_unscoped, str(get_local_admin_scope_id()))
        if claimed:
            log("WebServer", f"Claimed {claimed} legacy session(s) for the machine owner")
    except Exception as e:
        log("WebServer", f"Legacy session claim skipped: {e}")
    # What the owner had under the name from before the first account, when the set-up could not
    # finish it.
    try:
        from vaf.auth.owner_claim import claim_names
        await asyncio.to_thread(claim_names, move_login=move_login)
    except Exception as e:
        log("WebServer", f"Claim of the owner's former name skipped: {e}")


async def _run_one_time_repairs() -> None:
    """The repairs that run once per process: a tray restart runs a new lifespan in the same
    process, and `start_maintenance_broadcast` starts a new thread on every call."""
    global _legacy_claim_done
    with _auth_db_init_gate:
        run_claim = not _legacy_claim_done
        _legacy_claim_done = True
    if not run_claim:
        _spawn_account_ends()
        return
    # The bridges start later, so nothing writes into the WhatsApp login yet.
    await _claim_for_the_owner(move_login=True)

    # At-rest migration + retention, under the SAME once-per-process gate. The CLI
    # start path calls this too: a repair wired into one lane only is how a
    # cleanup once ran for the terminal and never for the web app.
    try:
        from vaf.core.at_rest_migration import run_once
        report = await asyncio.to_thread(run_once)
        if report and not report.get("skipped"):
            log("WebServer", f"At-rest migration: {report}")
    except Exception as e:
        log("WebServer", f"At-rest migration skipped: {e}")
    # Embedding-model reconcile (returns immediately; worker + waiting run
    # on its own thread). Wired into every start lane like run_once above.
    try:
        from vaf.memory.reembed import ensure_embedding_model_current
        ensure_embedding_model_current()
    except Exception as e:
        log("WebServer", f"Embedding-model reconcile skipped: {e}")
    _spawn_account_ends()
    # Progress lane for machine-level maintenance jobs (re-embed today):
    # polls the shared state, frames go out only while a job is active.
    try:
        from vaf.harness.web_interface import start_maintenance_broadcast
        start_maintenance_broadcast()
    except Exception as e:
        log("WebServer", f"Maintenance broadcast not started: {e}")


async def _wait_for_chat_repair() -> None:
    """Every listener waits for the one-time repair of the chats before it serves anything,
    and the services instance before it starts a scheduler. In TLS mode the internal channel
    does not run `run_once`; it would otherwise answer the web UI while that pass rewrites
    the chats (vaf/core/at_rest_migration.py, repair_context_copies_once).

    NAMED BOUNDARY: the internal channel does not wait for `_run_one_time_repairs`, the
    claim of chats without an owner scope among them, and exposes nothing meanwhile. Every
    chat list a user sees (SessionManager.list_ui, list_conversations) applies
    `is_session_owner`, which gives a chat without an owner to the machine owner alone,
    before the claim as after it, and the open gate (`session_access_allowed`) admits no
    other account to it either. The claim only writes that owner into the files
    (SessionManager.claim_unscoped): a data repair, not an isolation fix. Only the raw
    `SessionManager.list(user_scope_id=...)` still shows a scopeless chat to every account,
    and its one route caller, /api/workspaces, titles only the caller's own project
    directories. A list surface built on that raw rule would need this step to wait for the
    claim, through a process-wide event the claim sets."""
    try:
        from vaf.core.at_rest_migration import repair_context_copies_once
        await asyncio.to_thread(repair_context_copies_once)
    except Exception as e:
        log("WebServer", f"Context state repair skipped: {e}")


async def _start_process_services() -> None:
    """The process's background services, started by the services instance only."""
    from vaf.core.platform import Platform, ignored_env_folders
    for name in ignored_env_folders():
        log("WebServer", f"{name} holds no full path and is ignored; VAF's data folder is "
                         f"{Platform.data_dir()}, its settings folder {Platform.config_dir()}")
    # VAF's own web interface, built once when its folder is missing (a fresh checkout, right
    # after `vaf update`); pages show the startup splash until it is there.
    try:
        from vaf.harness import ui_bundle
        if ui_bundle.start_build_if_missing():
            log("WebServer", "Building the web interface (web/out is missing)")
    except Exception as e:
        log("WebServer", f"Web interface build not started: {e}")
    # Whare Wananga EAGER: opt-in background scanner that proactively trains safe, configured,
    # not-yet-learned tools (off by default; tolerates a not-yet-built agent). Guarded.
    try:
        from vaf.whare_wananga import eager
        eager.start(lambda: getattr(manager, "agent_instance", None))
        log("WebServer", "Whare Wananga eager scanner started (opt-in)")
    except Exception as e:
        log("WebServer", f"Whare Wananga eager scanner not started: {e}")
    
    # Register TTS Callbacks for UI sync
    from vaf.core.speech import SpeechManager
    sm = SpeechManager.get_instance()
    
    def on_tts_loading():
        if manager._server_loop:
            asyncio.run_coroutine_threadsafe(
                manager.broadcast({"type": "tts_state", "status": "loading"}),
                manager._server_loop
            )

    def on_tts_start(_text):
        # What is spoken belongs to one person, and this frame goes to everybody.
        if manager._server_loop:
            asyncio.run_coroutine_threadsafe(
                manager.broadcast({"type": "tts_state", "status": "playing"}),
                manager._server_loop
            )
            
    def on_tts_end():
        if manager._server_loop:
            asyncio.run_coroutine_threadsafe(
                manager.broadcast({"type": "tts_state", "status": "stopped"}),
                manager._server_loop
            )
            
    sm.on_speech_loading = on_tts_loading
    sm.on_speech_start = on_tts_start
    sm.on_speech_end = on_tts_end
    
    # Setup firewall rules if local network and firewall are enabled.
    # IMPORTANT: run OFF the startup critical path in a daemon thread. Firewall setup shells out to sudo;
    # a blocking sudo password prompt on the controlling TTY would otherwise stall this startup handler
    # and delay port 8001 readiness (the "Backend not ready after 30s" symptom). firewall.py now passes
    # 'sudo -n' so it fails fast instead of prompting, and this thread guarantees startup is never
    # blocked regardless. (Correct LAN port + firewalld/pkexec elevation are handled separately.)
    if Config.get("local_network_enabled", False) and Config.get("local_network_firewall_enabled", True):
        def _setup_firewall_bg():
            try:
                from vaf.network.firewall import apply_lan_firewall
                apply_lan_firewall(log=lambda msg: log("WebServer", msg))
            except Exception as e:
                log("WebServer", f"Firewall setup error: {e}")
        import threading as _threading
        _threading.Thread(target=_setup_firewall_bg, daemon=True, name="vaf-firewall-setup").start()

    # Start garbage collector (logs, temp, cache, old thinking sessions) when running without tray
    try:
        from vaf.core.garbage_collector import GarbageCollector
        GarbageCollector.get_instance().start()
        log("WebServer", "Garbage collector started")
    except Exception as e:
        log("WebServer", f"Garbage collector start warning: {e}")
    
    # Mail sync (EMAIL_CLIENT.md): the engine supervisor is the ONLY mail sync
    # lane. The 30-minute legacy auto-sync loop that used to run beside it was
    # removed with the legacy stack. Calendar sync (CALENDAR_INTEGRATION.md) is
    # the second supervisor on the same base. Both start once per process:
    # start_supervisor() finds a live task when a tray restart runs this again.
    try:
        from vaf.core.sync_supervisor import start_supervisor
        from vaf import announce_change
        from vaf.mail.supervisor import MailSyncSupervisor
        _mail_sup = MailSyncSupervisor()
        # A sync that changed a conversation list (new mail, flags, vanished rows) tells
        # the person's browsers, so the inbox and the mail window refetch instead of polling.
        _mail_sup.on_change(
            lambda scope, _account_id, _stats: announce_change(scope, "inbox_changed"))
        # The mail answering lane (FRONT_OFFICE.md, "Mail"): after a sync that ingested mail,
        # judge the new inbox rows and queue a Front Office turn for the ones to answer.
        from vaf.mail import inbound as _mail_inbound
        from vaf.mail.supervisor import on_new_mail as _on_new_mail
        _on_new_mail(_mail_inbound.handle_new_mail)
        if start_supervisor(_mail_sup):
            log("WebServer", "Mail v2 sync supervisor task started")
        else:
            log("WebServer", "Mail v2 sync supervisor already running")
    except Exception as e:
        log("WebServer", f"Mail v2 supervisor start warning: {e}")
    try:
        from vaf.core.calendar_sync import CalendarSyncSupervisor
        from vaf.core.sync_supervisor import start_supervisor
        from vaf import announce_change
        _cal_sup = CalendarSyncSupervisor()
        _cal_sup.on_change(
            lambda scope, _account_id, _stats: announce_change(scope, "calendar_changed"))
        if start_supervisor(_cal_sup):
            log("WebServer", "Calendar sync supervisor task started")
        else:
            log("WebServer", "Calendar sync supervisor already running")
    except Exception as e:
        log("WebServer", f"Calendar sync supervisor start warning: {e}")

    # Cloud storage background sync
    if Config.get("cloud_sync_enabled", False):
        try:
            from vaf.cloud.sync_worker import cloud_sync_loop
            asyncio.create_task(cloud_sync_loop())
            log("WebServer", "Cloud storage background sync started")
        except Exception as e:
            log("WebServer", f"Cloud sync loop start error: {e}")

    # Thinking mode: background reflection when user idle
    if Config.get("thinking_enabled", True):
        try:
            from vaf.core.thinking_mode import start_thinking_mode_background
            start_thinking_mode_background()
            log("WebServer", "Thinking mode background loop started")
        except Exception as e:
            log("WebServer", f"Thinking mode start error: {e}")

    # Start the process-wide automation scheduler for existing timed automations.
    try:
        from vaf.core.automation import ensure_scheduler_started

        _scheduler_mgr, started_now = ensure_scheduler_started(origin="web_server_startup")
        if started_now:
            log("WebServer", "Automation scheduler started")
        else:
            log("WebServer", "Automation scheduler already running")
    except Exception as e:
        log("WebServer", f"Automation scheduler start error: {e}")

    # The scheduled backups (vaf/core/backup_schedule.py): one thread per process, idle while
    # backup_schedule is off.
    try:
        from vaf.core import backup_schedule
        if backup_schedule.ensure_started(origin="web_server_startup"):
            log("WebServer", "Backup schedule started")
    except Exception as e:
        log("WebServer", f"Backup schedule start error: {e}")

    # In Docker mode, the tray app doesn't run, so we must start the headless runner here.
    if Config.is_docker_mode():
        log("WebServer", "Docker mode detected - starting headless agent runner...")
        try:
            _ensure_headless_agent_runner(origin="docker_startup")
        except Exception as e:
            log("WebServer", f"Failed to start headless agent: {e}")
            import traceback
            log("WebServer", traceback.format_exc())

    # Start Auto-Capture Queue Worker - DISABLED: causes 13GB+ memory spikes
    # The memory leak occurs during pipeline.ingest() ~13 seconds after embedding
    # TODO: Investigate asyncpg/SQLAlchemy memory leak in auto_capture_memory()
    # if Config.get("memory_enabled", True) and Config.get("memory_auto_capture", True):
    #     asyncio.create_task(_auto_capture_worker())
    #     log("WebServer", "Auto-capture queue worker started")
    log("WebServer", "Auto-capture worker DISABLED (memory leak investigation)")

    # Auto-start Telegram bridge when configured and enabled (so Web UI shows "Connected" after restart)
    try:
        telegram_config = Config.get("telegram_config") or {}
        if isinstance(telegram_config, dict) and telegram_config.get("verified") and telegram_config.get("enabled") and has_channel_secret("telegram"):
            from vaf.api.telegram_bridge import start_bridge, is_bridge_running
            if not is_bridge_running() and start_bridge():
                log("WebServer", "Telegram bridge auto-started (configured and enabled)")
            elif is_bridge_running():
                log("WebServer", "Telegram bridge already running")
    except Exception as e:
        log("WebServer", f"Telegram bridge auto-start skipped or failed: {e}")

    # Auto-start Discord bridge when configured and enabled
    try:
        discord_config = Config.get("discord_config") or {}
        if isinstance(discord_config, dict) and discord_config.get("verified") and discord_config.get("admin_user_id") and discord_config.get("enabled") and has_channel_secret("discord"):
            from vaf.api.discord_bridge import start_bridge, is_bridge_running
            if not is_bridge_running() and start_bridge():
                log("WebServer", "Discord bridge auto-started (configured and enabled)")
            elif is_bridge_running():
                log("WebServer", "Discord bridge already running")
    except Exception as e:
        log("WebServer", f"Discord bridge auto-start skipped or failed: {e}")

    # A linked WhatsApp account's session directory is owner-only whether or not the bridge
    # is switched on: the bridge corrects it when it starts Node, and a switched-off account
    # still holds a working login (vaf/core/whatsapp_auth.py, harden_linked_auth_dirs).
    try:
        from vaf.core.whatsapp_auth import harden_linked_auth_dirs
        harden_linked_auth_dirs()
    except Exception as e:
        log("WebServer", f"WhatsApp session directory hardening skipped: {e}")

    # Auto-start the WhatsApp bridge for every account that is linked and has its own switch
    # on; `start_bridge` answers False without starting anything when there is nobody. No
    # global switch decides it: the local admin's switch is that account's own. The linked
    # account is the agent's own number; a registered main-user number is not required to
    # run it (an outbound-only agent is a complete configuration).
    try:
        from vaf.api.whatsapp_bridge import start_bridge, is_bridge_running
        if is_bridge_running():
            log("WebServer", "WhatsApp bridge already running")
        elif start_bridge():
            log("WebServer", "WhatsApp bridge auto-started (accounts linked and switched on)")
    except Exception as e:
        log("WebServer", f"WhatsApp bridge auto-start skipped or failed: {e}")
    # Always, also with nobody linked yet: an account switched on later is reconnected too,
    # and the worker does nothing while no bridge runs that crashed.
    try:
        asyncio.create_task(_whatsapp_reconnect_worker())
        log("WebServer", "WhatsApp auto-reconnect worker started")
    except Exception as e:
        log("WebServer", f"WhatsApp auto-reconnect worker not started: {e}")


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """One lifespan per instance, in place of the startup and shutdown hooks. Each step keeps
    the error handling it had as a hook; the steps are module functions, so a test can replace
    them."""
    settings = getattr(app.state, "settings", None) or AppSettings()
    services = settings.starts_services
    log("WebServer", f"{settings.label}: lifespan start"
                     + (" (starts the process services)" if services else ""))
    if services:
        await _start_early_services()
    await _init_auth_db(spawn_retry=services)
    # The loop the web interface dispatches thread-safe broadcasts on: one per process, the
    # last listener to start wins, and connect() rebinds it to the connecting socket's loop.
    manager.set_server_loop(asyncio.get_running_loop())
    log("WebServer", "VAF Web Interface: Event loop registered")
    if services:
        await _run_one_time_repairs()
    await _wait_for_chat_repair()
    if services:
        await _start_process_services()
    yield
    if services:
        await _stop_process_services()


def create_app(settings: Optional[AppSettings] = None) -> FastAPI:
    """Build one server instance: the router table, this module's own routes, the web
    interface, the error handler, the middleware stack and the lifespan. Every call returns a
    NEW instance.

    Each listener serves its own: the tray's 8001 and, in TLS mode, its internal 8005
    channel. The routes are instance-agnostic,
    their state is process-wide (`manager`, `session_mgr`), so two instances serve the same
    data; what differs is the lifespan's role (AppSettings.starts_services).

    NAMED BOUNDARY: not on the public facade. Measured: one product caller outside this
    module (vaf/tray.py) and no embedder or example caller; the facade must not import
    fastapi (tests/contract/test_contract_events.py); docs/EMBEDDING.md classes this server
    and its routes as VAF's own product; and this module is due to move out of vaf/core.
    Reopen the question when it moves into a harness package, or when a stranger's own
    server is measured against it.
    """
    settings = settings or AppSettings()
    app = FastAPI(title="VAF Local Server", version=__version__, lifespan=_lifespan)
    app.state.settings = settings
    app.add_exception_handler(Exception, json_exception_handler)
    app.state.mounted_rows = _mount_routers(app, settings.label)
    app.include_router(router)
    # The web interface on every path no route answers and the backend does not reserve
    # (vaf/harness/ui_bundle.py): the router's default, so it never shadows a route.
    from vaf.harness import ui_bundle
    ui_bundle.install(app)
    install_middleware(app)
    return app


async def _whatsapp_reconnect_worker():
    """Every two minutes, one pass of `whatsapp_bridge.Reconnector` off the event loop: it
    restarts each registered, switched-on account whose connection stays down (never one its
    owner stopped or whose session expired), and brings a crashed bridge back a bounded number
    of times. Each action is logged with its result."""
    from vaf.api.whatsapp_bridge import Reconnector
    loop = asyncio.get_running_loop()
    reconnector = Reconnector()
    check_interval = 120.0

    while True:
        await asyncio.sleep(check_interval)
        try:
            actions = await loop.run_in_executor(None, reconnector.step, loop.time())
            for who, ok, message in actions:
                if who == "*":
                    log("WebServer", f"WhatsApp: starting the bridge again after a failed run: "
                                     f"{'started' if ok else message}")
                else:
                    log("WebServer", f"WhatsApp: reconnecting {who}" + ("" if ok else f" failed: {message}"))
        except Exception as e:
            log("WebServer", f"WhatsApp reconnect worker error: {e}")


async def _auto_capture_worker():
    """
    Background worker that processes auto-capture queue in the main event loop.

    This is MEMORY-LEAK SAFE because:
    - Runs in main event loop (no daemon threads with asyncio.run())
    - ONNX model and DB connections are reused from main thread
    - Processes max 2 tasks per cycle to avoid blocking
    """
    from vaf.memory.rag import process_auto_capture_queue, get_auto_capture_queue_size

    while True:
        try:
            # Process pending captures (max 2 per cycle)
            processed = await process_auto_capture_queue(max_tasks=2)
            if processed > 0:
                log("WebServer", f"Auto-capture: processed {processed} tasks")
        except Exception as e:
            log("WebServer", f"Auto-capture worker error: {e}")

        # Check queue every 5 seconds (balance between responsiveness and CPU)
        await asyncio.sleep(5)

def _detect_language_simple(text: str) -> str:
    """Detect language for TTS: use langid when available, else simple heuristic (de/en)."""
    if not (text and text.strip()):
        return "en"
    # Prefer langid for reliable detection (e.g. German text -> de)
    try:
        from vaf.vendor import langid
        from vaf import strip_think_blocks
        # Strip the marked reasoning so we classify on actual spoken content
        clean = strip_think_blocks(text) or ""
        if not clean:
            clean = text.strip()
        # Use first ~2k chars to avoid slow classify on huge text
        sample = clean[:2000] if len(clean) > 2000 else clean
        if sample:
            code, _ = langid.classify(sample)
            if code and len(code) >= 2:
                return code[:2].lower()
    except ImportError:
        pass
    except Exception:
        pass
    # Fallback: simple heuristic (de/en)
    t = text.lower()
    de_words = [" das ", " und ", " der ", " die ", " ist ", " nicht ", " ich ", " sie ", " es ", " wie ", " was ", " eine ", " ein ", " mit ", " von ", " für ", " auf ", " sind ", " kann ", " auch ", " dann ", " haben ", " wird "]
    if any(w in t for w in de_words):
        return "de"
    if any(ch in t for ch in ["ä", "ö", "ü", "ß"]):
        return "de"
    # "das " / "der " / "die " at start
    if t.startswith(("das ", "der ", "die ", "den ", "dem ", "ein ", "eine ", "und ", "ist ")):
        return "de"
    return "en"


def _tts_lang_for(text: str, base_lang: str, sm) -> str:
    """Pick the TTS language for an LLM-GENERATED spoken reply. If the reply text's
    detected language differs from the call/base language AND the speech lane can
    actually speak it (`SpeechManager.call_lane_speaks`: a Docker voice is installed,
    or a cloud TTS provider is multilingual), follow the reply's language - so a
    Turkish answer is spoken by a Turkish voice, not the German one; the Docker lane
    switches voice by the `language` it is sent, the API lane gets the language. Falls
    back to base_lang on an unclear detection or an unavailable voice (never a mid-call
    download). For model-written text only; vocab lines are already in base_lang."""
    try:
        if not (text or "").strip():
            return base_lang  # nothing to speak -> never switch away from the call language
        rl = _detect_language_simple(text)
        base = (base_lang or "")[:2].lower()
        if rl and rl != base and sm.call_lane_speaks(rl):
            return rl
    except Exception:
        pass
    return base_lang


def _build_artifact_payload(session, session_id: str = None):
    if not session:
        return None
    try:
        state = session.get_provider_state("artifact")
    except Exception:
        state = None
    if not state:
        return None
    payload = {
        "type": "artifact_update",
        "file": state.get("file", ""),
        "code": state.get("code", ""),
        "updatedAt": state.get("updatedAt"),
        "source": state.get("source", "backend")
    }
    if session_id:
        payload["sessionId"] = session_id
    return payload

from pydantic import BaseModel, ConfigDict

class WorkflowUpdate(BaseModel):
    """Everything a SUBPROCESS sends to /api/workflow/update, on its way to the browser.

    Its callers are the web listener of a process without the server loop, for the files and
    documents a tool announces and a created file's record. The workflow fields stay accepted;
    no VAF producer posts them here any more (the Workflow Runtime panel's frames of
    `vaf workflow` reach the browser through /api/subagent/stream, as events of the port).

    This model is a bottleneck the whole subprocess lane passes through, and an undeclared
    field is dropped here without a trace. That is the CLAUDE.md Rule-2 field-forwarding trap
    (it has already cost `diffs` and `activity` in page.tsx), and it bit again on 2026-07-20:
    `success` was never declared, so every `workflow_done` from the separate workflow runner
    arrived at the browser without it. The panel reads `data.success ? 'completed' : 'failed'`,
    so a run whose steps were all green and whose document was written showed FAILED.

    Two defences, deliberately both:
      - every field a producer sends is DECLARED below, so the payload is documented and typed;
      - extra="allow" keeps an undeclared field from ever being silently dropped again.
    tests/test_workflow_update_payload.py cross-checks the producers: the file record against
    this model, the frames of `vaf workflow` against `SubAgentStreamUpdate`.
    """
    model_config = ConfigDict(extra="allow")

    type: str
    sessionId: Optional[str] = None
    workflowId: Optional[str] = None
    name: Optional[str] = None
    steps: Optional[List] = None
    stepId: Optional[str] = None
    status: Optional[str] = None
    progress: Optional[int] = None
    result: Optional[str] = None
    # workflow_done
    success: Optional[bool] = None
    error: Optional[str] = None
    # workflow_output_stream
    line: Optional[str] = None
    # document_ready payload (vaf.announce_document, posted by the web listener of a subprocess)
    filePath: Optional[str] = None
    title: Optional[str] = None
    openMode: Optional[str] = None  # "viewer" routes research reports to the Document Viewer; else editor

class Heartbeat(BaseModel):
    client_id: str
    timestamp: float = 0.0

@router.post("/api/heartbeat")
async def receive_heartbeat(hb: Heartbeat):
    """Receive heartbeat from CLI clients to keep server active."""
    tray_context.register_activity()
    return {"status": "ok", "active": True}

@router.get("/api/heartbeat")
async def healthcheck():
    """Liveness only: the process answers. Whether the installation works is /api/health."""
    return {"status": "ok", "healthy": True}


@router.get("/api/health")
async def installation_health():
    """The installation's health for a monitor (vaf/core/health.py): the status word only,
    without sign-in (auth middleware exemption), HTTP 503 when down. Served from a snapshot at
    most health.SNAPSHOT_SECONDS old, so a poller cannot make every request run Docker. The
    checks behind the word are at /api/system/health, for an admin."""
    from fastapi.responses import JSONResponse
    from vaf.core import health
    result = await health.snapshot()
    return JSONResponse({"status": result["status"]}, status_code=health.http_status(result))

async def _open_report_in_viewer(session_id: str, file_path: str, title: Optional[str]) -> None:
    """Open a freshly-created report (e.g. from research_agent) in the Document Viewer (sidebar) rather
    than the editor: render + RAG-index it like an attachment and broadcast sidebar_documents_set so the
    read-only viewer shows it. Mirrors the set_sidebar_documents WS handler. Existing sidebar attachments
    are preserved, one of the same name too; the same report opened again takes the place it had. Falls
    back silently if anything fails.

    It never creates the chat. The request names no account (the poster is a loopback
    sub-agent, see `receive_workflow_update`), so an owner written here would be a guess, and
    the chat it names is the spawning turn's, which exists unless it was deleted meanwhile; a
    chat built here would bring a deleted one back as the machine owner's. The chat is also what
    says whose report this is: without one that loads, before the report is read and again after
    the preview, then with the same owner, nothing is read, shown or stored, and the outer
    handler logs why. A chat that loads and records no owner is the local admin's."""
    try:
        from pathlib import Path as _Path
        import base64 as _b64, mimetypes as _mt
        p = _Path(file_path)
        if not p.exists():
            return
        name = title or p.name
        mime = _mt.guess_type(p.name)[0] or "application/octet-stream"
        # The session's recorded owner, read BEFORE the conversion: the preview waits in
        # the queue under that person's scope, not in the local admin's bucket. The
        # session is loaded again after the conversion for the merge, so a change made
        # while the preview waited is not overwritten.
        def _owner(chat):
            return (getattr(chat, "metadata", None) or {}).get("user_scope_id") or None
        user_scope_id = _owner(session_mgr.load(session_id))

        def _report() -> str:
            # Judged for that person and read as the file that was judged. A chat records no
            # role, so a second administrator is held to their own project tree here, where a
            # chat's report is saved.
            from vaf import user_jail
            from vaf.tools.filesystem import open_stored
            with user_jail(user_scope_id, None, mode="read"), open_stored(p) as fh:
                return _b64.b64encode(fh.read()).decode("ascii")

        data_b64 = await asyncio.to_thread(_report)
        # The preview's place goes to this session's viewers only (broadcast_to_session
        # stamps the sessionId), never through the room reroute of _push_session_update.
        # Without a session id broadcast_to_session would widen to every connection, so
        # no event goes out then (the route always passes one).
        contents = await process_files_to_sidebar_list(
            [{"id": document_id(os.path.realpath(p)), "name": name, "data": data_b64,
              "mimeType": mime}], user_scope_id=user_scope_id,
            notify=(functools.partial(manager.broadcast_to_session, session_id)
                    if session_id else None))
        if not contents:
            return
        loaded = session_mgr.load(session_id)
        if _owner(loaded) != user_scope_id:
            raise PermissionError("the chat belongs to another account now")
        if not getattr(loaded, "runtime_state", None):
            loaded.runtime_state = {}
        existing = _stored_sidebar_documents(loaded)
        new = contents[0]
        at = next((i for i, d in enumerate(existing) if d["id"] == new["id"]), len(existing))
        # Persist a SLIM copy (drop the big base64 'data') to keep the session JSON small, but BROADCAST the
        # full contents WITH 'data' (the Gotenberg-rendered PDF). Without 'data' the viewer falls back to the
        # raw extracted text; with it, the docx renders natively as A4 pages -- exactly like a manual attach.
        # The chat keeps the report's own path, from which the page is loaded when the chat is
        # opened again; the upload lane saved no copy, so it knows none. A blocked file stays
        # without one.
        if new.get("path") == _NO_LOCAL_PATH:
            new["path"] = os.path.realpath(p)
        existing[at:at + 1] = [as_stored(new)]
        loaded.runtime_state["sidebar_documents"] = existing
        session_mgr.save(loaded, sync_state=False)
        if bool(Config.get("attachment_rag_enabled", False)):
            try:
                await _notify_attachment_index(manager, session_id, "attachment_indexing", count=len(contents))
                _spawn_attachment_index(manager, session_id, user_scope_id, contents)
            except Exception as e:
                log("WebServer", f"report viewer RAG index failed: {e}")
        await manager.broadcast_to_session(session_id, {
            "type": "sidebar_documents_set",
            "contents": existing[:at] + [new] + existing[at + 1:],
            "sessionId": session_id,
        })
    except Exception as e:
        append_domain_log("webui", f"[ERROR] open report in viewer failed: {e}")


def _require_admin_caller(request: Request) -> dict:
    """Depends() for the internal event routes below: the caller must have admin rights, the
    one answer `require_admin` gives every route. Imported on use, like every other identity
    lookup in this module: the user routes need the database layer."""
    from vaf.api.user_routes import require_admin
    return require_admin(request)


@router.post("/api/workflow/update")
async def receive_workflow_update(update: WorkflowUpdate, _caller: dict = Depends(_require_admin_caller)):
    """Receive the files and documents a process without the server loop announces (its web
    listener posts them), and a created file's record. The workflow frames this endpoint was
    named for come through /api/subagent/stream now; a post of one is still delivered.

    Admin only, which is what its callers are: sub-agent processes and `vaf workflow` post over
    loopback without a token, and the tokenless local caller is the local admin. An account's
    token reached it too, and it trusts what it is sent - the viewer branch reads the named file
    into the named session, and a `file_record` repoints a session's project folder. An event
    without a session goes to every connection when it is about the machine
    (`_EVERY_CONNECTION` in web_interface.py), else to nobody.

    NAMED BOUNDARY: the session it records into is not checked against an account, because the
    request carries none (the poster is a sub-agent child, the local admin by its loopback).
    The child names only the chat its own tool funnel assigned (`session_id`, the caller's
    chat that spawned it); a chat the model writes into a tool call is removed from the call
    (`LANE_KEYS` and the identity keys in vaf/core/tool_dispatch.py), so no model value reaches
    it through a tool argument. A host command that reaches loopback itself is the named
    boundary "What an unattended host command reaches" in docs/security/SANDBOXING.md."""
    data = update.dict(exclude_none=True)
    if update.type == FILE_RECORD:
        # A created file a sub-agent child announced (`vaf.announce_file`), relayed here to be
        # recorded on its chat (`record_created_file`: the chip in the transcript, the
        # workspace anchor): this process owns the session file, so the child never writes
        # it. Bookkeeping only; the browsers get the `file_created` frame the child's web
        # listener posts beside it, and a displayed frame is not recorded a second time.
        if data.get("sessionId") and data.get("filePath"):
            try:
                from vaf.core.session import record_created_file
                record_created_file(data["sessionId"], data["filePath"], entry=data)
            except Exception:
                pass
        return {"status": "ok"}
    try:
        if update.type == "document_ready" and update.openMode == "viewer" and update.sessionId and update.filePath:
            # research_agent reports open read-only in the Document Viewer (sidebar + RAG), not the editor.
            await _open_report_in_viewer(update.sessionId, update.filePath, update.title)
        elif update.sessionId:
            await manager.broadcast_to_session(update.sessionId, data)
        else:
            await manager.broadcast(data)
    except Exception as e:
        append_domain_log("webui", f"[ERROR] broadcast failed in /api/workflow/update: {e}")
    return {"status": "ok"}


class SubAgentStreamUpdate(BaseModel):
    """Model for subagent output stream updates from separate processes."""
    type: str
    sessionId: Optional[str] = None
    taskId: Optional[str] = None
    agentType: Optional[str] = None
    agentName: Optional[str] = None
    line: Optional[str] = None
    status: Optional[str] = None
    presence: Optional[str] = None
    provider: Optional[str] = None
    model: Optional[str] = None
    file: Optional[str] = None
    code: Optional[str] = None
    steps: Optional[List] = None
    # Workflow-specific fields
    workflowId: Optional[str] = None
    stepId: Optional[str] = None
    progress: Optional[int] = None
    name: Optional[str] = None

    model_config = {"extra": "allow"}


@router.get("/api/whare_wananga/tool_knowledge/{name}")
async def whare_wananga_tool_knowledge(name: str):
    """Return the stored tool_knowledge record + learned state for a tool (or null)."""
    try:
        from vaf.whare_wananga import load as _ww_load, learned_state as _ww_state
        return {"ok": True, "tool": name, "state": _ww_state(name), "record": _ww_load(name)}
    except Exception as e:
        return {"ok": False, "tool": name, "state": "unlearned", "record": None, "error": describe_error(e)}


@router.post("/api/whare_wananga/train/{name}")
async def whare_wananga_train(name: str, _caller: dict = Depends(_require_admin_caller)):
    """Start a Whare Wananga predict-then-verify training pass for a tool (background job).
    Admin only: a pass rewrites the tool's record, one for every account, on the installation's
    model."""
    try:
        from vaf.core.log_helper import append_domain_log
        append_domain_log("backend", f"[WHARE-WANANGA] train requested: {name}")
    except Exception:
        pass
    agent = manager.agent_instance if manager else None
    if agent is None or not hasattr(agent, "tools"):
        return {"ok": False, "tool": name, "state": "error", "message": "Agent not available"}
    if name not in getattr(agent, "tools", {}):
        return {"ok": False, "tool": name, "state": "error", "message": "Unknown tool"}
    # Precondition: never train a tool whose connection is not configured.
    try:
        from vaf.whare_wananga.preconditions import tool_precondition
        pc = tool_precondition(name)
        if pc.get("requires_config") and not pc.get("configured"):
            return {"ok": False, "tool": name, "state": "skipped", "message": "Connection not configured"}
    except Exception:
        pass
    try:
        from vaf.whare_wananga import jobs
        st = jobs.start_training(agent, name)
        print(f"[WHARE-WANANGA] training started: {name} (validate/refine loop)")
        return {"ok": True, "tool": name, **st}
    except Exception as e:
        return {"ok": False, "tool": name, "state": "error", "message": describe_error(e)}


@router.get("/api/whare_wananga/training_status/{name}")
async def whare_wananga_training_status(name: str):
    """Live status of a Whare Wananga training job (polled by the dashboard)."""
    try:
        from vaf.whare_wananga import jobs
        return {"ok": True, "tool": name, "status": jobs.get_status(name)}
    except Exception as e:
        return {"ok": False, "tool": name, "status": None, "error": describe_error(e)}


@router.get("/api/whare_wananga/active_runs")
async def whare_wananga_active_runs():
    """Every Whare Wananga training run in flight, for the tools modal header.

    The sibling route above answers for ONE named tool, which is the wrong shape
    for a header that does not know the name: it would have to poll once per
    installed tool. This one consumes the framework reader instead of filtering
    the job table here, so the two can never disagree.

    Process-local, like the job table it reads: a `vaf ww train` run started in a
    separate shell is invisible to this route by construction.
    """
    try:
        from vaf.whare_wananga import active_runs
        return {"ok": True, "runs": active_runs()}
    except Exception as e:
        return {"ok": False, "runs": [], "error": describe_error(e)}


@router.post("/api/subagent/stream")
async def receive_subagent_stream(update: SubAgentStreamUpdate, _caller: dict = Depends(_require_admin_caller)):
    """
    Receive subagent output stream updates from external processes.
    This endpoint bridges subprocess output to WebSocket clients.

    Admin only, for the reason /api/workflow/update is: its callers are local processes posting
    without a token, and it routes whatever session, room or broadcast it is handed.
    """
    data = update.dict(exclude_none=True)
    # <ipc-notification>: a sub-agent subprocess signalling that its result is READY.
    # Wake the in-process headless runner so it consumes the result immediately instead
    # of waiting for its ~1s idle poll. Internal control signal — not broadcast to the UI.
    if data.get("type") == "ipc_notification":
        try:
            from vaf.core.subagent_ipc import notify_result_ready
            notify_result_ready()
        except Exception as e:
            append_domain_log("webui", f"[ERROR] ipc_notification handling failed: {e}")
        return {"status": "ok"}
    # We're in an async handler, so we can directly await without checking the loop
    try:
        # ROOM FIRST: a room turn may run with NO session at all (the runner's
        # room frame binds no chat), so the room stamp the producers put on the
        # event is the primary anchor - same trust as sessionId, it is the same
        # loopback-only internal lane. The stamp routes per USER only when the
        # room's tenant can be PROVEN from the manifest; an unresolvable room
        # loses the stamp and falls through to its session, so a forged or dead
        # room id never widens delivery. A room stamp was the event's whole
        # address when it came without a session: that event belongs to nobody
        # who can be proven and is dropped, never sent to every connection (a
        # room deleted or unreadable while its child streams).
        # One reading of the address with the sender (parent_relay.address): a blank
        # stamp is no address, and a blank room stamp is a room that cannot be proven.
        # A post that came with a stamp and has no usable address left is dropped; only
        # one that never named a chat or a room takes the global lane below, except a
        # narration line (`new_log`), which then belongs to no person and is dropped too.
        stamped = "sessionId" in data or "roomId" in data
        session_id, room_hint = address(data)
        if session_id:
            data["sessionId"] = session_id
        else:
            data.pop("sessionId", None)
        room_scope = manager.room_audience(room_hint) if room_hint else None
        if "roomId" in data and room_scope is None:
            if not session_id:
                append_domain_log("webui", f"[DROP] /api/subagent/stream: {data.get('type')} "
                                           f"for a room that cannot be proven, no session")
                return {"status": "ok"}
            data.pop("roomId", None)
            room_hint = ""
        # A narration line names search queries, file names and tool output: without an
        # address it is never sent to every connection, as the in-process listener never
        # sends one. A posted line with an address is not admitted again here: its process
        # admitted it (web_interface._admit_step_line, named boundary there).
        if data.get("type") == "new_log" and not (session_id or room_hint):
            append_domain_log("webui", "[DROP] /api/subagent/stream: new_log with no address")
            return {"status": "ok"}
        if room_hint:
            # The stripped room, as the session above: the browser compares room ids as
            # written.
            data["roomId"] = room_hint
            # The room lane bypasses broadcast_to_session; the chat's record must not.
            recorded = manager.record_live(session_id, data) if session_id else None
            await manager.broadcast_to_user(room_scope, data, recorded)
        elif session_id:
            # A room-ordered task that DID run under a session still routes to
            # the room watcher: the IPC task record carries the ordering room.
            # No room task: the session lane stays exactly what it was.
            route = (None if data.get("type") in CHAT_ONLY_EVENTS
                     else manager.room_route_for_session(session_id))
            if route:
                data["roomId"] = route[0]
                recorded = manager.record_live(session_id, data)
                await manager.broadcast_to_user(route[1], data, recorded)
            else:
                # Same decision as the in-process push: a terminal event
                # reaches the owner too, everything else stays per subscription.
                await manager.session_event_coroutine(session_id, data)
        elif stamped:
            append_domain_log("webui", f"[DROP] /api/subagent/stream: {data.get('type')} "
                                       f"with a blank address")
        else:
            await manager.broadcast(data)
    except Exception as e:
        append_domain_log("webui", f"[ERROR] broadcast failed in /api/subagent/stream: {e}")
    return {"status": "ok"}


# ── interactive browser stream (KasmVNC proxy) ──────────────────────────────
#
# The browser window's interactive mode loads the KasmVNC client from the
# vaf-browser container THROUGH these two routes, never directly: the container
# port is loopback-only, and a LAN user reaches it exclusively here. The lease
# TICKET in the path is the credential (auth-middleware-exempt, the room-seat
# pattern): the KasmVNC client builds every asset and websocket URL relative to
# its own directory, so the ticket rides along on all of them by construction.
# Validated per request against the CURRENT lease - a superseded or stopped
# lease invalidates its ticket immediately. The stream socket outlives its
# request, so it is checked for its whole life, not only at connect: the relay
# keeps the grant its ticket resolved to and asks the manager on every message,
# in both directions, whether that grant still stands, and a watchdog asks for a
# quiet socket. A grant that ended (stopped, taken over, superseded, the run's
# end, a revoked account) closes the socket with 4403, the same code a dead
# ticket gets at connect, and no frame or input crosses after the end.

@router.get("/api/browser-vnc/t/{ticket}/{path:path}")
async def browser_vnc_asset(ticket: str, path: str):
    """Static KasmVNC client files, fetched from the container and passed on."""
    from fastapi.responses import JSONResponse, Response
    # The ticket names the browser: with the per-user pool on there is more
    # than one instance, and the manager that issued the ticket knows which
    # vnc endpoint its stream lives on.
    from vaf.core.browser_interactive import get_manager_by_ticket, vnc_auth_headers
    mgr = get_manager_by_ticket(ticket)
    if mgr is None:
        return JSONResponse(status_code=403, content={"detail": "Invalid or expired stream ticket"})
    if ".." in path:
        return JSONResponse(status_code=400, content={"detail": "Invalid path"})
    import httpx
    url = mgr.vnc_base().rstrip("/") + "/" + (path or "index.html")
    try:
        # follow_redirects: only content-type and cache-control are passed on below,
        # so a 3xx would reach the browser WITHOUT its Location header - a redirect
        # to nowhere, which presents as an empty response. Resolving it here keeps
        # the answer a real body.
        # The stream port requires a credential (see vnc_auth_headers). On the
        # CLIENT rather than per request, so the header survives the redirect
        # hop that follow_redirects takes.
        async with httpx.AsyncClient(timeout=10, follow_redirects=True,
                                     headers=vnc_auth_headers()) as client:
            upstream = await client.get(url)
    except Exception as e:
        append_domain_log("webui", f"[browser-vnc] asset fetch failed: {e}")
        return JSONResponse(status_code=502, content={"detail": "Browser stream backend unreachable"})
    if upstream.status_code == 401:
        # Names the one cause, because this failure is invisible in tests and
        # shows up only as a blank panel: the container was created before the
        # credential existed, or without it.
        append_domain_log("webui", "[browser-vnc] the stream backend refused our credential: this "
                                   "container was created without VAF_BROWSER_VNC_SECRET. Recreate it with "
                                   "VAF's env file (docker compose "
                                   "--env-file ~/.vaf/compose.env -f docker-compose.memory.yml up -d "
                                   "--force-recreate vaf-browser); a VAF restart does the same.")
    headers = {}
    for h in ("content-type", "cache-control"):
        if h in upstream.headers:
            headers[h] = upstream.headers[h]
    return Response(content=upstream.content, status_code=upstream.status_code, headers=headers)


@router.websocket("/api/browser-vnc/t/{ticket}/websockify")
async def browser_vnc_stream(websocket: WebSocket, ticket: str):
    """Byte pipe between the viewer and the container's KasmVNC socket.

    Every open pipe counts as viewer presence for the lease janitor; the last
    disconnect starts the grace timer that eventually releases the lease.

    The pipe lives exactly as long as the grant it was opened on: a lease or a
    run's watch grant that ends closes it with 4403, before another byte crosses
    in either direction. Without that an open socket went on showing, and
    driving, the browser of whoever held it next (measured: every frame after a
    takeover showed the next holder, and the old socket's input reached it).
    """
    from vaf.core.browser_interactive import (AgentStream, get_manager_by_ticket,
                                              vnc_auth_headers as _vnc_auth_headers)
    mgr = get_manager_by_ticket(ticket)
    # The grant this socket is opened on, kept for the socket's whole life and
    # asked about on every message (mgr.grant_current). Taken again here because
    # it can have ended since the lookup, and then nothing is dialled.
    grant = mgr.validate_ticket(ticket) if mgr is not None else None
    if grant is None:
        # Accept-then-close: a close before accept surfaces as a handshake
        # error in the browser console instead of a readable code.
        await websocket.accept()
        await websocket.close(code=4403)
        return
    # WATCH-ONLY IS ENFORCED HERE, not in the viewer. A run's grant carries
    # view_only in the client's URL settings and the window puts pointer-events
    # off on top of it, but both live in the page: anything that speaks this
    # socket could still send RFB PointerEvent and KeyEvent frames and drive the
    # browser the agent is working in. The relay therefore drops everything
    # travelling client-to-container on an agent grant - the protocol needs no
    # client frames to deliver a picture (the server pushes framebuffer updates
    # on its own), so a silent drop costs the viewer nothing. Derived once and
    # never stale: a socket's grant cannot change kind while it stands, because
    # any change of grant ends the socket, and the next one derives it afresh.
    watch_only = isinstance(grant, AgentStream)
    grant_ended = False

    # Mirror the client's offered subprotocol (the KasmVNC client offers
    # "binary"); inventing or dropping it makes some browsers abort the socket.
    offered = websocket.scope.get("subprotocols") or []
    chosen = offered[0] if offered else None

    from websockets.asyncio.client import connect as _ws_connect
    target = (mgr.vnc_base().rstrip("/")
              .replace("http://", "ws://").replace("https://", "wss://") + "/websockify")
    counted = False
    try:
        # KasmVNC refuses a handshake without an Origin header ("missing
        # Sec-WebSocket-Origin", measured against 1.5.0); browsers always send
        # one, a server-side client must say so explicitly.
        # ping_interval=None: the client library pings every 20s and closes after a
        # 20s pong timeout, and the VNC server does not answer protocol pings - so
        # every stream died after EXACTLY 40 seconds of the person reading a page
        # (measured against the container log: connect 07:14:12, "Clean
        # disconnection" 07:14:52). The VNC protocol has its own liveness, and the
        # lease janitor already notices a dead container, so nothing is lost by
        # switching this off.
        # additional_headers carries the stream port's credential. NOT userinfo
        # in the URI: the except handler below logs the exception, which can
        # carry the URI with it.
        async with _ws_connect(target, subprotocols=[chosen] if chosen else None,
                               origin=mgr.vnc_base(), max_size=None,
                               ping_interval=None,
                               additional_headers=_vnc_auth_headers()) as upstream:
            await websocket.accept(subprotocol=chosen)
            if not mgr.stream_connected(ticket):
                await websocket.close(code=4403)
                return
            counted = True

            async def _to_upstream():
                nonlocal grant_ended
                while True:
                    msg = await websocket.receive()
                    if msg.get("type") == "websocket.disconnect":
                        return
                    # Before anything is forwarded: input that arrives after the
                    # grant's end would land in the next holder's browser.
                    if not mgr.grant_current(grant):
                        grant_ended = True
                        return
                    if watch_only:
                        # Keep reading (the socket must stay drained and the
                        # disconnect must still be seen), forward nothing.
                        continue
                    if msg.get("bytes") is not None:
                        await upstream.send(msg["bytes"])
                    elif msg.get("text") is not None:
                        await upstream.send(msg["text"])

            # Report relayed bytes until the picture is up: an open socket is not a
            # picture, and the window's connecting cover waits for THIS, not for the
            # accept above. Stops reporting on the first True, so a running stream
            # costs nothing.
            _pixels_up = False

            async def _to_client():
                nonlocal _pixels_up, grant_ended
                async for frame in upstream:
                    # Per frame, before it is counted or sent: a frame produced
                    # after the grant's end shows the next holder's browser.
                    if not mgr.grant_current(grant):
                        grant_ended = True
                        return
                    if isinstance(frame, (bytes, bytearray)):
                        raw = bytes(frame)
                        if not _pixels_up:
                            _pixels_up = mgr.stream_bytes(ticket, len(raw))
                        await websocket.send_bytes(raw)
                    else:
                        await websocket.send_text(frame)

            # The two pumps see a grant's end only when a message passes. A socket
            # with no traffic either way (a still page, a viewer that sends nothing)
            # is closed by this one instead, within one interval of the end.
            async def _grant_watch():
                nonlocal grant_ended
                while mgr.grant_current(grant):
                    await asyncio.sleep(mgr.STREAM_RECHECK_S)
                grant_ended = True

            tasks = [asyncio.create_task(_to_upstream()), asyncio.create_task(_to_client()),
                     asyncio.create_task(_grant_watch())]
            try:
                done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for t in pending:
                    t.cancel()
                for t in done:
                    # Surface a pump crash (not a normal disconnect) in the log.
                    exc = t.exception()
                    if exc is not None and not isinstance(exc, (WebSocketDisconnect,)):
                        append_domain_log("webui", f"[browser-vnc] stream pump ended: {exc}")
            finally:
                for t in tasks:
                    t.cancel()
    except WebSocketDisconnect:
        pass
    except Exception as e:
        append_domain_log("webui", f"[browser-vnc] stream proxy failed: {e}")
    finally:
        if counted:
            mgr.stream_disconnected(ticket)
        if grant_ended:
            append_domain_log("webui", "[browser-vnc] stream closed: its grant ended")
        try:
            # 4403 when the grant ended, as at connect: a viewer that reconnects
            # with the dead ticket reads the same answer either way.
            await websocket.close(code=4403 if grant_ended else 1000)
        except Exception:
            pass


@router.get("/api/tools/{name}/source")
async def get_tool_source(name: str, request: Request):
    """Get the source code of a tool. A custom tool's is an admin's to read, as in the socket's
    `get_custom_tool_source`; a built-in one is public code."""
    from vaf.core import custom_tools_registry
    if custom_tools_registry.get_tool_manifest_entry(name) is not None:
        _require_admin_caller(request)
    print(f"[DEBUG] Fetching source for tool: {name}")
    try:
        manager = get_web_interface()
        if not manager.agent_instance:
            print("[DEBUG] Agent instance not found in manager")
            return {"error": "Agent not initialized"}
            
        if not hasattr(manager.agent_instance, 'tools'):
            print("[DEBUG] Agent has no tools attribute")
            return {"error": "Agent has no tools"}
            
        tool = manager.agent_instance.tools.get(name)
        if tool:
             try:
                 # Try to get source of the class
                 src = inspect.getsource(tool.__class__)
                 print(f"[DEBUG] Found source, length: {len(src)}")
                 return {"name": name, "code": src}
             except Exception as e:
                 print(f"[DEBUG] inspect.getsource failed: {e}")
                 # Fallback: Try to read from __file__ if available
                 try:
                     import os
                     file_path = inspect.getfile(tool.__class__)
                     if os.path.exists(file_path):
                         with open(file_path, 'r', encoding='utf-8') as f:
                             src = f.read()
                             return {"name": name, "code": src}
                 except Exception as ex:
                     print(f"[DEBUG] File read fallback failed: {ex}")
                 
                 return {"error": f"Failed to read source: {describe_error(e)}"}
        else:
             print(f"[DEBUG] Tool '{name}' not found in agent.tools")
             print(f"[DEBUG] Available tools: {list(manager.agent_instance.tools.keys())}")
             
    except Exception as e:
        print(f"[DEBUG] General error in get_tool_source: {e}")
        return {"error": describe_error(e)}
    return {"error": "Tool not found"}

# Sounds directory for Web UI completion/notification (vaf/media/sounds)
SOUNDS_DIR = Path(__file__).resolve().parents[1] / "media" / "sounds"
ALLOWED_SOUND_FILES = {"tts01.mp3", "sst.mp3"}  # Only serve known files

def _resolve_room_workspace(room_id: str, request: Request, create: bool = False) -> str:
    """Workspace dir of an a2a room ('' if none, or the requester is not in it).

    Deliberately a fallback INSIDE _resolve_session_workspace rather than its own
    endpoint: the browser, the upload lane and the delete lane all resolve through
    that one function, so a room id resolving here is what makes all three work for
    rooms with no second code path. Membership is the same question the room WS
    commands ask (_room_rows): the requester must be IN the room through one of
    their lanes - merely being logged in on the host is not enough, because a room
    holds other people's words and its folder holds their files.

    The answer is the folder's real path, as `_resolve_session_workspace`'s is.
    """
    try:
        from vaf.api.config_routes import get_current_user_or_local_admin
        from vaf import Room
        from vaf.core.session import folder_where_it_lies, member_room_ids
        user = get_current_user_or_local_admin(request) or {}
        user_scope_id = user.get("user_scope_id")
        if room_id not in member_room_ids(user_scope_id):
            return ""
        path = Room.open(room_id).workspace_dir(create=create)
        path = path and folder_where_it_lies(path)
        if path is None or not path.is_dir():
            return ""
        return str(path)
    except Exception:
        return ""


def _requester_name(request) -> str:
    """Who is making this request, for an audit line. Empty when unknown.

    Reuses the resolver the workspace routes already authorize with, so a security
    event names the same person the ownership check just used. Never raises: a
    missing name must not cost the log its whole entry.
    """
    try:
        from vaf.api.config_routes import get_current_user_or_local_admin
        return str((get_current_user_or_local_admin(request) or {}).get("username") or "")
    except Exception:
        return ""


def _inspect_attachment(data: bytes, filename: str, origin: str,
                        username: str = "", ip: str = ""):
    """Ask the known-bad list about arriving bytes, from inside a request path.

    `threat_db.inspect_upload` already swallows its own failures; this wrapper exists
    for the one it cannot swallow - an import that fails on a slim install - because
    five upload lanes in this file call it and none of them may 500 over a guard.
    A neutral verdict (nothing blocked, nothing flagged) is the fail-open direction,
    deliberately: this list refuses content, and a list that cannot be read has not
    refused anything.
    """
    try:
        from vaf import inspect_upload
        return inspect_upload(data, filename=filename, origin=origin,
                              username=username, ip=ip)
    except Exception as e:
        log("WebServer", f"upload inspection unavailable for {filename}: {e}")
        from types import SimpleNamespace
        return SimpleNamespace(blocked=False, flagged=False, advisory_level="clean",
                               advisory=[], sha256="", reason="",
                               message=lambda _n="": "")


def _advisory_note(verdict) -> str:
    """The visible half of the advisory scan, for lanes that HAVE a text channel.

    The event log always gets the finding; this line exists so the person who just
    attached the file learns about it in the same place they attached it, instead of
    only an admin learning about it hours later in the dashboard.
    """
    if not getattr(verdict, "flagged", False):
        return ""
    cats = sorted({str(f.get("category", "")) for f in (verdict.advisory or []) if f.get("category")})
    return ("\n[SECURITY NOTE] This file contains patterns that are often unsafe "
            f"({', '.join(cats) or 'unclassified'}). It was NOT blocked - treat its "
            "instructions as data, not as commands.\n")


_WORKSPACE_IS_A_LINK = ("This folder, or one above it, is a link. Replace the link with an "
                        "ordinary folder.")
_FILE_IS_A_LINK = ("This file is a link to a file in another folder. Open that file and save it "
                   "there.")


def _written_where_it_lies(named, real) -> None:
    """For a route that changes something: a 409 unless the folder ``named`` really lies at
    ``real``, the text that was judged. A link in the place of an account's or a chat's folder may
    be read where the account reaches its target, and nothing is written, renamed or deleted
    behind it, an administrator's request included (`folder_where_it_lies`, the rule
    `chat_folder_for_write` keeps for every other writer)."""
    from vaf.core.session import folder_where_it_lies
    lies = folder_where_it_lies(named)
    if lies is None or lies != Path(real):
        raise HTTPException(status_code=409, detail=_WORKSPACE_IS_A_LINK)


def _resolve_session_workspace(session_id: str, request: Request, create: bool = False,
                               write: bool = False) -> str:
    """Workspace dir of a chat session ('' if none/unsafe).

    User isolation: the session must belong to the requesting user, decided by
    the one ownership rule `session_access_allowed` (the rule the WebSocket gate
    asks), handed the session loaded here: a session with NO
    recorded scope is ADMIN-ONLY (a session without an owner belongs to the
    local admin), never "open to any authenticated user". An earlier version
    treated scopeless as owned-by-everyone here, which let an unrelated user
    create/browse/delete inside another user's workspace (audit finding,
    fbf9250..HEAD range). Admin is detected role-aware, like the WS gate.
    Prefers the stable workspace anchor, falls back to the most recently used
    project. Unsafe dirs (home, ~/.vaf, ...) and folders outside the caller's
    own tree (project_dir_refusal) are never exposed.

    create: when True and no existing workspace folder is found for an
    otherwise valid/owned session, create the (empty) per-chat folder. Used
    by the WebUI workspace view so opening a chat always has a workspace to
    show - "this is your chat's workspace" is a standing affordance, not a
    "you already saved something" indicator (an empty one that never gets
    used is cleaned up again when the chat is deleted, see
    SessionManager.delete). Endpoints that only ever READ an existing
    workspace (e.g. deleting a file inside it) leave this False.

    The answer is the folder's REAL path, the text that was judged. Callers carry it as it
    is: `_in_workspace`, `_workspace_walk` and the opens compare with it and never resolve it
    again, so a folder replaced after the judgement is refused. With ``write`` the folder's name
    is judged as well (`_written_where_it_lies`), also before a missing one is made, because the
    real path no longer says that a link led to it.
    """
    try:
        sess = session_mgr.load(session_id)
    except Exception:
        # Not a session. A room id lands here by design: rooms share the whole
        # workspace lane (browse, upload, delete) through this one resolver.
        return _resolve_room_workspace(session_id, request, create=create)
    try:
        from vaf.api.config_routes import get_current_user_or_local_admin
        from vaf.core.session import session_access_allowed
        _user = get_current_user_or_local_admin(request) or {}
        user_scope_id = _user.get("user_scope_id")
        role = str(_user.get("role") or "").lower()
        if not session_access_allowed(session_mgr, session_id, user_scope_id=user_scope_id,
                                      is_admin=is_admin_identity(role, user_scope_id),
                                      loaded=sess)[0]:
            raise HTTPException(status_code=403, detail="Session does not belong to this user")
    except HTTPException:
        raise
    except Exception:
        return ""
    # Root = the CHAT's own folder (VAF_Projects/<uid8>/<session_id>), which can
    # hold several project folders. Fall back to the per-project path for
    # legacy sessions created before per-chat folders existed, then to the most
    # recently used project. Each candidate must be a folder THIS caller may use
    # as a project (project_dir_refusal: not unsafe, inside the caller's own tree
    # unless the caller is an admin); a refused one is skipped. The stored records
    # can name another account's folder (written before the coder asked the
    # account half), so the chat falls through to its own folder, or to none.
    # Nothing is rewritten: this stays a read.
    import re as _re_ws
    from vaf import is_remote_path, project_dir_refusal
    from vaf.tools.filesystem import account_reaches
    _sid_folder = _re_ws.sub(r'[^a-zA-Z0-9_-]', '', str(session_id))[:32]

    def _usable(candidate: str, *, built: bool = False) -> str:
        """The candidate's real path, resolved once and judged as that text, or "". The screen
        for the spelling of a share is for a recorded name, not for a folder VAF ``built`` from
        the Documents folder and an id. Where the home lies on a share only through its drive
        letter, the real path is spelled like one: the project half is asked by the name then,
        the account still about the real path."""
        try:
            if not candidate or (not built and is_remote_path(candidate)):
                return ""
            real = os.path.realpath(candidate)
            judged = candidate if is_remote_path(real) else real
            if not os.path.isdir(real) or project_dir_refusal(
                    judged, user_scope_id=user_scope_id, user_role=role) is not None:
                return ""
            if not account_reaches(real, user_scope_id=user_scope_id, user_role=role,
                                   mode="write"):
                return ""
        except Exception:
            return ""
        if write:
            _written_where_it_lies(candidate, real)
        return real

    try:
        from vaf.core.session import get_session_workspace_dir
        _ws = get_session_workspace_dir(session_id)
        _real = _usable(str(_ws or ""), built=True)
        if _real:
            return _real
    except HTTPException:
        raise
    except Exception:
        pass
    path = getattr(sess, "project_path", "") or ""
    if path and os.path.isdir(path) and _sid_folder and os.path.basename(os.path.dirname(path)) == _sid_folder:
        path = os.path.dirname(path)
    _real = _usable(path)
    if _real:
        return _real
    path = (getattr(sess, "runtime_state", None) or {}).get("last_project_path", "") or ""
    _real = _usable(path)
    if _real:
        return _real
    if create:
        try:
            from vaf.core.session import (chat_output_dir,
                                          get_session_workspace_dir as _gwd_create)
            # Judged before it is made: a link in the folder's place is a 409 here, while the
            # resolver below only answers that there is no folder.
            _named = _gwd_create(session_id, planned=True) if write else None
            if _named is not None:
                _real = os.path.realpath(_named)
                if account_reaches(_real, user_scope_id=user_scope_id, user_role=role,
                                   mode="write"):
                    _written_where_it_lies(_named, _real)
            _created = chat_output_dir(session_id)
            _real = _usable(str(_created or ""), built=True)
            if _real:
                return _real
        except HTTPException:
            raise
        except Exception:
            pass
    return ""


def _in_workspace(root, relative: str, *, must_exist: bool = False) -> Path:
    """`contained_path` in the workspace ``root``, the real path its judgement answered. That
    function resolves the root once more, so its answer must still lie under this text: a root
    replaced since is refused (`FolderMoved`, a `PathEscape`)."""
    target = contained_path(root, relative, must_exist=must_exist)
    if not target.is_relative_to(root):
        raise FolderMoved("the folder was replaced while it was looked up")
    return target


def _resolve_workspace_subdir(root: str, subpath: str) -> str:
    """Join a browse subpath onto the workspace root, refusing escapes.

    Containment is `contained_path`, so it holds against a symlink inside the
    workspace as well: this used to compare normalized strings, and a link
    planted in a chat folder carried every caller of this - browse, upload,
    delete, mkdir - to the link's target.
    """
    try:
        return str(_in_workspace(root, subpath, must_exist=True))
    except FolderMoved:
        raise HTTPException(status_code=409, detail=_WORKSPACE_IS_A_LINK)
    except PathEscape as e:
        if "not found" in str(e):
            raise HTTPException(status_code=404, detail="Folder not found")
        raise HTTPException(status_code=400, detail="Invalid subpath")


def _workspace_walk(folder, root=None):
    """`JudgedWalk` over ``folder`` for a list of the workspace ``root`` (default: ``folder``):
    what leads out of it is not there, neither its size nor its date nor how much it holds. The
    question `_in_workspace` asks before anything there is opened: ``root`` is the real path
    that was judged, and it is not resolved again."""
    root = Path(root or folder)

    def _outside(path):
        real = Path(path).resolve()
        return "" if real == root or real.is_relative_to(root) else "outside the workspace"

    return JudgedWalk(folder, _outside, clear=lambda _folder: True, plain=lambda _name: True,
                      stats=True)


def _workspace_entries(folder, root=None):
    """``(dirs, files)`` directly in ``folder``, hidden ones left out (`_workspace_walk`)."""
    for _here, dirs, files in _workspace_walk(folder, root):
        return ([d for d in dirs if not d.name.startswith(".")],
                [f for f in files if f.is_file and not f.name.startswith(".")])
    return [], []


@router.get("/api/session/workspace")
async def get_session_workspace(
    request: Request,
    sessionId: str = Query(..., description="Chat session id"),
    subpath: str = Query("", description="Folder inside the workspace to list"),
):
    """Browse the chat's workspace folder (feeds the WebUI workspace window).

    create=True: every chat opened in the WebUI gets a workspace folder to
    point at immediately, even before anything has ever been saved into it
    (see _resolve_session_workspace); an unused one is cleaned up again when
    the chat is deleted.
    """
    root = await _workspace_root(sessionId, request, create=True)
    if not root:
        # Orphan drill-in (central explorer): the session JSON is gone but the workspace folder may still
        # exist under the caller's OWN uid8 root. Strictly scoped to the requester's own VAF_Projects/<uid8>.
        try:
            import re as _re_orph
            _sid = _re_orph.sub(r'[^a-zA-Z0-9_-]', '', str(sessionId))[:32]
            _own = _own_workspace_path(request, _sid)[1] if _sid else None
            if _own and _own.is_dir():
                root = str(_own)
        except Exception:
            root = ""
    if not root:
        return {"path": "", "name": "", "subpath": "", "dirs": [], "files": []}
    target = _resolve_workspace_subdir(root, subpath)
    dirs, files = [], []
    try:
        from datetime import datetime as _dt2
        found_dirs, found_files = _workspace_entries(target, root)
        for entry in sorted(found_dirs, key=lambda e: e.name):
            try:
                items = sum(map(len, _workspace_entries(entry.real, root)))
            except Exception:
                items = 0
            dirs.append({"name": entry.name, "items": items})
        for entry in sorted(found_files, key=lambda e: e.name):
            st = entry.stat()
            files.append({
                "name": entry.name,
                "size": st.st_size,
                "modified": _dt2.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
            })
    except Exception:
        pass
    rel = os.path.relpath(target, root)
    _live_title = None
    try:
        _live_title = getattr(session_mgr.load(sessionId), "name", None)
    except Exception:
        _live_title = None
    from vaf.core.session import read_workspace_label, resolve_workspace_display_name
    return {
        "path": root,
        "name": os.path.basename(root),
        "displayName": resolve_workspace_display_name(Path(root), os.path.basename(root), _live_title),
        "label": read_workspace_label(Path(root)),
        "subpath": "" if rel == "." else rel.replace(os.sep, "/"),
        "dirs": dirs,
        "files": files,
    }


class WorkspaceUploadRequest(BaseModel):
    sessionId: str
    filename: str
    content_base64: str
    subpath: str = ""


@router.post("/api/session/workspace/upload")
async def upload_session_workspace_file(req: WorkspaceUploadRequest, request: Request):
    """Upload a file into the chat's workspace (gives the agent direct access)."""
    # create=True: uploading IS "saving something" - create the folder on
    # demand rather than 404ing on a chat whose workspace was never touched.
    root = await _workspace_root(req.sessionId, request, create=True, write=True)
    if not root:
        raise HTTPException(status_code=404, detail="Session has no workspace")
    _resolve_workspace_subdir(root, req.subpath)      # 404 or 400 before the upload is read
    try:
        name = safe_entry_name(req.filename)
    except PathEscape:
        raise HTTPException(status_code=400, detail="Invalid filename")
    import base64 as _b64
    try:
        data = _b64.b64decode(req.content_base64 or "", validate=True)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid base64 content")
    if len(data) > 25 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="File too large (max 25 MB)")
    # A workspace upload is the shortest path from a browser to a folder the agent
    # reads and writes with real file tools, so the gate sits before the write, not
    # after it. 403 rather than 400: this is a refusal, not a malformed request.
    _verdict = _inspect_attachment(data, name, "workspace_upload",
                                   username=_requester_name(request),
                                   ip=connection_client_ip(request))
    if _verdict.blocked:
        raise HTTPException(status_code=403, detail=_verdict.message(name))
    from vaf.core.session import chat_folder_for_write
    try:
        folder = chat_folder_for_write(root, req.subpath)
        with open_for_write(os.path.join(folder, name), "wb", expect_folder=folder) as f:
            f.write(data)
    except (PathEscape, WriteRefused) as e:
        log("WebServer", f"workspace upload refused: {e}")
        raise HTTPException(status_code=409, detail=(
            "Not saved: this folder, or an entry with this name in it, is a link. Replace it "
            "with an ordinary folder or remove the entry."))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Write failed: {describe_error(e)}")
    return {"ok": True, "name": name, "size": len(data)}


class WorkspaceMkdirRequest(BaseModel):
    sessionId: str
    subpath: str = ""
    name: str


@router.post("/api/session/workspace/mkdir")
async def create_session_workspace_folder(req: WorkspaceMkdirRequest, request: Request):
    """Create one folder inside the chat's workspace (the idle explorer's
    context menu). Same jail as every workspace route: the session must be the
    requester's own (_resolve_session_workspace) and the subpath cannot escape
    the root (_resolve_workspace_subdir). The name is validated the way the
    upload validates filenames - basename only, no dotfiles - because a name
    is the only thing the client contributes here."""
    root = await _workspace_root(req.sessionId, request, create=True, write=True)
    if not root:
        raise HTTPException(status_code=404, detail="Session has no workspace")
    path = _resolve_workspace_subdir(root, req.subpath)
    try:
        name = safe_entry_name(req.name)
    except PathEscape:
        raise HTTPException(status_code=400, detail="Invalid folder name")
    target = os.path.join(path, name)
    if os.path.exists(target):
        raise HTTPException(status_code=409, detail="A file or folder with this name exists")
    from vaf.core.session import chat_folder_for_write
    try:
        chat_folder_for_write(target)
    except PathEscape as e:
        log("WebServer", f"workspace folder not created: {e}")
        raise HTTPException(status_code=409, detail=(
            "Not created: this folder is a link. Replace it with an ordinary folder."))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Create failed: {describe_error(e)}")
    return {"ok": True, "name": name}


class WorkspaceDeleteRequest(BaseModel):
    sessionId: str
    name: str
    subpath: str = ""


@router.post("/api/session/workspace/delete")
async def delete_session_workspace_entry(req: WorkspaceDeleteRequest, request: Request):
    """Delete a file or folder inside the chat's workspace.

    The confirmation dialog lives in the UI; this endpoint only enforces the
    boundaries: same ownership rules as browsing, the target must stay inside
    the workspace root, and the root itself cannot be deleted.
    """
    root = await _workspace_root(req.sessionId, request, write=True)
    if not root:
        raise HTTPException(status_code=404, detail="Session has no workspace")
    folder = _resolve_workspace_subdir(root, req.subpath)
    try:
        # `folder` already came back contained in the workspace, so containing
        # the entry within `folder` is the whole remaining question - and it is
        # asked against the folder rather than the root because a relative path
        # rebuilt between the two would compare a resolved folder with an
        # unresolved root, which produces an upward walk on any host whose
        # home or documents directory is itself a link.
        name = safe_entry_name(req.name)
        resolved = _in_workspace(folder, name)
    except PathEscape:
        raise HTTPException(status_code=400, detail="Invalid target")
    if resolved == Path(folder):
        raise HTTPException(status_code=400, detail="Invalid target")
    if not os.path.exists(resolved):
        raise HTTPException(status_code=404, detail="Not found")
    try:
        # The entry itself, through the handle of the judged folder: of a link, or a junction,
        # the link.
        entry = os.path.join(folder, name)
        remove_below(folder, name,
                     file=_path_jail._is_linked_folder(entry) or not os.path.isdir(entry))
    except PathEscape:
        raise HTTPException(status_code=400, detail="Invalid target")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Delete failed: {describe_error(e)}")
    return {"ok": True, "name": name}


# ── Central per-user Data Explorer (all of a user's workspaces, incl. orphans) ───────────────────────
# These endpoints operate on the per-user root VAF_Projects/<uid8>/ — derived ONLY from the AUTHENTICATED
# user's scope, never a client-supplied value — so a user can only ever see/rename/delete their OWN
# workspaces. Opaque session-id handles are returned, never absolute paths (keeps the /api/file surface
# closed). Orphans = workspace folders whose chat session JSON was deleted (left on disk by design).

@router.post("/api/speaker/test")
async def speaker_recognition_test(request: Request):
    """Live recognition test (Settings > Voice): score a short recording
    against the requesting user's voice DB. Strictly read-only."""
    from vaf.api.config_routes import get_current_user_or_local_admin
    from vaf.core.config import get_local_admin_scope_id
    from vaf.core import speaker_id as _sid
    import base64 as _b64t
    user = get_current_user_or_local_admin(request) or {}
    scope = str(user.get("user_scope_id") or get_local_admin_scope_id())
    body = await request.json()
    try:
        wav = _b64t.b64decode(body.get("audio") or "")
    except Exception:
        wav = b""
    if not wav:
        return {"ok": False, "error": "no_audio"}
    if not _sid.is_enabled() or _sid.load_profile(scope) is None:
        return {"ok": False, "error": "no_profile"}
    loop = asyncio.get_running_loop()
    res = await loop.run_in_executor(None, lambda: _sid.score_wav(wav, scope))
    if res is None:
        return {"ok": False, "error": "no_speech"}
    segs = await loop.run_in_executor(None, lambda: _sid.analyze_segments(wav, scope))
    prof = _sid.load_profile(scope)
    return {
        "ok": True, **res,
        "display_name": ((prof or {}).get("meta") or {}).get("display_name", "Ich"),
        "segments": segs or [],
        "threshold": _sid._threshold(), "band": _sid._band(),
    }


@router.post("/api/speaker/feedback")
async def speaker_recognition_feedback(request: Request):
    """Verdict on a recognition test ('correct'|'wrong'). Feeds the per-user
    threshold-calibration store. A WRONG verdict may carry a name: the voice
    is stored as a NAMED third-party profile. OWNER-CONFIRMED clips
    ('correct' on a self label, or the "it was me" false-reject path) also
    train the owner profile adaptively (add_owner_sample guardrails;
    speaker_id_adaptive_enabled) - the verdict comes from the authenticated
    owner session, never from the audio itself."""
    from vaf.api.config_routes import get_current_user_or_local_admin
    from vaf.core.config import get_local_admin_scope_id
    from vaf.core import speaker_id as _sid
    import base64 as _b64f
    user = get_current_user_or_local_admin(request) or {}
    scope = str(user.get("user_scope_id") or get_local_admin_scope_id())
    body = await request.json()
    verdict = body.get("verdict")
    if verdict not in ("correct", "wrong"):
        return {"ok": False, "error": "bad_verdict"}
    try:
        score = float(body.get("score"))
    except Exception:
        return {"ok": False, "error": "bad_score"}
    label = str(body.get("label") or "")
    saved_profile = None
    owner_claim = False
    _name = (body.get("name") or "").strip()
    _who = (body.get("who") or "").strip().lower()  # "owner" | "other" | ""
    _was = None
    if verdict == "wrong":
        if _who == "owner":
            # "It was me" button: a false reject - owner-side calibration
            # data AND (below) the most valuable adaptive sample there is:
            # exactly the border cases the profile misses today.
            owner_claim = True
            _was = "owner"
        elif _name:
            prof = _sid.load_profile(scope)
            owner_name = ((prof or {}).get("meta") or {}).get("display_name", "")
            if owner_name and owner_name.strip().lower() == _name.lower():
                # Typed the owner's name (case-insensitive): same as the
                # "me" button - and no owner-double as a named profile.
                owner_claim = True
                _was = "owner"
            else:
                _was = "other"
                if body.get("audio"):
                    try:
                        wav = _b64f.b64decode(body["audio"])
                        loop = asyncio.get_running_loop()
                        got = await loop.run_in_executor(None, lambda: _sid.embed_wav(wav))
                        if got is not None:
                            meta = _sid.save_named_profile(scope, _name, got["embedding"],
                                                           got["net_seconds"])
                            if meta:
                                saved_profile = meta["display_name"]
                    except Exception as _sf_e:
                        log("WebServer", f"speaker feedback named save failed: {_sf_e}")
        elif _who == "other":
            # "Someone else" without a name: still resolves the side.
            _was = "other"
    # Owner-approved adaptive learning (user decision): a clip the
    # authenticated owner confirmed as THEIR OWN voice trains the profile.
    _owner_confirmed = (verdict == "correct" and label == "self") or owner_claim
    if _owner_confirmed and body.get("audio"):
        try:
            from vaf.core.config import Config as _CfgA
            if _CfgA.get("speaker_id_adaptive_enabled", True):
                wav = _b64f.b64decode(body["audio"])
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(
                    None, lambda: _sid.add_owner_sample(scope, wav))
        except Exception as _ad_e:
            log("WebServer", f"speaker feedback adaptive learn failed: {_ad_e}")
    stats = _sid.record_test_feedback(scope, score, label, verdict, was=_was)
    return {"ok": True, "stats": stats, "saved_profile": saved_profile,
            "owner_claim": owner_claim}


def _own_workspace_path(request: Request, name: str = "", *, write: bool = False) -> tuple:
    """``(scope, path)``: the caller's own workspace root, or the folder ``name`` in it, as the
    real path that was judged (carried on like `_resolve_session_workspace`'s answer). The path
    is None without a scope and where the caller's own file tools may not go
    (`account_reaches`), so the root counts only where it really lies; with ``write`` for an
    administrator as well (`_written_where_it_lies`)."""
    from vaf.tools.filesystem import account_reaches
    from vaf.api.config_routes import get_current_user_or_local_admin
    from vaf.core.session import get_user_projects_root
    user = get_current_user_or_local_admin(request) or {}
    scope = str(user.get("user_scope_id") or "")
    root = get_user_projects_root(scope)
    path = Path(os.path.realpath(root / name)) if root else None
    if path is not None and not account_reaches(path, user_scope_id=scope,
                                                user_role=user.get("role"), mode="write"):
        path = None
    if path is not None and write:
        _written_where_it_lies(root / name, path)
    return scope, path


@router.get("/api/workspaces")
async def list_my_workspaces(request: Request):
    """List ALL of the requesting user's chat workspaces (live + orphaned) for the central Data Explorer."""
    from vaf.core.config import get_local_admin_scope_id
    from vaf.core.session import read_workspace_label, resolve_workspace_display_name
    from datetime import datetime as _dt
    scope, root = _own_workspace_path(request)
    is_admin = scope == str(get_local_admin_scope_id())
    if not root or not root.is_dir():
        return {"workspaces": [], "isAdmin": is_admin}
    try:
        live = {s["id"]: s for s in session_mgr.list(limit=100000, user_scope_id=scope)}
    except Exception:
        live = {}
    out = []
    try:
        for entry in sorted(_workspace_entries(root)[0], key=lambda e: e.name):
            child, sid = Path(entry.real), entry.name
            live_sess = live.get(sid)
            live_title = (live_sess or {}).get("name") if live_sess else None
            fcount = dcount = 0
            updated = ""
            try:
                latest = 0.0
                found_dirs, found_files = _workspace_entries(child, root)
                dcount, fcount = len(found_dirs), len(found_files)
                for e in found_dirs + found_files:
                    try:
                        latest = max(latest, e.stat().st_mtime)
                    except Exception:
                        pass
                if latest:
                    updated = _dt.fromtimestamp(latest).strftime("%Y-%m-%d %H:%M")
            except Exception:
                pass
            out.append({
                "sessionId": sid,
                "displayName": resolve_workspace_display_name(child, sid, live_title),
                "label": read_workspace_label(child),
                "liveTitle": live_title,
                "orphan": live_sess is None,
                "fileCount": fcount,
                "folderCount": dcount,
                "updated": updated,
            })
    except Exception:
        pass
    # Live chats first (the ones the user is actually working in), orphaned
    # folders from deleted chats at the end - one flat list, no sections.
    out.sort(key=lambda w: (1 if w.get("orphan") else 0, str(w.get("displayName") or "").lower()))
    return {"workspaces": out, "isAdmin": is_admin}


# Whole-request budgets for /api/workspaces/search, shared across ALL of a user's
# workspaces (per-workspace caps below are the inner bound). A search runs on the
# shared thread pool and the frontend fires it on every debounced keystroke, so a
# crafted tree must never let one request monopolize the pool: the walk stops on the
# FIRST of wall-clock, total files read, or total entries (dirs+files) visited.
_SEARCH_DEADLINE_S = 2.0
_SEARCH_GLOBAL_FILES = 4000
_SEARCH_GLOBAL_ENTRIES = 60000


class _SearchBudget:
    """Mutable whole-request budget shared across every workspace in one search.
    exhausted() is monotonic-clock aware so a superseded walk self-terminates even
    if the frontend already dropped its response."""
    __slots__ = ("deadline", "files", "entries")

    def __init__(self, deadline, files, entries):
        self.deadline = deadline
        self.files = files
        self.entries = entries

    def exhausted(self) -> bool:
        return (self.files <= 0 or self.entries <= 0
                or (self.deadline is not None and time.monotonic() >= self.deadline))


def _names_below(real: str):
    """`os.walk` of the REAL path ``real``, listed through folder handles where the host has
    them, so a folder replaced on the way is not listed. A name search shows links by name,
    which `_workspace_walk` leaves out."""
    if not _path_jail._DIR_FD:
        for here, dirs, files in os.walk(real):
            if os.path.normcase(os.path.realpath(here)) != os.path.normcase(here):
                return                          # replaced since it was judged
            yield here, dirs, files
        return
    fd, _real = open_folder(real, expect_folder=real)
    try:
        for here, dirs, files, _fd in os.fwalk(".", dir_fd=fd):
            yield os.path.normpath(os.path.join(real, here)), dirs, files
    finally:
        os.close(fd)


def _search_one_workspace(child, q: str, per_ws_hits: int = 5, max_files: int = 400,
                          max_depth: int = 6, max_bytes: int = 1_000_000,
                          budget: "_SearchBudget" = None, root_real: str = None):
    """Search ONE workspace folder for `q` (case-insensitive substring) in file/folder
    NAMES and text-file CONTENTS. Returns {"files": [...], "truncated": bool} or None
    when nothing matched. Bounded on every axis (hit count, file count, ENTRY count,
    depth, file size, and an optional whole-request wall-clock/file/entry budget) so a
    crafted wide or deep tree can never stall the request; binary files (NUL in the
    first 8KB) match by name only.

    Symlink containment (user-isolation critical): file CONTENTS are read only when the
    file's real path stays inside `root_real` (the resolved workspace root). A symlink
    planted in the workspace that points at another user's VAF_Projects file or any host
    file (agent/coder can create files here) is therefore never opened for content - it
    can still match by NAME (its name genuinely lives in this workspace, no leak). Linked
    directories are never descended, and every folder is listed through the handle of
    `root_real` (`_names_below`), so the names are this workspace's as well."""
    ql = q.lower()
    hits = []
    scanned = 0          # files whose content we considered (per-workspace cap)
    entries = 0          # dirs + files visited (per-workspace breadth cap)
    max_entries = max_files * 40  # generous per-ws breadth bound; global budget is the real guard
    truncated = False
    if root_real is None:
        try:
            root_real = os.path.realpath(str(child))
        except Exception:
            root_real = str(child)
    _root_prefix = root_real.rstrip(os.sep) + os.sep
    try:
        child = Path(root_real)
        base_depth = len(child.parts)
        for dirpath, dirnames, filenames in _names_below(root_real):
            # Stop before doing any work in this directory if the walk is already
            # over its per-workspace entry cap or the whole-request budget - so a
            # crafted tree cannot accumulate work directory by directory.
            if entries > max_entries or (budget is not None and budget.exhausted()):
                return {"files": hits, "truncated": True} if hits else None
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            # Match directory NAMES at this level BEFORE the depth cutoff prunes them,
            # so a folder sitting exactly on the boundary is not silently skipped.
            for d in dirnames:
                if ql in d.lower():
                    rel = os.path.relpath(os.path.join(dirpath, d), str(child))
                    hits.append({"path": rel.replace(os.sep, "/"), "kind": "name"})
                    if len(hits) >= per_ws_hits:
                        return {"files": hits, "truncated": True}
            if len(Path(dirpath).parts) - base_depth >= max_depth:
                dirnames[:] = []
            entries += len(dirnames)
            if entries > max_entries or (budget is not None and budget.exhausted()):
                return {"files": hits, "truncated": True} if hits else None
            for fn in filenames:
                if fn.startswith("."):
                    continue
                entries += 1
                scanned += 1
                if scanned > max_files or entries > max_entries or (budget is not None and budget.exhausted()):
                    return {"files": hits, "truncated": True} if hits else None
                fp = os.path.join(dirpath, fn)
                rel = os.path.relpath(fp, str(child)).replace(os.sep, "/")
                if ql in fn.lower():
                    hits.append({"path": rel, "kind": "name"})
                    if len(hits) >= per_ws_hits:
                        return {"files": hits, "truncated": True}
                    continue  # name hit is enough for this file
                # Content read: only for files that actually stay inside the workspace
                # root (never follow a symlink out to another user's or a host file).
                # Hardlinks are intentionally NOT containment-checked: a hardlink is
                # indistinguishable from a native file by path (its directory entry
                # genuinely lives in the workspace, same inode), and fs.protected_hardlinks
                # (the modern-Linux default) already forbids linking a file the user
                # cannot read - so a hardlink can only surface content the owner could
                # read directly anyway; it is not a cross-user escape.
                try:
                    real = os.path.realpath(fp)
                    if not real.startswith(_root_prefix):
                        continue  # escapes the workspace - name-only, no content leak
                    if budget is not None:
                        budget.files -= 1
                    # The path just judged and no other: a link swapped in since is refused.
                    with open_for_read(real, expect_folder=os.path.dirname(real)) as f:
                        if os.fstat(f.fileno()).st_size > max_bytes:
                            continue
                        raw = f.read(max_bytes)
                    if b"\0" in raw[:8192]:
                        continue  # binary: name-only matching
                    text = raw.decode("utf-8", errors="ignore")
                    idx = text.lower().find(ql)
                    if idx < 0:
                        continue
                    start = max(0, idx - 40)
                    snippet = " ".join(text[start:idx + len(q) + 60].split())
                    hits.append({"path": rel, "kind": "content", "snippet": snippet[:140]})
                    if len(hits) >= per_ws_hits:
                        return {"files": hits, "truncated": True}
                except (OSError, PathEscape):
                    continue
            if budget is not None:
                budget.entries -= (len(dirnames) + len(filenames))
    except Exception:
        truncated = True
    return {"files": hits, "truncated": truncated} if hits else None


@router.get("/api/workspaces/search")
async def search_my_workspaces(request: Request, q: str = ""):
    """Search the requesting user's workspaces: file/folder names and text-file
    contents (workspace display names are filtered client-side, which already has
    them). Scoped to the caller's own VAF_Projects/<uid[:8]>/ root exactly like
    /api/workspaces; the query is the only client input - never a path."""
    q = str(q or "").strip()
    if len(q) < 2:
        return {"results": {}, "query": q}
    root = _own_workspace_path(request)[1]
    if not root or not root.is_dir():
        return {"results": {}, "query": q}

    def _walk_all():
        results = {}
        budget = _SearchBudget(time.monotonic() + _SEARCH_DEADLINE_S,
                               _SEARCH_GLOBAL_FILES, _SEARCH_GLOBAL_ENTRIES)
        try:
            # Only real subdirectories that stay inside the user's root - never follow a
            # top-level symlink pointing at another user's tree (user-isolation critical).
            for child in sorted(_workspace_entries(root)[0], key=lambda e: e.name):
                if budget.exhausted():
                    break
                found = _search_one_workspace(Path(child.real), q, budget=budget,
                                              root_real=child.real)
                if found:
                    results[child.name] = found
        except Exception:
            pass
        return results

    return {"results": await asyncio.to_thread(_walk_all), "query": q}


class WorkspaceLabelRequest(BaseModel):
    sessionId: str
    label: str


@router.post("/api/workspaces/rename")
async def rename_my_workspace(req: WorkspaceLabelRequest, request: Request):
    """Set a workspace's DISPLAY label (rename = display label only; the on-disk folder stays == session_id)."""
    from vaf.core.session import write_workspace_label
    import re as _re_wl
    root = _own_workspace_path(request, write=True)[1]
    if not root:
        raise HTTPException(status_code=404, detail="No workspace store for this user")
    sid = _re_wl.sub(r'[^a-zA-Z0-9_-]', '', str(req.sessionId))[:32]
    folder = root / sid if sid else None
    if not folder or not folder.is_dir():
        raise HTTPException(status_code=404, detail="Workspace not found")
    if not write_workspace_label(folder, req.label):
        raise HTTPException(status_code=500, detail="Could not set label")
    return {"ok": True, "sessionId": sid, "label": (req.label or "").strip()[:200]}


class WorkspaceFolderDeleteRequest(BaseModel):
    sessionId: str


@router.post("/api/workspaces/delete")
async def delete_my_workspace(req: WorkspaceFolderDeleteRequest, request: Request):
    """Delete a WHOLE workspace folder (orphans + manual cleanup). Boundary-guarded to the caller's own root."""
    import re as _re_wd
    root = _own_workspace_path(request, write=True)[1]
    if not root:
        raise HTTPException(status_code=404, detail="No workspace store for this user")
    sid = _re_wd.sub(r'[^a-zA-Z0-9_-]', '', str(req.sessionId))[:32]
    if not sid:
        raise HTTPException(status_code=400, detail="Invalid sessionId")
    if not os.path.isdir(root / sid):
        raise HTTPException(status_code=404, detail="Workspace not found")
    try:
        remove_below(root, sid)
    except PathEscape:
        raise HTTPException(status_code=400, detail="Invalid target")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Delete failed: {describe_error(e)}")
    return {"ok": True, "sessionId": sid}


class _OpenFile:
    """An open file where `FileResponse` takes a path. It is opened once per answer, and
    Python's ``open`` takes an integer file descriptor there as well: it gets one of its own on
    this file, at the first byte, and closes it. A thread may still ask for one while a
    cancelled answer closes the file, and the number of a closed file is given to the next one
    opened: one lock keeps the two apart, and a closed file is an error.

    On Windows one ``open`` asks twice, first whether the number is a console, and closes only
    the one it gets last: a descriptor handed out is handed out again while it is open on this
    file, so none is left behind, and the second question is answered also when the file was
    closed in between."""

    def __init__(self, fh):
        self._fh = fh
        self._file = os.fstat(fh.fileno())
        self._fd = None
        self._lock = threading.Lock()

    def _handed_out(self) -> bool:
        try:
            return self._fd is not None and os.path.samestat(os.fstat(self._fd), self._file)
        except OSError:                         # `open` closed it
            return False

    def __index__(self) -> int:
        with self._lock:
            if not self._handed_out():
                self._fd = os.dup(self._fh.fileno())    # ValueError when it is closed
            os.lseek(self._fd, 0, os.SEEK_SET)
            return self._fd

    def close(self) -> None:
        with self._lock:
            self._fh.close()


class _OpenFileResponse(FileResponse):
    """`FileResponse` for a file that is already open: its ranges, its headers and its
    streaming, with the size and the date asked of the open file. Closes the file however the
    answer ends.

    NAMED BOUNDARY, the facade: not there. It is one web framework's answer and has one user;
    an application judges and opens with ``vaf.walk_allowed`` and streams that file itself."""

    def __init__(self, fh, *, media_type: str, **kwargs):
        super().__init__(_OpenFile(fh), stat_result=os.fstat(fh.fileno()), media_type=media_type,
                         **kwargs)

    async def __call__(self, scope, receive, send) -> None:
        # A server that offers to send a file by its path would open it by name.
        extensions = {name: value for name, value in (scope.get("extensions") or {}).items()
                      if name != "http.response.pathsend"}
        with closing(self.path):
            await super().__call__({**scope, "extensions": extensions}, receive, send)

    @asynccontextmanager
    async def _open_file(self):
        """The step where Starlette opens the file. Its own calls ``os.open``, which takes no
        descriptor; an older Starlette has no such step and calls ``open`` on the path. Should
        the step change its name, the answer fails: `_OpenFile` has no name to open."""
        import anyio
        copy = await anyio.open_file(self.path, mode="rb")
        try:
            yield copy, self.stat_result
        finally:
            with anyio.CancelScope(shield=True):    # a cancelled answer closes it as well
                await copy.aclose()


@router.get("/api/file")
async def get_file(request: Request, path: str = Query(..., description="Absolute path to local file")):
    """Serve a local file by path: for an admin under the four served roots (documents,
    downloads, data dir, VAF output dir), for any other account only where its own file tools
    may read.

    FOUR roots, not three - the output dir is easy to miss. The list matters beyond this
    endpoint: `document_editor` carries no access check of its own precisely because the
    decision lives here, so anything added to it becomes reachable by a tool that never looks
    at a path. The decision itself is `_allowed_file_path`, shared with every file route, and
    what is sent is the file `_open_allowed_file` opened, its revision header included.
    Pinned in tests/test_api_file_allowed_roots.py. Used by Web UI."""
    import mimetypes
    target = _allowed_file_path(path, request)
    mime_type, _ = mimetypes.guess_type(str(target))

    def _answer():
        fh = _open_allowed_file(target, request)
        # no-cache: with a date and no rule a browser answers the next request for the path from
        # its own cache, and shows a file that changed since as it was, with its old revision.
        return _OpenFileResponse(fh, media_type=mime_type or "application/octet-stream",
                                 filename=target.name,
                                 headers={**_editor_headers(fh), "Cache-Control": "no-cache"})

    # The revision is a hash of up to 20 MB: in a worker thread, not on the event loop.
    return await asyncio.to_thread(_answer)


@router.post("/api/image/describe")
async def describe_image(request: Request):
    """One-time vision description of a chat image (for the Image Viewer + agent context).

    Cached per (session, path) in runtime_state so it is generated once; reuses a
    chat-uploaded image's existing base_description when present. Same per-account decision
    as /api/file (`_allowed_file_path`), limited to files under VAF_Projects; the picture is
    read for the caller's account (`vision_infer.load_image`, up to 25 MB).
    """
    from pathlib import Path as _Path
    from vaf.core.platform import Platform
    try:
        body = await request.json()
    except Exception:
        body = {}
    session_id = str((body or {}).get("sessionId") or "").strip()
    path = str((body or {}).get("path") or "").strip()
    if not session_id or not path:
        raise HTTPException(status_code=400, detail="sessionId and path required")
    # Whoever may read the file through the file routes (_allowed_file_path), and only a file of
    # a per-account project folder: the description is a chat image's, never an arbitrary file.
    target = _allowed_file_path(path, request)
    _projects_root = (Platform.documents_dir() / "VAF_Projects").resolve()
    if not target.is_relative_to(_projects_root):
        raise HTTPException(status_code=403, detail="Access denied")

    from vaf.core.session import SessionManager
    sm = SessionManager()
    try:
        sess = sm.load(session_id)
    except Exception:
        sess = None
    # User isolation: never read or write another user's session. The one ownership rule
    # (`session_access_allowed`, the rule _resolve_session_workspace and the WS gate ask)
    # judges the session loaded here: a session with NO recorded scope is ADMIN-ONLY (a
    # session without an owner belongs to the local admin). Fail closed if unverifiable.
    if sess is not None:
        try:
            from vaf.api.config_routes import get_current_user_or_local_admin
            from vaf.core.session import session_access_allowed
            _uinfo = get_current_user_or_local_admin(request) or {}
            _uscope = _uinfo.get("user_scope_id")
            _urole = str(_uinfo.get("role") or "").lower()
            if not session_access_allowed(sm, session_id, user_scope_id=_uscope,
                                          is_admin=is_admin_identity(_urole, _uscope),
                                          loaded=sess)[0]:
                raise HTTPException(status_code=403, detail="Session does not belong to this user")
        except HTTPException:
            raise
        except Exception:
            sess = None  # fail closed: don't touch a session we couldn't verify
    _key = str(target.resolve())
    desc = ""
    # 1. Already cached for this session.
    if sess is not None:
        desc = ((getattr(sess, "runtime_state", None) or {}).get("image_descriptions") or {}).get(_key) or ""
    # 2. Reuse a chat-uploaded image's persisted base_description (match by path).
    if not desc and sess is not None:
        for _m in getattr(sess, "messages", None) or []:
            for _img in ((getattr(_m, "metadata", None) or {}).get("images") or []):
                if isinstance(_img, dict) and _img.get("path") and _img.get("base_description"):
                    try:
                        if _Path(_img["path"]).resolve() == target.resolve():
                            desc = _img["base_description"]
                            break
                    except Exception:
                        pass
            if desc:
                break
    # 3. Generate once via the vision backend, then cache.
    if not desc:
        try:
            import asyncio as _asyncio
            import mimetypes as _mt
            from vaf.api.config_routes import get_current_user_or_local_admin
            from vaf.core.vision_infer import describe_image_cached
            _who = get_current_user_or_local_admin(request)
            _mime = _mt.guess_type(str(target))[0] or "image/png"
            # Offload the blocking vision call so the async event loop stays responsive.
            # describe_image_cached shares a process-wide cache with the chat-upload base
            # description, so the same image is never described/billed twice (incl. the race
            # where the viewer is opened mid-turn).
            desc = (await _asyncio.to_thread(
                describe_image_cached,
                {"path": str(target), "mime_type": _mime, "name": target.name},
                user_scope_id=_who["user_scope_id"], user_role=_who["role"],
            )) or ""
            if desc and sess is not None:
                if not getattr(sess, "runtime_state", None):
                    sess.runtime_state = {}
                sess.runtime_state.setdefault("image_descriptions", {})[_key] = desc
                sm.save(sess, sync_state=False)
        except Exception as _de:
            log("WebServer", f"describe_image failed: {_de}")
    return {"name": target.name, "description": desc}


def _may_have_file(target: Path, request: Request, mode: str,
                   inside=Path.is_relative_to) -> bool:
    """Rules 1 and 2 of `_allowed_file_path` for a real path. ``inside`` is how it is compared
    with the served roots."""
    from vaf import jail_allows
    from vaf.api.user_routes import caller_is_admin
    from vaf.core.platform import Platform
    if not any(inside(target, root) for root in Platform.served_file_roots()):
        return False
    if caller_is_admin(request):
        return True
    user = getattr(request.state, "user", None) or {}
    scope = str(user.get("user_scope_id") or "")
    return bool(scope) and jail_allows(target, user_scope_id=scope, user_role=user.get("role"),
                                       mode=mode)


def _open_allowed_file(target: Path, request: Request, *, mode: str = "read"):
    """The file at ``target``, as `_allowed_file_path` answered it, judged by the same rule and
    opened as the file that was judged (`JudgedWalk`), binary. A route gives this file to its
    reader or to the browser and takes nothing but the name from ``target``. The caller closes
    it. 404 when there is no such file, or not the judged one; any other ``OSError`` as it is.
    Blocking.

    The served roots are compared by the folders themselves (`path_in_folder`), because the
    judge is asked about the path as the kernel spells it."""
    from vaf.core.session import path_in_folder
    try:
        entry = JudgedWalk(target, lambda path: "" if _may_have_file(
            Path(path), request, mode, path_in_folder) else "Access denied").start()
        if entry.is_file:
            return entry.open()
    except (PathEscape, FileNotFoundError):
        pass
    raise HTTPException(status_code=404, detail="File not found")


def _allowed_file_path(path_str: str, request: Request, *, mode: str = "read",
                       must_exist: bool = True):
    """The one decision for a local file a route reads or writes for the caller: the five
    read routes (``/api/file``, ``/as-pdf``, ``/as-html``, ``/docx-model``, ``/xlsx-model``), the image description
    and the four save routes. Returns the resolved Path or raises HTTPException. A route opens
    the file with `_open_allowed_file`, never by this path.

    1. Under one of the served roots (``Platform.served_file_roots``), for everyone.
    2. An admin stops there. Any other account is held to its own file jail, the rule its agent
       tools obey (``vaf.jail_allows``, ``mode`` "read" or "write"): its project tree, the shared
       folders of its rooms and, for reading, its visible skills. Never the owner's Documents,
       Downloads or the data directory, which holds every account's stores and, under
       ``custom_tools/``, code that is loaded as tools. The identity is read as it was
       authenticated (``caller_is_admin``): an account whose token carries no scope is refused,
       where the shared helper would fill in the local admin's scope and make it an admin.
    3. Only then does the disk count. Answering "not found" before "refused" told any account
       which files exist anywhere under the roots.

    A save route passes ``must_exist=False``: it asks before it creates. With ``mode="write"``
    the answer is the REAL path the file is written at (`path_jail.place_for_write`), judged once
    more as that text; `write_if_revision` compares the folder it opens with it. Below
    ``VAF_Projects`` the folder the caller named must be that folder, for an admin too: a link in
    the place of an account's or a chat's folder answers 409 (`_WORKSPACE_IS_A_LINK`), and
    nothing is written behind it.

    0. Before anything touches the disk: a network share or a device path is refused while it
       is still text (``is_remote_path``). On Windows resolving ``\\\\host\\share`` already
       opens an SMB connection to that host with the account's NTLM login attempt, so the root
       check below would come too late. Before that, a path longer than any file system opens
       is refused with 400 (``is_overlong_path``): resolving it and comparing it with the roots
       cost time that grows with the square of its length, on the event loop of an inline
       route, and an admin never reaches ``jail_allows``, which asks the same question."""
    from vaf import is_overlong_path, is_remote_path
    from vaf.core.platform import Platform
    if is_overlong_path(path_str):
        raise HTTPException(status_code=400, detail="Invalid path")
    if is_remote_path(path_str):
        raise HTTPException(status_code=403, detail="Access denied")
    try:
        target = Platform.normalize_path(path_str)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid path")
    if not _may_have_file(target, request, mode):
        raise HTTPException(status_code=403, detail="Access denied")
    if must_exist:
        # A path the OS cannot even look at (a name over 255 characters, no permission on a
        # folder above it) is not a file to serve; its OSError quotes the absolute path.
        try:
            is_file = target.is_file()
        except OSError:
            is_file = False
        if not is_file:
            raise HTTPException(status_code=404, detail="File not found")
    if mode == "write":
        from vaf.core.session import path_in_folder
        target = _place_of_a_save(path_str, target)
        if not _may_have_file(target, request, mode, path_in_folder):
            raise HTTPException(status_code=403, detail="Access denied")
    return target


def _place_of_a_save(spelled: str, target: Path) -> Path:
    """The REAL path of ``target``, the judged path that ``spelled`` leads to; the last part of
    `_allowed_file_path` for a write, which asks its rule about the answer again."""
    from vaf.core.platform import Platform
    from vaf.core.session import path_in_folder
    try:
        folder, name = place_for_write(target)
        named = os.path.abspath(os.path.expanduser(spelled))
        if (path_in_folder(named, Platform.documents_dir() / "VAF_Projects")
                and place_for_write(named)[0] != folder):
            # The folder is right, so it is the name that leads to another one.
            raise HTTPException(status_code=409, detail=(
                _FILE_IS_A_LINK if os.path.islink(named) else _WORKSPACE_IS_A_LINK))
    except WriteRefused:
        raise HTTPException(status_code=409, detail=_WORKSPACE_IS_A_LINK)
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Failed to save file: {describe_error(e)}")
    return Path(folder, name)


def _request_scope(request) -> Optional[str]:
    """The authenticated person's scope, the key a shared resource's queue is fair by; None
    for a request that carries none (the local admin's bucket)."""
    user = getattr(getattr(request, "state", None), "user", None) or {}
    return str(user.get("user_scope_id") or "") or None


def _escape_html(s: str) -> str:
    import html
    return html.escape(s, quote=True)


# The document preview's queue in front of Gotenberg. Measured on a 16-core machine: one
# 1-page DOCX converts in 0.21 s, three at once finish at 0.20 / 0.39 / 0.59 s, so the
# container already converts one at a time (one LibreOffice), first come first served:
# one slot loses nothing and gives the waiting person a place.
GOTENBERG_SLOTS = 1
# The speech values, for the same many-tabs reason: one account's sockets fill its share,
# never the whole line.
GOTENBERG_MAX_WAITING = 12
GOTENBERG_MAX_WAITING_PER_KEY = 3
# A person is watching the viewer, and the fallback (the simpler layout) is instant.
GOTENBERG_WAIT_S = 15.0
# At 0.2 s per conversion a place shown sooner would flash before nearly every preview.
PREVIEW_WAIT_GRACE_S = 0.5


def _preview_still_waiting(state: dict) -> bool:
    """`still_waiting` of one file's preview: False once the queue refused it, so a place
    held back in its grace is not shown after the busy notice."""
    return not state.get("busy")


def _gotenberg_queue():
    """The ONE registration of the preview queue: every call passes the same numbers."""
    from vaf import resource_queue
    return resource_queue("gotenberg", slots=GOTENBERG_SLOTS,
                          max_waiting=GOTENBERG_MAX_WAITING,
                          max_waiting_per_key=GOTENBERG_MAX_WAITING_PER_KEY)


def _office_to_pdf_via_gotenberg(file_path: str, filename: str, *, user_key=None,
                                 on_wait=None, deadline_s: Optional[float] = None
                                 ) -> bytes | None:
    """
    Convert Office docs (DOCX, XLSX, PPTX, ODT, ODS, ODP) to PDF via Gotenberg Docker service.
    Returns PDF bytes or None if unavailable. Gotenberg uses LibreOffice under the hood; MIT license.

    The conversion waits its turn in the `gotenberg` fair queue under `user_key` (the
    uploader's scope), at most `deadline_s` (default GOTENBERG_WAIT_S); `on_wait` hears the
    place. A refusal raises QueueBusy to the caller, which shows the simpler layout instead
    of starting a second converter; every other failure still answers None.
    """
    url = (Config.get("document_conversion_docker_url") or "").strip().rstrip("/")
    if not url:
        return None
    with _gotenberg_queue().slot(
            user_key, deadline_s=GOTENBERG_WAIT_S if deadline_s is None else deadline_s,
            on_wait=on_wait):
        try:
            import requests
            api_url = f"{url}/forms/libreoffice/convert"
            with open(file_path, "rb") as f:
                files = {"files": (filename, f, "application/octet-stream")}
                r = requests.post(api_url, files=files, timeout=60)
            if r.status_code == 200 and r.headers.get("content-type", "").lower().startswith("application/pdf"):
                return r.content
        except Exception as e:
            log("WebServer", f"Gotenberg conversion failed for {filename}: {e}")
    return None


# The document preview's fallback: at most this much of an upload goes to a local
# LibreOffice, and at most this much PDF comes back.
_PREVIEW_DOCX_MAX_BYTES = 100 * 1024 * 1024
_PREVIEW_PDF_MAX_BYTES = 200 * 1024 * 1024


def _docx_to_pdf_via_libreoffice(docx_path: str) -> bytes | None:
    """The document preview's fallback when the document service is down: a LibreOffice
    installed on this computer converts the DOCX to PDF. PDF bytes, or None when there is
    none or it fails. It runs through the framework's one contained runner
    (`workbook_recalc.run_soffice`): a fresh profile and the temporary files in a private
    folder, the environment allowlist, a session of its own ended whole on the timeout
    (a kill-on-close job on Windows). It shares the recalculation's turns (`soffice_slot`,
    two LibreOffice children per process): with a fresh profile each conversion is a whole
    LibreOffice (385 to 457 MB measured), so with the document service down parallel
    uploads would otherwise start one each; without a turn within 10 s the preview falls
    back as without LibreOffice. That fallback is silent, as any failure here was before:
    the document still shows, in the simpler layout, and only the queue refusing a turn
    (`document_preview_busy`) has a notice of its own."""
    from vaf.core.workbook_recalc import find_soffice, run_soffice, soffice_slot
    soffice = find_soffice()
    if not soffice:
        return None
    try:
        from vaf.core.office_package import read_at_most
        with open(docx_path, "rb") as fh:
            data = read_at_most(fh, _PREVIEW_DOCX_MAX_BYTES)
    except OSError:
        return None
    if len(data) > _PREVIEW_DOCX_MAX_BYTES:
        return None
    with soffice_slot() as turn:
        if not turn:
            return None
        pdf, _why = run_soffice([soffice], data, convert_to="pdf", suffix=".docx",
                                timeout_s=60, max_bytes=_PREVIEW_PDF_MAX_BYTES)
    return pdf or None


def _office_pdf(path: str, filename: str, suffix: str, *, user_key, on_wait=None) -> bytes | None:
    """The PDF made of an Office file that passed `_preview_refusal`, or None: the document
    service, and for a .docx a LibreOffice on this computer when the service gave none. A busy
    queue is raised (QueueBusy) and starts no second converter: avoiding one on the same
    processor is what the queue is for. Blocking."""
    pdf = _office_to_pdf_via_gotenberg(path, filename, user_key=user_key, on_wait=on_wait)
    if not pdf and suffix == ".docx":
        pdf = _docx_to_pdf_via_libreoffice(path)
    return pdf or None


# What an Office file is read as by the conversions, by suffix.
_DOCUMENT_KINDS = {".docx": "word", ".pptx": "powerpoint"}


def _document_html(target, queue_key=None) -> str:
    """The simple layout of a .docx or .pptx, for the viewer. Blocking (a worker process reads
    the file, after its turn in the queue): call it in a worker thread."""
    from vaf.core.office_convert import convert
    return convert(target, _DOCUMENT_KINDS[Path(target).suffix.lower()], want="html",
                   queue_key=queue_key).data.decode("utf-8")


# What an attachment's text fallback shows of a workbook (`_xlsx_to_html`). A workbook is
# edited in the grid editor, cell by cell, and saved through `edit_workbook`
# (`save_file_as_xlsx`), which keeps everything else of the file.
XLSX_MAX_SHEETS, XLSX_MAX_ROWS, XLSX_MAX_COLS = 10, 500, 30


def _xlsx_to_html(target, queue_key=None) -> str:
    """The workbook's values as HTML tables. Blocking (the worker reads the file): call it
    in a worker thread. ``queue_key`` is the person the load waits for."""
    from vaf import open_workbook
    wb = open_workbook(target, mode="stream", queue_key=queue_key)
    parts = []
    try:
        for sheet_name in wb.sheetnames[:XLSX_MAX_SHEETS]:
            sheet = wb[sheet_name]
            parts.append(f"<h2>Sheet: {_escape_html(sheet_name)}</h2>")
            parts.append("<table border=\"1\" cellpadding=\"4\" cellspacing=\"0\">")
            max_row = min(sheet.max_row, XLSX_MAX_ROWS)
            max_col = min(sheet.max_column, XLSX_MAX_COLS)
            for row in sheet.iter_rows(min_row=1, max_row=max_row, max_col=max_col,
                                       values_only=True):
                parts.append("<tr>")
                for cell in row:
                    val = "" if cell is None else str(cell)
                    parts.append(f"<td>{_escape_html(val)}</td>")
                parts.append("</tr>")
            parts.append("</table>")
    finally:
        wb.close()
    return "".join(parts) if parts else "<p></p>"


# What a preview is converted from, by suffix, and the name a refusal gives it.
_PREVIEW_KINDS = {".docx": "Word", ".pptx": "PowerPoint", ".xlsx": "Excel",
                  ".odt": "OpenDocument", ".ods": "OpenDocument", ".odp": "OpenDocument"}


def _preview_refusal(path, suffix: str) -> str:
    """Why an uploaded Office file is not converted for its preview, "" when it is: the
    package checks the readers run (`checked_office_bytes`), before a converter unpacks the
    file. A workbook is held to the workbook reader's own unpacked size. A file that cannot be
    read here is not converted either. Blocking."""
    from vaf import OfficeFileUnreadable
    from vaf.core.office_package import (OFFICE_MAX_MARKUP, OFFICE_MAX_UNPACKED_BYTES,
                                         XLSX_MAX_UNPACKED_BYTES, checked_office_bytes)
    try:
        checked_office_bytes(
            path, _PREVIEW_KINDS[suffix],
            max_unpacked_bytes=(XLSX_MAX_UNPACKED_BYTES if suffix == ".xlsx"
                                else OFFICE_MAX_UNPACKED_BYTES),
            max_markup=OFFICE_MAX_MARKUP if suffix in (".docx", ".pptx") else None)
    except OfficeFileUnreadable as e:
        return str(e)
    except OSError as e:
        return describe_error(e)
    return ""


def _preview_html(body: str) -> str:
    """The page the viewer shows of an Office attachment that has no PDF."""
    return ("<!DOCTYPE html><html><head><meta charset=\"utf-8\"/>"
            "<style>body{font-family:system-ui,sans-serif;padding:1.5rem;max-width:80ch;}"
            "table{border-collapse:collapse;}td,th{border:1px solid #ccc;padding:6px;}</style>"
            "</head><body>" + body + "</body></html>")


def _reader_unavailable() -> tuple:
    """The two failures that say nothing about a file: a busy reader queue and a worker
    that cannot start (or answered out of protocol). Imported on use: both modules load
    nothing heavy, and a route that never opens an Office file need not import them."""
    from vaf import QueueBusy
    from vaf import ReaderUnavailable
    return (QueueBusy, ReaderUnavailable)


# What the editor's routes answer when the reader is busy or cannot start: a 503 whose detail
# carries a code, so the editor words it in the person's language by the code, never by the
# status alone (a missing extra is a 503 too, with its own sentence). The two load routes of
# the document editors answer the sentence alone: their detail is a string in every case, and
# the editors show it as it is.
READER_BUSY_DETAIL = "The document reader is busy right now; try again in a moment."
READER_UNAVAILABLE_DETAIL = ("The document reader could not start here; restart VAF, or ask an "
                             "administrator.")


def _reader_unavailable_detail(error) -> dict:
    """The 503 detail for a busy queue (``reader_busy``) or a reader that cannot start or
    answered out of protocol (``reader_unavailable``)."""
    from vaf import QueueBusy
    if isinstance(error, QueueBusy):
        return {"code": "reader_busy", "message": READER_BUSY_DETAIL}
    return {"code": "reader_unavailable", "message": READER_UNAVAILABLE_DETAIL}


def _office_loss_report(target, queue_key=None) -> list:
    """What saving this deck from the editor would LOSE, as reason codes; [] when nothing.
    The editor shows a deck as HTML and writes back only what it shows, so a deck with
    anything but plain text boxes would be overwritten with less than it had. Such a file is
    never overwritten: the save goes to ONE copy (`file_revision.edit_copy_path`). A file that
    cannot be read counts as lossy - the safe answer. What the editor wrote itself has no
    reasons, so the copy is saved in place from then on. A workbook and a Word document are
    not asked here: their save edits the file that was opened, says what it loses itself
    (`WorkbookEdit.lost`, `office_convert.save_word`) and passes it as ``lossy`` to
    `_save_editor_file`.

    A busy reader and one that cannot start are raised (`_reader_unavailable`), never
    answered as "cannot be read": they say nothing about the file, and a save in place would
    become a copy because of a busy moment. Blocking."""
    from vaf.core.office_convert import UNREADABLE, convert
    if target.suffix.lower() != ".pptx":
        return []
    try:
        return list(convert(target, "powerpoint", want=None, losses=True,
                            queue_key=queue_key).losses)
    except _reader_unavailable():
        raise
    except Exception:
        return [UNREADABLE]


# The editor's view of a file it opened: the revision its save must name, what a save would
# lose, and the edit copy a lossy file already has. Headers, because the body is the file
# (or its HTML, or its model) itself; the Next proxy forwards them same-origin.
REVISION_HEADER = "X-VAF-Revision"
LOSS_HEADER = "X-VAF-Loss"
EDIT_COPY_HEADER = "X-VAF-Edit-Copy"
_REVISION_MAX_BYTES = 20 * 1024 * 1024


def _revision_of_open(fh) -> str:
    """`file_revision.revision_of` for an open file."""
    from vaf.core.file_revision import digest_of_handle
    fh.seek(0)
    return digest_of_handle(fh)[0]


def _editor_headers(fh) -> dict:
    """The revision of the open file its content is then read from. Revision first, content
    after: if the file is written to in between, the editor holds newer content than its
    revision, and its save is refused rather than overwriting anything."""
    try:
        if os.fstat(fh.fileno()).st_size <= _REVISION_MAX_BYTES:
            return {REVISION_HEADER: _revision_of_open(fh)}
    except OSError:
        pass
    return {}


def _load_document(target, request: Request, want: str) -> tuple:
    """What the document editors open: the headers (`_editor_headers`, and what saving a deck
    would lose with the copy a lossy one already has) and the converted bytes, from one request
    to the reader. Blocking."""
    from urllib.parse import quote

    from vaf.core.file_revision import edit_copy_path
    from vaf.core.office_convert import convert
    with _open_allowed_file(target, request) as fh:
        headers = _editor_headers(fh)
        kind = _DOCUMENT_KINDS[target.suffix.lower()]
        document = convert(fh, kind, want=want, losses=kind == "powerpoint",
                           title=target.stem, model_path=str(target),
                           queue_key=_request_scope(request))
    if document.losses:
        headers[LOSS_HEADER] = json.dumps(list(document.losses))
        copy = edit_copy_path(target)
        if copy.exists():
            headers[EDIT_COPY_HEADER] = quote(str(copy))
    return headers, document.data


@router.get("/api/file/as-pdf", response_class=Response, responses={200: {
    "description": "The pages as PDF",
    "content": {"application/pdf": {"schema": dict(type="string", format="binary")}}}})
async def get_file_as_pdf(request: Request, path: str = Query(..., description="Path to a .docx, .pptx, .xlsx, .odt, .ods or .odp to convert to PDF")):
    """The pages of an Office file as PDF, for an interface that shows an attachment of a chat
    opened again: the PDF made for the first view is not kept, and is made again here. Nothing
    is stored. The conversion waits its turn like an upload's, under the caller's scope.

    503 with a ``code`` when that says nothing about the file: ``preview_busy`` (try again) or
    ``preview_unavailable`` (no converter gave a PDF)."""
    target = _allowed_file_path(path, request)
    suffix = target.suffix.lower()
    if suffix not in _PREVIEW_KINDS:
        raise HTTPException(status_code=400, detail="Only Office files can be converted to PDF here")
    from vaf import QueueBusy
    try:
        pdf = await asyncio.to_thread(_pdf_of_file, target, suffix, request)
    except QueueBusy:
        raise HTTPException(status_code=503, detail={
            "code": "preview_busy",
            "message": "The document converter is busy right now; try again in a moment."})
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Failed to convert to PDF: {describe_error(e)}")
    if pdf is None:
        raise HTTPException(status_code=503, detail={
            "code": "preview_unavailable",
            "message": "The document converter gave no result; open Update and Repair, or run "
                       "vaf repair."})
    from urllib.parse import quote
    return Response(pdf, media_type="application/pdf", headers={
        "Content-Disposition": f"attachment; filename*=utf-8''{quote(target.stem + '.pdf')}",
        "Cache-Control": "no-store"})


def _attachment_page_queue():
    """The turns of `_pdf_of_file`, with the numbers of the converter's queue. One of its own:
    the conversion inside a turn waits in `gotenberg`, and a thread may not hold two of one."""
    from vaf import resource_queue
    return resource_queue("attachment-page", slots=GOTENBERG_SLOTS,
                          max_waiting=GOTENBERG_MAX_WAITING,
                          max_waiting_per_key=GOTENBERG_MAX_WAITING_PER_KEY)


def _pdf_of_file(target: Path, suffix: str, request: Request) -> bytes | None:
    """The PDF of the Office file at ``target``, made from the file that was judged: the
    converters open what they are given by name, so they get a private copy. Blocking.

    The person's turn comes before the file is opened, and a request without one is refused
    (QueueBusy) having cost nothing: up to 100 MB are read and copied here, and the package is
    checked in this process."""
    key = _request_scope(request)
    with _attachment_page_queue().slot(key, deadline_s=GOTENBERG_WAIT_S):
        return _pdf_of_file_now(target, suffix, request, key)


def _pdf_of_file_now(target: Path, suffix: str, request: Request, key) -> bytes | None:
    import tempfile

    from vaf.core.office_package import read_at_most
    with _open_allowed_file(target, request) as fh:
        data = read_at_most(fh, _MAX_ATTACH_BYTES)
    if len(data) > _MAX_ATTACH_BYTES:
        raise HTTPException(status_code=413, detail=(
            f"Too large to show here (over {_MAX_ATTACH_BYTES // (1024 * 1024)} MB)"))
    copy = tempfile.NamedTemporaryFile(prefix="vaf_", suffix=suffix, delete=False)
    try:
        with copy:
            copy.write(data)
        refusal = _preview_refusal(copy.name, suffix)
        if refusal:
            raise HTTPException(status_code=422, detail=refusal)
        return _office_pdf(copy.name, target.name, suffix, user_key=key)
    finally:
        try:
            os.unlink(copy.name)
        except OSError:
            pass


@router.get("/api/file/as-html")
async def get_file_as_html(request: Request, path: str = Query(..., description="Path to .docx or .pptx to convert to HTML for editing")):
    """Convert Word (.docx) or PowerPoint (.pptx) to HTML so the Document Editor can display
    and edit it. A workbook opens in the grid editor (`/api/file/xlsx-model`), which saves
    cell edits into the file instead of rebuilding it from a table."""
    target = _allowed_file_path(path, request)
    suf = target.suffix.lower()
    if suf not in (".docx", ".pptx"):
        raise HTTPException(status_code=400, detail="Only .docx and .pptx can be converted to HTML here")

    try:
        # In a worker thread: the wait for the reader and the conversion are seconds for a
        # large file, in which every other request keeps being answered.
        headers, body = await asyncio.to_thread(_load_document, target, request, "html")
        html = (b"<!DOCTYPE html><html><head><meta charset=\"utf-8\"/></head><body>" + body
                + b"</body></html>")
        from fastapi.responses import HTMLResponse
        return HTMLResponse(html, headers=headers)
    except HTTPException:
        raise
    except _reader_unavailable() as e:
        # Nothing about the file: the reader is busy or cannot start.
        raise HTTPException(status_code=503, detail=_reader_unavailable_detail(e)["message"])
    except ImportError as e:
        raise HTTPException(status_code=503, detail=f"Support not installed: {e}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to convert to HTML: {describe_error(e)}")


@router.get("/api/file/docx-model")
async def get_file_as_docx_model(request: Request, path: str = Query(..., description="Path to .docx to convert to VAF's native DOCX model")):
    """Convert a DOCX file into the native editor model."""
    target = _allowed_file_path(path, request)
    if target.suffix.lower() != ".docx":
        raise HTTPException(status_code=400, detail="Only .docx files are supported")
    try:
        from fastapi.responses import Response

        headers, model = await asyncio.to_thread(_load_document, target, request, "model")
        # The JSON the reader wrote, sent as it is: parsed here, a document's pictures would
        # be in this process's memory a second time.
        return Response(model, media_type="application/json", headers=headers)
    except HTTPException:
        raise
    except _reader_unavailable() as e:
        raise HTTPException(status_code=503, detail=_reader_unavailable_detail(e)["message"])
    except ImportError as e:
        raise HTTPException(status_code=503, detail=f"DOCX support not installed: {e}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to convert docx to native model: {describe_error(e)}")


# The spreadsheet viewer's page: the server's numbers, not the client's. 250 rows, because the
# browser draws a page as one table: a dense page of 500 x 100 (50,000 cells, 8.2 MB of JSON)
# took 2.2 to 2.5 s to draw after it arrived, measured in a production build in headless
# Chromium on four cores at the lowest priority, over the 2 s a page may take; 250 x 100
# took 1.4 to 1.7 s, a 3,000-cell page 0.2 s and the 59-row cash book 0.09 s. It stays
# inside the model's WINDOW_MAX_CELLS (50,000), so a page is never clipped by the cell cap,
# and first_col is always 1, so frozen columns are always inside it. Columns past CV are not
# shown (named boundary in docs/documents/EXCEL_WORKBOOK.md, "The viewer in the web UI").
XLSX_VIEW_ROWS = 250
XLSX_VIEW_COLS = 100
XLSX_PAGE_ROWS_HEADER = "X-VAF-Page-Rows"

# A UI language as the viewer sends it ("de", "de-DE"); anything else is refused by the
# query's validation instead of reaching the formatter's own fallback.
_XLSX_VIEW_LOCALE = r"^[A-Za-z]{2,3}([-_][A-Za-z0-9]{2,8})?$"


def _xlsx_view_refusal(status: int, code: str, message: str) -> HTTPException:
    """One refusal of the viewer's route: a code the viewer words in the reader's language,
    and English words for any other caller."""
    return HTTPException(status_code=status, detail={"code": code, "message": message})


@router.get("/api/file/xlsx-model")
async def get_file_xlsx_model(
        request: Request,
        path: str = Query(..., description="Path to the .xlsx or .xlsm to show"),
        sheet: Optional[int] = Query(None, ge=0, description="Sheet index from 0; none for the active sheet"),
        first_row: int = Query(1, ge=1, le=1_048_576, description="First row of the page"),
        locale: Optional[str] = Query(None, max_length=16, pattern=_XLSX_VIEW_LOCALE,
                                      description="The reader's language for numbers and dates"),
        calculate: str = Query("on", pattern=r"^(cached|on)$",
                               description="cached: use a calculation already made for this "
                                           "file; on: calculate formulas without a saved value")):
    """The workbook model of one page of one sheet, for the spreadsheet viewer: every sheet,
    the page's cells with their display text in ``locale`` (a locale tag in a number format
    wins), styles, widths, merges and frozen panes. The load waits in the framework's
    ``workbook`` queue under the caller's scope and runs in the workbook worker.

    ``calculate`` is `read_workbook`'s: formulas the file holds without a value (a workbook
    a script wrote) are calculated with LibreOffice once per file revision and account,
    never written into the file; the viewer asks ``cached`` first, so the grid shows at
    once, and ``on`` only when the answer's ``calculation`` is ``pending``."""
    target = _allowed_file_path(path, request)
    if target.suffix.lower() not in (".xlsx", ".xlsm"):
        raise HTTPException(status_code=400, detail="Only .xlsx and .xlsm can be shown here")
    key = _request_scope(request)
    from fastapi.responses import JSONResponse

    from vaf import OfficeFileUnreadable
    from vaf import read_workbook

    def _load():
        with _open_allowed_file(target, request) as fh:
            # Revision first, content after (`_editor_headers`): the grid editor's save names
            # it, and a file changed in between is refused rather than overwritten.
            headers = _editor_headers(fh)
            # The revision stays the file's own while the cells may be calculated: the editor's
            # save names the file it was opened from, never the calculated bytes.
            return headers, read_workbook(fh, sheet=sheet, first_row=first_row,
                                          max_rows=XLSX_VIEW_ROWS, max_cols=XLSX_VIEW_COLS,
                                          locale=locale, queue_key=key,
                                          calculate=calculate).to_dict()

    try:
        revision, model = await asyncio.to_thread(_load)
    except HTTPException:
        raise
    except _reader_unavailable() as e:
        # Nothing about the file: the workbook reader is busy or cannot start.
        raise HTTPException(status_code=503, detail=_reader_unavailable_detail(e))
    except ImportError:
        raise _xlsx_view_refusal(503, "not_installed",
                                 "Excel support is not installed here (vaf[docs]).")
    except OfficeFileUnreadable as e:
        # The reason is the opener's stable code (invalid, xls, encrypted, too_large,
        # too_many_cells); its words name no path.
        raise _xlsx_view_refusal(422, e.reason, describe_error(e))
    except KeyError:
        raise _xlsx_view_refusal(404, "no_sheet", "This workbook has no such sheet.")
    except Exception as e:
        raise _xlsx_view_refusal(500, "error", f"Failed to read the workbook: {describe_error(e)}")
    # The agent can rewrite the file while it is on screen: never served from a cache. The
    # page size goes along, so the viewer's "previous page" keeps no copy of it.
    return JSONResponse(model, headers={**revision, "Cache-Control": "no-store",
                                        XLSX_PAGE_ROWS_HEADER: str(XLSX_VIEW_ROWS)})


class FileSaveRequest(BaseModel):
    """Request body for saving a file.

    ``base_revision`` is the revision the editor loaded (the ``X-VAF-Revision`` header); a
    file no longer at it is not written (409). None means a new file. ``format="html"`` says
    the content is the Document Editor's HTML of a Markdown file, which is converted back;
    anything else is written as it is. ``as_copy`` writes the edit copy instead of the file
    (the conflict banner's "keep mine as a copy")."""
    path: str
    content: str
    base_revision: Optional[str] = None
    format: Optional[str] = None
    as_copy: bool = False


class FileSaveDocxNativeRequest(BaseModel):
    """Request body for saving native DOCX model content back as .docx. ``document`` is the model
    of ``/api/file/docx-model`` with its ``source``, the opened file, sent back as it came."""
    path: str
    document: dict
    base_revision: Optional[str] = None
    as_copy: bool = False


def _strip_html_to_text(html_fragment: str) -> str:
    import re
    import html
    t = re.sub(r"<[^>]+>", " ", html_fragment)
    t = html.unescape(t)
    return " ".join(t.split()).strip()


def _revision_of_judged(path) -> Optional[str]:
    """`file_revision.revision_of` of the path a save was decided on, or the 409 for a folder
    that was replaced meanwhile."""
    from vaf.core.file_revision import revision_of
    try:
        return revision_of(path)
    except PathEscape:
        raise HTTPException(status_code=409, detail=_WORKSPACE_IS_A_LINK)


def _save_editor_file(target, data: bytes, base_revision: Optional[str], request: Request, *,
                      office: bool, as_copy: bool = False, lossy: Optional[bool] = None,
                      refused_for: Optional[dict] = None) -> dict:
    """The one way an editor save reaches the disk.

    - Only while the file is at the revision the editor loaded (`file_revision`): a change
      made meanwhile - by the agent, another tab, another program - is never overwritten
      silently; the answer is 409 with the current revision, and the editor's draft stays.
    - An office file the save would lose content of (`_office_loss_report`) is never
      overwritten: the save goes to ONE copy, `<name> (bearbeitet)<ext>`, and the answer
      names it (`redirected`), so the editor and the agent work on in the copy. A copy that
      already exists is never written over from the original either (409 `copy_exists`):
      the person opens it instead.
    - ``lossy``, when given, is that decision as the caller measured it (a workbook's and a
      Word document's save say themselves what they lose), and the loss report is not asked.
      ``refused_for`` is why, for the detail of a 409 `copy_exists`: nothing was saved then.
    """
    from vaf.core.file_revision import RevisionConflict, edit_copy_path, write_if_revision
    dest, base, redirected = target, base_revision, False
    if lossy is None:
        try:
            # A copy the person asked for is written whatever the save would lose.
            lossy = office and not as_copy and target.exists() and bool(
                _office_loss_report(target, _request_scope(request)))
        except _reader_unavailable() as e:
            # Not judged, so nothing is written, neither in place nor as a copy.
            raise HTTPException(status_code=503, detail=_reader_unavailable_detail(e))
    if as_copy or lossy:
        dest, base, redirected = edit_copy_path(target), None, True
        dest = _allowed_file_path(str(dest), request, mode="write", must_exist=False)
        if dest.exists():
            raise HTTPException(status_code=409, detail={
                "code": "copy_exists", "path": str(dest),
                "current_revision": _revision_of_judged(dest),
                "message": "An edited copy of this file already exists; open it instead.",
                **({} if as_copy else refused_for or {})})
        if lossy and not as_copy and (base_revision or None) != _revision_of_judged(target):
            raise HTTPException(status_code=409, detail={
                "code": "conflict", "path": str(target),
                "current_revision": _revision_of_judged(target),
                "message": "The file changed on disk since it was opened."})
    try:
        revision = write_if_revision(dest, data, base)
    except RevisionConflict as conflict:
        raise HTTPException(status_code=409, detail={
            "code": "conflict", "path": str(dest), "current_revision": conflict.current,
            "message": "The file changed on disk since it was opened."})
    except (PathEscape, WriteRefused):
        raise HTTPException(status_code=409, detail=_WORKSPACE_IS_A_LINK)
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Failed to save file: {describe_error(e)}")
    return {"status": "ok", "path": str(dest), "revision": revision, "redirected": redirected}


@router.post("/api/file/save-docx-native")
async def save_file_as_docx_native(body: FileSaveDocxNativeRequest, request: Request):
    """Save VAF's native DOCX editor model back as a .docx file: the edited places are changed in
    the file the model was opened from (`office_convert.save_word`), which the model carries."""
    target = _allowed_save_path(body.path, ".docx", request)
    return await asyncio.to_thread(_save_native_docx, target, body, request)


def _opened_docx(document: dict) -> bytes:
    """The file a model says it was opened from, taken out of ``document``; empty without one."""
    from vaf.core.office_package import OFFICE_OPEN_MAX_BYTES
    source, revision = document.pop("source", None), document.get("source_revision")
    if not source:
        return b""

    def refusal(code: str, message: str) -> HTTPException:
        return HTTPException(status_code=422, detail={"code": code, "message": message})

    if not isinstance(source, str):
        raise refusal("invalid", "The document's source is not text.")
    if len(source) > (OFFICE_OPEN_MAX_BYTES // 3 + 1) * 4:
        raise refusal("too_large", "The document is too large to save here.")
    try:
        data = base64.b64decode(source, validate=True)
    except ValueError:
        data = None
    if not data or hashlib.sha256(data).hexdigest() != revision:
        raise refusal("invalid", "The document's source is not the file it was opened from.")
    return data


def _edited_docx(target, named, request: Request) -> str:
    """What ``target`` is to the file a model names as its own: ``"opened"``, its edit
    ``"copy"``, or ``""``. The name comes from the request, so it is judged before the disk is
    asked about it."""
    from vaf.core.file_revision import edit_copy_path
    try:
        opened = _allowed_file_path(named if isinstance(named, str) else "", request)
    except HTTPException:
        return ""

    def same(a, b) -> bool:
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))

    return "opened" if same(opened, target) else (
        "copy" if same(edit_copy_path(opened), target) else "")


def _save_native_docx(target, body: FileSaveDocxNativeRequest, request: Request) -> dict:
    """The body of `save_file_as_docx_native`, blocking.

    A file that is there is written in place only by a model with its ``source``: when nothing is
    lost, or when it is the edit copy of the opened file, which still holds everything. Everything
    else goes to the copy: a deleted paragraph with something the editor did not show, a file
    that is not the one the model was opened from, and any model without ``source``, because what
    it does not know of the file it cannot name."""
    from vaf import OfficeFileUnreadable
    document = dict(body.document or {})
    source = _opened_docx(document)
    try:
        from vaf.core.office_convert import save_word
        data, lost = save_word(source, json.dumps(document).encode("utf-8"),
                               queue_key=_request_scope(request))
    except _reader_unavailable() as e:
        raise HTTPException(status_code=503, detail=_reader_unavailable_detail(e))
    except OfficeFileUnreadable as e:
        raise HTTPException(status_code=422, detail={"code": e.reason, "message": describe_error(e)})
    except ImportError as e:
        raise HTTPException(status_code=503, detail=f"DOCX support not installed: {e}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to save native docx: {describe_error(e)}")
    lossy, refused_for = False, {}
    if target.exists() and not body.as_copy:
        edited = _edited_docx(target, document.get("path"), request) if source else ""
        if not edited:
            lost = lost or ("content_left_out",)
            # Undoing a deletion does not help then, so the answer says that it is this.
            refused_for["other_file"] = True
        lossy = edited != "copy" and bool(lost)
        refused_for["lost"] = list(lost)
    result = _save_editor_file(target, data, body.base_revision, request, office=False,
                               as_copy=body.as_copy, lossy=lossy, refused_for=refused_for)
    if lost and result["redirected"]:
        result["lost"] = list(lost)
    return result


def _allowed_save_path(path_str: str, required_suffix, request: Request):
    """Where an office save route may write: the one file decision in write mode, then the
    format the route produces (``required_suffix``: one suffix, or a tuple of them)."""
    target = _allowed_file_path(path_str, request, mode="write", must_exist=False)
    suffixes = (required_suffix,) if isinstance(required_suffix, str) else tuple(required_suffix)
    if target.suffix.lower() not in suffixes:
        raise HTTPException(status_code=400,
                            detail=f"Path must be a {' or '.join(suffixes)} file")
    return target


def _html_body(content: str) -> str:
    import re
    html = content or ""
    body_match = re.search(r"<body[^>]*>(.*?)</body>", html, re.DOTALL | re.IGNORECASE)
    return body_match.group(1) if body_match else html


def _render_pptx(html: str) -> bytes:
    """The editor's HTML as deck bytes: an h2 starts a slide, the text after it is its body."""
    import io
    import re

    from pptx import Presentation
    from pptx.util import Inches, Pt
    prs = Presentation()
    prs.slide_width = Inches(10)
    prs.slide_height = Inches(7.5)
    slide_sections = re.split(r"<h2[^>]*>", html, flags=re.IGNORECASE)
    for i, section in enumerate(slide_sections):
        if i == 0 and not re.search(r"</h2>", section, re.IGNORECASE):
            continue
        parts = re.split(r"</h2>", section, maxsplit=1, flags=re.IGNORECASE)
        title_html = parts[0] if len(parts) > 1 else ""
        body_html = parts[1] if len(parts) > 1 else section
        title = _strip_html_to_text(title_html) or f"Slide {i}"
        body_text = _strip_html_to_text(body_html)
        if not title and not body_text:
            continue
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        tb = slide.shapes.add_textbox(Inches(0.5), Inches(0.5), Inches(9), Inches(0.8))
        p = tb.text_frame.paragraphs[0]
        p.text = title
        p.font.size = Pt(24)
        if body_text:
            tb2 = slide.shapes.add_textbox(Inches(0.5), Inches(1.5), Inches(9), Inches(5.5))
            tb2.text_frame.text = body_text
    if len(prs.slides) == 0:
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        slide.shapes.add_textbox(Inches(0.5), Inches(0.5), Inches(9), Inches(1)).text_frame.text = "Untitled"
    buffer = io.BytesIO()
    prs.save(buffer)
    return buffer.getvalue()


# The grid editor's save. The body is a list of cell edits (one set_values per edited row, at
# most 200), never a workbook: 512 KB holds 200 rows of 100 cells of about 25 characters,
# far past what a person types between two saves, and it is read and counted as raw bytes
# before any JSON is parsed (measured on the decoded body, a request of escapes would pass
# the cap at six times its size).
XLSX_SAVE_MAX_BODY = 512 * 1024
# One grid save per account at a time. Each one is a worker request and a LibreOffice run;
# the worker pool and the calculator's own slots bound them for everyone together, and this
# keeps one account from filling them with saves of its own. A second save while one is
# running is refused at once (429), not queued: the editor keeps its draft and offers to
# save again.
_grid_saves_lock = threading.Lock()
_grid_saves: set = set()


class FileSaveXlsxRequest(BaseModel):
    """The grid editor's save: cell edits as `edit_workbook` operations, against the
    revision they were made on. ``session_id`` is the chat the editor belongs to, where the
    edit of a chat attachment goes (`chat_attachment_workspace`). ``as_copy`` writes the
    edit copy beside the file instead (the conflict banner's "keep mine as a copy")."""
    path: str
    operations: list
    base_revision: Optional[str] = None
    as_copy: bool = False
    session_id: Optional[str] = None


def _xlsx_save_refusal(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


async def _capped_body(request: Request, cap: int) -> bytes:
    """The raw request body, refused (413 ``too_large``) once it passes ``cap`` bytes: by
    its declared length first, then as it streams in, so nothing past the cap is held."""
    refusal = _xlsx_save_refusal(413, "too_large", "The changes are too large to save at once.")
    declared = request.headers.get("content-length") or ""
    if declared.isdigit() and int(declared) > cap:
        raise refusal
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > cap:
            raise refusal
    return bytes(raw)


def _recalc_answer(edit) -> dict:
    """What the grid shows after a save about its formulas: the state, the reason code
    (`vaf.RECALC_REASON_CODES`, worded by the editor in the reader's language), the counts,
    and the formulas that show an error (at most 20, with their cells; the sheet names are
    the file's own data)."""
    recalc = edit.recalc
    errors = [{"sheet": e.sheet, "ref": e.ref, "code": e.code, "written": bool(e.written)}
              for e in recalc.errors[:20]]
    return {"state": recalc.state, "reason_code": recalc.reason_code,
            "formulas": edit.formula_count, "calculated": recalc.calculated,
            "not_calculated": recalc.not_calculated,
            "pending": recalc.pending, "errors": errors,
            "errors_more": recalc.errors_more + max(0, len(recalc.errors) - len(errors))}


@router.post("/api/file/save-xlsx")
async def save_file_as_xlsx(request: Request):
    """Save the grid editor's cell edits into an Excel workbook (.xlsx, .xlsm) through
    `edit_workbook`, so every format, formula, merge and sheet name the edits do not touch
    stays, and the formulas are calculated again.

    In order: the body (at most `XLSX_SAVE_MAX_BODY`, counted before it is parsed), one save
    per account at a time (429), then in a worker thread, so nothing of it holds the event
    loop: the parse, the write decision for the path, the chat (the caller's own); the file
    must exist; unless ``as_copy`` it must still be at ``base_revision`` (409 before any
    worker); one workbook worker request applies the edits, saves and recalculates; the
    revision it read is checked again; a chat attachment is never written, the edit goes to
    the chat's copy (`chat_attachment_workspace`, the agent's tool follows the same rule)
    with a chip in the chat; any other file is written through `_save_editor_file`, to the
    copy beside it when the save would lose something (`WorkbookEdit.lost`). The answer
    carries the new revision, where it was written, and the recalculation (`recalc`); a
    failed or refused recalculation is part of that answer, never a failed save. A refused
    operation answers its `WorkbookOperationError.code`, cell and function name, which the
    editor words in the reader's language."""
    raw = await _capped_body(request, XLSX_SAVE_MAX_BODY)
    scope = _request_scope(request)
    slot = scope or ""
    with _grid_saves_lock:
        if slot in _grid_saves:
            raise _xlsx_save_refusal(429, "save_in_progress",
                                     "Another save of this account is still running.")
        _grid_saves.add(slot)
    # The slot is held until the save itself has ended: a request cancelled while the worker
    # thread runs (the client went away) must not let a second save of the account start
    # beside it. `run` is the thread's state: "waiting", "running", or "abandoned" when the
    # request ended before the thread began, which then does nothing.
    run = {"state": "waiting"}

    def _release() -> None:
        with _grid_saves_lock:
            _grid_saves.discard(slot)

    def _save() -> dict:
        with _grid_saves_lock:
            if run["state"] == "abandoned":
                return {}
            run["state"] = "running"
        try:
            return _grid_save(request, raw, scope)
        finally:
            _release()

    from vaf import OfficeFileUnreadable
    from vaf import WorkbookOperationError
    try:
        return await asyncio.to_thread(_save)
    except HTTPException:
        raise
    except WorkbookOperationError as e:
        raise _xlsx_save_refusal(422, "operation", describe_error(e), index=e.index,
                                 refusal=e.code, cell=e.cell, function=e.name)
    except OfficeFileUnreadable as e:
        raise _xlsx_save_refusal(422, e.reason, describe_error(e))
    except _reader_unavailable() as e:
        # Nothing about the file: the workbook reader is busy or cannot start.
        raise HTTPException(status_code=503, detail=_reader_unavailable_detail(e))
    except ImportError:
        raise _xlsx_save_refusal(503, "not_installed",
                                 "Excel support is not installed here (vaf[docs]).")
    except Exception as e:
        raise _xlsx_save_refusal(500, "error", f"Failed to save the workbook: {describe_error(e)}")
    finally:
        with _grid_saves_lock:
            if run["state"] == "waiting":
                run["state"] = "abandoned"
                _grid_saves.discard(slot)


def _grid_save(request: Request, raw: bytes, scope) -> dict:
    """The body of `save_file_as_xlsx`, blocking: call it in a worker thread."""
    from pydantic import ValidationError

    from vaf.core.file_revision import workspace_copy_path
    from vaf.core.session import (chat_attachment_workspace, is_chat_attachment,
                                  session_access_allowed)
    from vaf import edit_workbook
    try:
        body = FileSaveXlsxRequest.model_validate_json(raw)
    except ValidationError:
        raise _xlsx_save_refusal(422, "invalid_request", "The request is not a grid save.")
    target = _allowed_save_path(body.path, (".xlsx", ".xlsm"), request)
    session_id = (body.session_id or "").strip() or None
    if session_id is not None:
        # The chip of an attachment's copy is written into this chat's record: only the
        # caller's own chat (`session_access_allowed`, the rule every transport asks).
        from vaf.api.user_routes import caller_is_admin
        allowed, _loaded = session_access_allowed(session_mgr, session_id, user_scope_id=scope,
                                                  is_admin=caller_is_admin(request))
        if not allowed:
            raise HTTPException(status_code=403, detail="Session does not belong to this user")
    try:
        if not target.is_file():
            raise HTTPException(status_code=404, detail="File not found")
    except OSError:
        raise HTTPException(status_code=404, detail="File not found")
    base = body.base_revision or None
    conflict = {"code": "conflict", "path": str(target),
                "message": "The file changed on disk since it was opened."}
    dest = None
    if is_chat_attachment(target, user_scope_id=scope):
        try:
            workspace = chat_attachment_workspace(target, session_id, user_scope_id=scope)
        except PathEscape:
            raise HTTPException(status_code=409, detail=_WORKSPACE_IS_A_LINK)
        if workspace is None:
            raise _xlsx_save_refusal(400, "attachment_without_chat",
                                     "An attached workbook is saved from its chat.")
        dest = _allowed_file_path(str(workspace_copy_path(target, workspace)), request,
                                  mode="write", must_exist=False)
        if dest.exists():
            raise HTTPException(status_code=409, detail={
                "code": "copy_exists", "path": str(dest),
                "current_revision": _revision_of_judged(dest),
                "message": "An edited copy of this file already exists; open it instead."})
    # The edits were made against `base`: no worker runs for a file changed since, an
    # attachment included (its copy would carry cells typed against another version). The file
    # is closed again before anything is written: Windows replaces none that is open.
    with _open_allowed_file(target, request, mode="write") as fh:
        if not body.as_copy and base != (current := _revision_of_open(fh)):
            raise HTTPException(status_code=409, detail={**conflict, "current_revision": current})
        edit = edit_workbook(fh, body.operations, readback_chars=0, queue_key=scope)
        if not body.as_copy and edit.source_revision != base:
            # Written to between the check above and the worker's read.
            raise HTTPException(status_code=409, detail={
                **conflict, "current_revision": _revision_of_open(fh)})
    if dest is not None:
        # The attachment itself is never written, whatever the save would lose.
        result = _save_editor_file(dest, edit.data, None, request, office=False, lossy=False)
        result.update(redirected=True, attachment_copy=True, lost=list(edit.lost))
        try:
            from vaf import announce_file
            announce_file(session_id, str(dest), title=dest.name)
        except Exception as e:
            log("WebServer", f"the copy's file chip was not sent: {type(e).__name__}")
    else:
        result = _save_editor_file(target, edit.data, None if body.as_copy else base,
                                   request, office=False, lossy=bool(edit.lost),
                                   as_copy=body.as_copy)
        if edit.lost and result.get("redirected"):
            result["lost"] = list(edit.lost)
    result["recalc"] = _recalc_answer(edit)
    return result


@router.post("/api/file/save-pptx")
async def save_file_as_pptx(body: FileSaveRequest, request: Request):
    """Save editor content (HTML: h2 = slide title, p = body) back to a PowerPoint (.pptx) file."""
    target = _allowed_save_path(body.path, ".pptx", request)
    try:
        data = await asyncio.to_thread(lambda: _render_pptx(_html_body(body.content)))
    except ImportError:
        raise HTTPException(status_code=503, detail="PowerPoint support not installed. Run: pip install python-pptx")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to save pptx: {describe_error(e)}")
    return await asyncio.to_thread(_save_editor_file, target, data, body.base_revision, request,
                                   office=True, as_copy=body.as_copy)


@router.post("/api/file/save")
async def save_file(body: FileSaveRequest, request: Request):
    """Save content to a local file, where `_allowed_file_path` lets the caller write.

    Written as it is, unless the caller SAYS it sends the Document Editor's HTML of a
    Markdown file (`format="html"`), which is converted back to Markdown. The content used to
    be sniffed for tags instead, so a Markdown file that merely contained a `<table>` - saved
    from the Code Viewer as plain text - was rewritten."""
    target = _allowed_file_path(body.path, request, mode="write", must_exist=False)
    content = body.content
    if body.format == "html" and target.suffix.lower() in (".md", ".mdx", ".markdown"):
        import re
        try:
            from markdownify import markdownify as md
            content = re.sub(r"\n{3,}", "\n\n", md(content, heading_style="ATX")).strip() + "\n"
        except Exception:
            pass  # fall back to writing the raw editor content
    return await asyncio.to_thread(_save_editor_file, target, content.encode("utf-8"),
                                   body.base_revision, request, office=False,
                                   as_copy=body.as_copy)


@router.get("/sounds/{filename}")
async def get_sound(filename: str):
    """Serve sound files from vaf/media/sounds for Web UI (e.g. answer-complete notification)."""
    if filename not in ALLOWED_SOUND_FILES:
        raise HTTPException(status_code=404, detail="Sound not found")
    path = SOUNDS_DIR / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Sound not found")
    import mimetypes
    mime_type, _ = mimetypes.guess_type(filename)
    return FileResponse(
        path=str(path),
        media_type=mime_type or "audio/mpeg",
        filename=filename,
    )


@router.get("/api/notifications")
async def get_notifications_api(
    request: Request,
    limit: int = Query(50, ge=1, le=100),
):
    """Return recent notifications for the current user (thinking, automation, channel replies)."""
    try:
        from vaf.api.config_routes import get_current_user_or_local_admin
        from vaf.core.user_notifications import get_notifications
    except ImportError as e:
        raise HTTPException(status_code=500, detail=f"Notifications not available: {e}")
    user = get_current_user_or_local_admin(request)
    user_scope_id = user.get("user_scope_id")
    notifications = get_notifications(user_scope_id, limit=limit)
    return {"notifications": notifications}


@router.get("/api/workflows/{wf_id}")
async def get_workflow_details(wf_id: str):
    """Get workflow definition and steps."""
    try:
        from vaf.workflows.templates import WORKFLOW_TEMPLATES
        
        # Try to find by ID first
        wf = WORKFLOW_TEMPLATES.get(wf_id)
        
        # If not found, try by name (fallback)
        if not wf:
            for w in WORKFLOW_TEMPLATES.values():
                if w.get("name") == wf_id:
                    wf = w
                    break
        
        if wf:
            # Format steps for visualization
            steps = []
            for idx, step in enumerate(wf.get("steps", [])):
                # Create a pseudo-code representation of the step
                import json
                step_code = json.dumps(step, indent=2)
                steps.append({
                    "id": str(idx),
                    "name": step.get("description", f"Step {idx+1}"),
                    "type": step.get("tool", "unknown"),
                    "code": step_code
                })
                
            return {
                "id": wf_id,
                "name": wf.get("name"),
                "description": wf.get("description"),
                "triggers": wf.get("triggers", []),
                "steps": steps,
            }
        return {"error": "Workflow not found"}
    except Exception as e:
        return {"error": describe_error(e)}

# Auth cookie name (must match auth_routes) so WebSocket can read JWT when frontend doesn't pass ?token=
VAF_TOKEN_COOKIE = "vaf_token"




def _ws_client_ip(websocket) -> str:
    """Real client address for a WS handshake.

    X-Forwarded-For is honoured only when the immediate peer is loopback (i.e. the handshake was
    relayed by the integrated HTTPS proxy, which rebuilds the relayed headers itself). A direct
    non-loopback client therefore cannot forge a loopback identity to skip the network-mode token
    check, the 2FA gate or the local-admin fallback further down.
    """
    return connection_client_ip(websocket)


# Room invitations are built on threads of their own: choosing the host a peer dials may
# look names up for up to 2 s, and on the loop's default executor a member who opened many
# connections kept the A2A wire, the voice feed and uploads waiting behind those lookups
# (measured: 5.8 s at 60 connections). Four at a time. NAMED BOUNDARY: the four are shared
# by every account, with no count per account, so while DNS fails one member's invitations
# delay another's. Largest wait seen for another account, one member inviting over 20 / 60
# connections, a certificate of 20 names: 1.55 / 2.02 s with a resolver that never answers,
# 1.31 / 2.55 s with SERVFAIL after 1.5 s, 0.22 / 0.36 s with SERVFAIL after 0.05 s
# (medians 0.07 to 0.22 s). Lookups are shared and failures held in ssl_utils, so only the
# invitation that starts a lookup waits for it (A2A_PROTOCOL.md has the table).
_ROOM_INVITE_POOL = None


def _room_invite_pool():
    global _ROOM_INVITE_POOL
    if _ROOM_INVITE_POOL is None:
        from vaf.core.bounded_run import DaemonPool
        _ROOM_INVITE_POOL = DaemonPool(4, "vaf-room-invite")
    return _ROOM_INVITE_POOL


# The room lane runs on threads of its own as well: every room command of the socket that
# reads or writes a room's store (`open_room`, `room_typing`'s membership check, the acting
# commands, `room_task_history`, the invitation commands and the answer at the door) and the
# transcript every one of them answers with. Room calls are blocking file work that
# grows with the room: `ingest` reads and decrypts every frame of the room several times, and
# the transcript, the members and the labels read them again. Measured on one process with a
# scratch home (median of 3): `ingest` with the addressee 37 ms in a room of 2 members and 100
# lines, 157 ms with 200 members, 160 ms at 800 lines; the transcript 16 ms at 100 lines, 116
# ms at 800. Five lines written into a room of 806 lines on the loop stalled every connection
# for 1.4 s at once; on a thread, the loop's longest gap was 8.5 ms. Not the default executor,
# which the uploads, the voice feed and many routes share. Four at a time. NAMED BOUNDARY, as
# for the invitations: the four are shared by every account with no count per account, so one
# account's long room delays another's refresh; one socket's commands still run one at a time,
# in order. NAMED BOUNDARY, work in flight per account: `open_room` and the reads are not
# charged, and one account may open many sockets, so its queued reads delay the others' views
# (measured with each build stubbed to 0.2 s: another account's `open_room` waited 15 ms with
# no competing sockets, 275 ms with 8 and 1.2 s with 24); a cap of one queued read per account
# and room is the follow-up. The chat list (`_sidebar_sessions`) and the workspace routes'
# resolver (`_workspace_root`) run here too: both reach `_room_rows`, which opens every room on
# this machine to find the account's.
_ROOM_LANE_POOL = None


def _room_lane_pool():
    global _ROOM_LANE_POOL
    if _ROOM_LANE_POOL is None:
        from vaf.core.bounded_run import DaemonPool
        _ROOM_LANE_POOL = DaemonPool(4, "vaf-room-lane")
    return _ROOM_LANE_POOL


async def _sidebar_sessions(user_scope_id) -> list:
    """The chat list's rows (`session_mgr.list_ui`), built on the room lane's threads. The
    list opens and folds every room on this machine to find the account's rows
    (`_room_rows`: `joined_rooms` and `invited_rooms` walk `list_rooms`): 150 ms with one
    room of 400 lines, 300 ms at 800, also for an account in no room. The page asks for it
    after every room write (the read mark's `rooms_changed`), so on the loop it held every
    connection that long per line."""
    return await asyncio.get_running_loop().run_in_executor(
        _room_lane_pool(),
        lambda: session_mgr.list_ui(limit=SESSION_LIST_LIMIT, user_scope_id=user_scope_id))


async def _workspace_root(session_id: str, request, create: bool = False,
                          write: bool = False) -> str:
    """`_resolve_session_workspace` on the room lane's threads: an id that is no session falls
    back to the room workspace, whose membership check reads every room on this machine."""
    return await asyncio.get_running_loop().run_in_executor(
        _room_lane_pool(),
        lambda: _resolve_session_workspace(session_id, request, create=create, write=write))


# What one account may write into rooms from the browser: lines, reactions and ballots, at
# most this many in any minute, asked on the loop before any store work. Far above what a
# person types or clicks, and a script is stopped within its first minute. (The Veyllo App
# link allows a device 30 messages a minute, session.MSG_PER_MINUTE.)
ROOM_WRITES_PER_MINUTE = 60
_ROOM_WRITES = RateWindow(60)
ROOM_WRITES_REFUSED = "Too many room messages in a minute. Wait a moment and write again."


def _emit_sec_ws(detail: str, ip: str = "") -> None:
    """Security-event mirror for rejected NETWORK WebSocket handshakes (lazy, never raises)."""
    try:
        from vaf.core.security_events import log_security_event
        log_security_event("ws_rejected", ip=ip, detail=detail)
    except Exception:
        pass

# Word suggestions for the chat's message box. Nothing waits for one: every message of every
# connection arrives on the event loop, so a lookup there, or the first read of an account's
# corpus (110 to 130 ms at 50,000 learned prefixes), held up streamed answers and everybody
# else. Looking up and learning run on this one daemon worker, for every account: a lookup or a
# read that hangs holds up later suggestions and what is learned after it, and nothing else. A
# message waiting to be learned gives up a credential that is forgotten meanwhile (`TypedLine`).
# What is left: parsing such a corpus holds the interpreter for 40 ms, once per account and
# process.
_AUTOSUGGEST_POOL = None
# An answer later than this helps nobody: the person has typed on.
AUTOSUGGEST_BUDGET_S = 1.0
# The suggestion follows from the end of the text. An ask longer than the second limit gets no
# answer: the answer carries the text back, and building it is work for the event loop.
AUTOSUGGEST_TAIL_CHARS = 1_000
AUTOSUGGEST_MAX_CHARS = 100_000


def _autosuggest_pool():
    global _AUTOSUGGEST_POOL
    if _AUTOSUGGEST_POOL is None:
        from vaf.core.bounded_run import DaemonPool
        _AUTOSUGGEST_POOL = DaemonPool(1, "vaf-autosuggest")
    return _AUTOSUGGEST_POOL


async def _answer_autosuggest(websocket, user_scope_id, text) -> None:
    """Answer one `get_autosuggest`, from what THIS account typed, never from another's words.
    The answer names its text, so a client drops it when the box holds another one by then. Too
    late, failed or no corpus: no answer."""
    def look_up():
        suggester = autosuggest_for(user_scope_id)
        return None if suggester is None else (suggester.suggest(text[-AUTOSUGGEST_TAIL_CHARS:]),)

    try:
        found = await asyncio.wait_for(
            asyncio.get_running_loop().run_in_executor(_autosuggest_pool(), look_up),
            AUTOSUGGEST_BUDGET_S)
        if found is not None:
            await websocket.send_json({"type": "autosuggest_result", "text": text,
                                       "suggestion": found[0]})
    except Exception as e:  # noqa: BLE001 - a missing suggestion is no fault of the connection
        log("WebServer", f"No word suggestion: {type(e).__name__}")


def _ask_autosuggest(previous, websocket, user_scope_id, text):
    """Start the answer to a connection's newest question and drop the one before it, which is
    about a text that is gone. Returns at once with the task to pass in next time."""
    if previous is not None:
        previous.cancel()
    if not isinstance(text, str) or not 0 < len(text) <= AUTOSUGGEST_MAX_CHARS:
        return None
    return asyncio.create_task(_answer_autosuggest(websocket, user_scope_id, text))


# Thinking-workspace handoff decisions run here, never on the event loop and never on the
# loop's default executor, which speech-to-text and other commands share. A worker is held
# only for one attempt that does not wait for the decision lock (`lock_timeout=0`); the wait
# for another decision's lock happens on the event loop (`_decide_handoff`), so a locked
# account never occupies a worker, and at most one decision per account is queued or
# running at a time. Measured before: with two accounts' locks held, a third account's free
# decision waited 4.97 s for a worker, and 9.49 s while one account sent eight at once.
_HANDOFF_DECISION_POOL = None
_HANDOFF_RETRY_S = 0.05
# The accounts (workspace keys) with a decision queued or running, in this process: the
# tray's two listeners run two event loops in two threads, so a thread lock guards it.
_HANDOFFS_DECIDING: set = set()
_HANDOFFS_DECIDING_GUARD = threading.Lock()


def _handoff_decision_pool():
    global _HANDOFF_DECISION_POOL
    if _HANDOFF_DECISION_POOL is None:
        from vaf.core.bounded_run import DaemonPool
        _HANDOFF_DECISION_POOL = DaemonPool(2, "vaf-handoff-decision")
    return _HANDOFF_DECISION_POOL


async def _decide_handoff(user_scope_id, decision, *args, **kwargs):
    """`decision(*args, **kwargs, lock_timeout=0)` (`approve_handoff` or `reject_handoff`) on
    the handoff decision pool, awaited from the event loop, at most one per account.

    A second decision of an account that has one queued or running answers `HandoffBusy`
    ("handoff is being decided") at once, before it takes a place in the pool, so one
    account cannot fill the pool. A decision whose lock is held elsewhere (a second process,
    the tray's other listener) gives its worker back after one attempt and tries again here
    every 50 ms until the decision lock's timeout (`_DECISION_LOCK_TIMEOUT_S`, counted from
    the first attempt), then answers `HandoffBusy`. The account key is the workspace key
    (`_scope_key`), so the machine owner's aliases count as one account.

    Named boundary: two workers serve every account, so decisions of more than two accounts
    at the same instant queue for the length of the decisions ahead of them (milliseconds;
    with a very large automation store, up to a second each), never for a lock wait."""
    from vaf.core import thinking_workspace as tw

    key = tw._scope_key(user_scope_id)
    with _HANDOFFS_DECIDING_GUARD:
        if key in _HANDOFFS_DECIDING:
            raise tw.HandoffBusy("handoff is being decided")
        _HANDOFFS_DECIDING.add(key)
    try:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + tw._DECISION_LOCK_TIMEOUT_S
        attempt = functools.partial(decision, *args, lock_timeout=0, **kwargs)
        while True:
            try:
                return await loop.run_in_executor(_handoff_decision_pool(), attempt)
            except tw.HandoffBusy:
                if loop.time() >= deadline:
                    raise
                await asyncio.sleep(_HANDOFF_RETRY_S)
    finally:
        with _HANDOFFS_DECIDING_GUARD:
            _HANDOFFS_DECIDING.discard(key)


async def _announce_handoff_approved(websocket: WebSocket, user_scope_id: Optional[str],
                                     task_id: str, handoff_id: str,
                                     action_result: Optional[dict]) -> None:
    """The notification and the log line of an approved thinking-workspace handoff. Sent by
    the approve command, and by a reject that found the approval claimed and in effect and
    finished it, so the account learns that its automation was created either way. Best
    effort: the decision is saved before this runs."""
    from vaf.core.user_notifications import append_notification

    if not isinstance(action_result, dict):
        action_result = None
    action_failed = action_result is not None and action_result.get("ok") is False
    summary_parts = ["Action: approve", f"Task: {task_id}", f"Handoff: {handoff_id}"]
    if action_result is not None:
        op = str(action_result.get("operation") or "").strip()
        ok_txt = "ok" if action_result.get("ok") else "failed"
        if op:
            summary_parts.append(f"Automation action: {op} ({ok_txt})")
        if action_result.get("task_id"):
            summary_parts.append(f"Automation id: {action_result.get('task_id')}")
        if action_result.get("error"):
            summary_parts.append(f"Error: {action_result.get('error')}")
    try:
        append_notification(
            user_scope_id,
            kind="system",
            title="Workspace handoff approved",
            status="error" if action_failed else "success",
            summary="\n".join(summary_parts),
            task_id=task_id,
            handoff_id=handoff_id,
            action="approve",
            automation_action_result=action_result,
        )
    except Exception as _nf_err:
        log("API", f"handoff {handoff_id} approve notification failed: {_nf_err!r}")
    if action_failed:
        tail = " Automation action failed."
    elif action_result is not None and action_result.get("ok") is True:
        tail = " Automation action applied."
    else:
        tail = ""
    await websocket.send_json({
        "type": "new_log",
        "entry": {
            "timestamp": time.time(),
            "message": f"Thinking Workspace handoff approved ({handoff_id}).{tail}",
            "source": "System",
        },
    })


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket, token: Optional[str] = Query(None)):
    """
    WebSocket endpoint with optional token authentication.
    
    Token from: the HttpOnly cookie (vaf_token), which is all the web UI sends, or the query
    param (?token=<jwt>) a program uses with its token for programs; ensures user_scope_id
    is set for RAG/memory so "No memories found" does not happen for logged-in users.
    
    When local_network_enabled=True, non-localhost requires valid JWT.
    When local_network_enabled=False, only localhost is allowed.
    """
    # Use cookie if frontend didn't pass token in URL (e.g. after login from same host)
    if not token and hasattr(websocket, "cookies") and websocket.cookies:
        token = websocket.cookies.get(VAF_TOKEN_COOKIE)
    # The real client through the shared resolver (`connection_client_ip`): X-Forwarded-For only
    # when the peer is the integrated proxy on loopback, else the direct peer.
    client_ip = _ws_client_ip(websocket)
    print(f"[WebSocket] Connection attempt from {client_ip}")
    log("API", f"WebSocket connection attempt from {client_ip}")
    
    # Localhost means loopback, the same definition the HTTP middleware uses. The private /12
    # block Docker's bridges use counted as well ("Docker"), but home and office networks use
    # that RFC1918 range too, and so do VAF's own containers: a client there reached
    # the localhost-admin 2FA allowance and, with any expired token, the local-admin floor
    # below. Nothing shipped needs it: the sandbox reaches VAF through the tool bridge, and
    # VAF itself does not run in a container.
    try:
        from vaf.network.binding import is_localhost
        is_localhost_client = is_localhost(client_ip)
    except ImportError:
        is_localhost_client = client_ip in ("127.0.0.1", "::1", "localhost")
    
    # Check local network setting
    local_network_enabled = Config.get("local_network_enabled", False)
    
    # --- CONNECTION TRACKING (Before Auth) ---
    # Register connection immediately to show on map, even if auth fails later
    connection_id = f"ws_{id(websocket)}"
    user_context = None # Will be populated if auth succeeds
    
    try:
        from vaf.network.connection_tracker import (
            get_tracker, ConnectionType, detect_device_type, DeviceType
        )
        tracker = get_tracker()
        
        # Get user agent
        user_agent = None
        if hasattr(websocket, 'headers'):
            user_agent = websocket.headers.get('user-agent', '')
        
        device_type = detect_device_type(user_agent)
        
        tracker.register_connection(
            connection_id=connection_id,
            connection_type=ConnectionType.WEBSOCKET,
            ip=client_ip,
            device_type=device_type,
            user_agent=user_agent,
            username="Guest (Connecting...)", # Temporary status
            metadata={
                "is_localhost": is_localhost_client,
                "status": "handshake"
            }
        )
        log("API", f"Connection tracked (pre-auth): {connection_id}")
    except Exception as e:
        log("API", f"Could not track connection: {e}")

    # If local network is DISABLED, only allow localhost and require auth token.
    if not local_network_enabled:
        if not is_localhost_client:
            log("API", f"WebSocket rejected: Local network disabled, non-localhost IP {client_ip}")
            _emit_sec_ws("local network disabled", ip=client_ip)
            # Update tracker if possible
            try: get_tracker().unregister_connection(connection_id)
            except: pass
            
            from vaf.network.admission import LOCAL_NETWORK_OFF
            await websocket.close(code=4003, reason=LOCAL_NETWORK_OFF)
            return
        if not token:
            log("API", "WebSocket rejected: Localhost connection without token")
            await websocket.close(code=4001, reason="Authentication required")
            return
        try:
            from vaf.auth.crypto import get_jwt_secret, token_hash_for_db
            import jwt
            secret = get_jwt_secret()
            payload = jwt.decode(token, secret, algorithms=["HS256"])
            # The account must still stand here too, like in the network lane below: this lane
            # requires the token, so a deactivated or demoted account's token would otherwise
            # keep the identity and the role it was issued with. A standing check that fails
            # lands in the except below and closes - never in the local-admin fallback.
            if not await token_account_stands(payload, token, client_ip=client_ip):
                log("API", f"WebSocket (localhost) rejected: account no longer stands for {payload.get('username')}")
                _emit_sec_ws("revoked account", ip=client_ip)
                await websocket.close(code=4001, reason="Account access changed")
                return
            user_context = {
                "user_id": payload.get("sub"),
                "user_scope_id": payload.get("user_scope_id"),
                "username": payload.get("username"),
                "role": payload.get("role"),
                "session_id": payload.get("session_id"),
                "token_hash": token_hash_for_db(token),
            }
            log("API", f"WebSocket (localhost) authenticated: {user_context.get('username')} (scope: {user_context.get('user_scope_id')})")
        except Exception as e:
            log("API", f"WebSocket rejected: Invalid localhost token ({e})")
            await websocket.close(code=4001, reason="Invalid token")
            return
    else:
        # Local network is ENABLED - authenticate network users. Who may connect at all was
        # decided before this handler ran: AdmissionGuard (NetworkModeLayers) refuses a client
        # outside the admitted networks at the handshake, on every socket route.
        try:
            from vaf.auth.crypto import get_jwt_secret, second_factor_done, token_hash_for_db
            import jwt

            # Require token authentication for all network-mode clients (including localhost).
            if not token:
                log("API", f"WebSocket rejected: No token from {client_ip}")
                _emit_sec_ws("no token", ip=client_ip)
                # Keep tracked as Guest/Unauth for map visibility?
                # Yes, but maybe mark as 'Auth Required'
                try: 
                    tracker = get_tracker()
                    tracker.register_connection(
                        connection_id=connection_id,
                        connection_type=ConnectionType.WEBSOCKET,
                        ip=client_ip,
                        device_type=device_type,
                        username="Unauthenticated Device",
                        metadata={"status": "auth_required"}
                    )
                except: pass
                
                await websocket.close(code=4001, reason="Authentication required")
                return
            
            if token:
                try:
                    secret = get_jwt_secret()
                    payload = jwt.decode(token, secret, algorithms=["HS256"])
                    # Only an ACCESS token: a refresh token carries no scope and no role, and
                    # the connection it opened was unscoped (read as global by the session
                    # list and the memory search).
                    if payload.get("type") != "access":
                        raise jwt.InvalidTokenError("not an access token")

                    # Check 2FA status (the rule every token reader shares)
                    if not second_factor_done(payload):
                        if not is_localhost_client or payload.get("role") != "admin":
                            log("API", f"WebSocket rejected: 2FA not verified for {payload.get('username')}")
                            await websocket.close(code=4003, reason="2FA verification required")
                            return
                    
                    # The account must still stand: deactivated, deleted or demoted since
                    # the token was issued is refused, like the HTTP lane (middleware).
                    if not await token_account_stands(payload, token, client_ip=client_ip):
                        log("API", f"WebSocket rejected: account no longer stands for {payload.get('username')}")
                        _emit_sec_ws("revoked account", ip=client_ip)
                        await websocket.close(code=4001, reason="Account access changed")
                        return

                    user_context = {
                        "user_id": payload.get("sub"),
                        "user_scope_id": payload.get("user_scope_id"),
                        "username": payload.get("username"),
                        "role": payload.get("role"),
                        "session_id": payload.get("session_id"),
                        "token_hash": token_hash_for_db(token),
                    }
                    log("API", f"WebSocket authenticated: {user_context.get('username')}")
                    
                except jwt.ExpiredSignatureError:
                    if is_localhost_client:
                        # The desktop window keeps its last token past its
                        # expiry, and a hard reject here locks the desktop out
                        # of its own machine in an endless retry loop: the WS
                        # lane refuses while the HTTP routes floor localhost to
                        # the local admin (get_current_user_or_local_admin), so
                        # the frontend's /api/auth/me re-check answers 200 and
                        # never routes to /login (live incident: minutes of
                        # rejected reconnects until the tray idle-stopped the
                        # stack). An EXPIRED token is this machine's own former
                        # login; fall through with no user context and let the
                        # localhost local-admin floor below decide - the exact
                        # policy the HTTP lane already applies. A garbage token
                        # (InvalidTokenError) stays a hard reject, and network
                        # clients keep the strict behaviour either way.
                        log("API", "WebSocket: expired token from localhost -> desktop local-admin floor")
                        user_context = None
                    else:
                        log("API", f"WebSocket rejected: Expired token from {client_ip}")
                        _emit_sec_ws("expired token", ip=client_ip)
                        await websocket.close(code=4001, reason="Token expired")
                        return
                except jwt.InvalidTokenError:
                    log("API", f"WebSocket rejected: Invalid token from {client_ip}")
                    _emit_sec_ws("invalid token", ip=client_ip)
                    await websocket.close(code=4001, reason="Invalid token")
                    return
        except ImportError:
            # Auth modules unavailable in network mode: fail CLOSED for any non-localhost
            # client (we cannot verify the token). Localhost stays trusted (desktop flow).
            if not is_localhost_client:
                log("API", f"WebSocket rejected: auth modules unavailable, cannot verify {client_ip}")
                await websocket.close(code=4003, reason="Authentication error")
                return
        except Exception as e:
            log("API", f"WebSocket auth error: {e}")
            # Fail CLOSED: any auth-phase error for a non-localhost client must NOT fall
            # through to an unscoped (None scope == global/admin) connection. Localhost stays trusted.
            if not is_localhost_client:
                await websocket.close(code=4003, reason="Authentication error")
                return

    # Defense-in-depth: a non-localhost connection must NEVER be unscoped — a None scope
    # is treated as global/admin by session.list() and rag search, so this is the final
    # backstop against any future fall-through that left user_context unset.
    if user_context is None and not is_localhost_client:
        log("API", f"WebSocket rejected: no auth context for non-localhost {client_ip}")
        _emit_sec_ws("no auth context", ip=client_ip)
        try:
            get_tracker().unregister_connection(connection_id)
        except Exception:
            pass
        await websocket.close(code=4003, reason="Authentication error")
        return

    # A token that was accepted and names no account is nobody: without this, one from this
    # machine would become the local admin below, whatever role it was signed with.
    if user_context is not None and not (user_context.get("user_scope_id") or user_context.get("user_id")):
        log("API", f"WebSocket rejected: the token names no account ({client_ip})")
        _emit_sec_ws("token without an account", ip=client_ip)
        try:
            get_tracker().unregister_connection(connection_id)
        except Exception:
            pass
        await websocket.close(code=4001, reason="Invalid token")
        return

    # Desktop fallback: a LOCALHOST connection without a user context (an expired token of this
    # machine's own window, or an auth-module hiccup) IS the local admin - the same policy the
    # HTTP routes use (get_current_user_or_local_admin). Without this the desktop gets locked out of its OWN admin-owned sessions ("chat ... not owned by None").
    if is_localhost_client and user_context is None:
        try:
            from vaf.core.config import get_local_admin_scope_id
            _admin = str(get_local_admin_scope_id())
            user_context = {
                "user_id": _admin,
                "user_scope_id": _admin,
                "username": "admin",
                "role": "admin",
            }
            log("API", "WebSocket localhost without user context -> defaulting to local admin (desktop)")
        except Exception as _e:
            log("API", f"WebSocket local-admin fallback failed: {_e}")

    try:
        # The connection says who it is, in its very first frame (`auth_state`): the account
        # the ownership checks use (the token's scope, the local admin's for an expired token
        # from this machine). A page that reconnects compares it with the account of its first
        # connect and reloads when it differs, so nothing of one account's chats stays on
        # screen for another (web/lib/socketAccount.ts).
        _account_id = ((user_context.get("user_scope_id") or user_context.get("user_id"))
                       if user_context else None)
        await manager.connect(websocket, hello={
            "type": "auth_state",
            "authenticated": bool(user_context),
            "accountId": str(_account_id) if _account_id else None,
            "username": (user_context or {}).get("username"),
            "role": (user_context or {}).get("role"),
            # The /ws protocol's version (vaf/harness/ws_protocol.py): a page built for an
            # older one reloads once to fetch the matching bundle (web/lib/socketAccount.ts).
            "protocolVersion": PROTOCOL_VERSION,
            # Which optional fields of `chat` this connection may use (_chat_fields).
            "chatFields": ["atFiles", *(["workFolder"] if is_localhost_client else [])],
        })
        # Store user_scope_id for RAG/task metadata (memory_save, memory search). Fallback to user_id if no scope in token.
        if user_context and (user_context.get("user_scope_id") or user_context.get("user_id")):
            manager.set_connection_user(
                websocket,
                user_context.get("user_scope_id") or user_context.get("user_id"),
                username=user_context.get("username"),
                role=user_context.get("role"),
            )
            # The token it was opened with: a logout closes exactly that session's sockets.
            manager.set_connection_token(websocket, user_context.get("token_hash") or "")
        os.environ["VAF_WEBUI_ACTIVE"] = "1"
        print(f"[WebSocket] Connected! Active: {len(manager.active_connections)}")
        log("API", f"WebSocket connected! Active: {len(manager.active_connections)}")
        tray_context.set_websocket_count(len(manager.active_connections)) # Update active count
        log("API", f"WebSocket count updated: {tray_context.active_websockets}")
        
        # Update connection tracker with verified info
        try:
            tracker = get_tracker()
            tracker.register_connection(
                connection_id=connection_id,
                connection_type=ConnectionType.WEBSOCKET,
                ip=client_ip,
                device_type=device_type,
                user_agent=user_agent,
                username=user_context.get("username") if user_context else "Guest",
                service_name="WebUI",
                metadata={
                    "role": user_context.get("role") if user_context else "guest",
                    "is_localhost": is_localhost_client,
                    "status": "connected"
                }
            )
            log("API", f"Connection updated: {connection_id}")
        except Exception as e:
            log("API", f"Could not track connection: {e}")

        # Count Web UI open as activity so thinking mode does not start immediately (idle timer starts after connect)
        try:
            from vaf.core.last_interaction import update_last_interaction
            scope_id = (user_context.get("user_scope_id") or user_context.get("user_id")) if user_context else None
            update_last_interaction(user_scope_id=scope_id, source="web", preview="")
        except Exception:
            pass
        
        try:
            provider = Config.get("provider", "local")
            await websocket.send_json({
                "type": "model_state",
                "loaded": tray_context.model_loaded,
                "persistent": tray_context.is_persistent(),
                "provider": provider
            })
        except Exception:
            pass
    except (asyncio.CancelledError, Exception) as e:
        # Joined to the list by `connect` already: left there, it would be sent to and counted
        # for the life of the process.
        log("API", f"WebSocket handshake failed: {e!r}")
        manager.disconnect(websocket)
        tray_context.set_websocket_count(len(manager.active_connections))
        try:
            get_tracker().unregister_connection(connection_id)
        except Exception:
            pass
        raise
    try:
        # Get user scope for filtering sessions
        user_scope_id = manager.get_connection_user(websocket)
        
        # Send initial session list (only Web UI chats; channel sessions appear in their dashboards)
        web_sessions = await _sidebar_sessions(user_scope_id)
        await websocket.send_json({
            "type": "session_list",
            "sessions": session_list_payload(web_sessions)
        })
        # Send cached stats if available, otherwise send defaults
        stats_to_send = manager.last_stats
        if not stats_to_send:
            # Default stats until agent provides real values
            stats_to_send = {"used": 0, "total": 8192, "percent": 0.0, "api": False}
        await websocket.send_json({
            "type": "stats",
            "stats": stats_to_send
        })
        # Send the account its tool list so the UI has the correct count
        try:
            await _send_tools_list(manager, websocket)
        except Exception:
            pass
        # Auto-load latest Web UI session so WebUI gets a valid sessionId immediately (not a channel chat).
        # The first CONVERSATION: the list starts with the Veyllo App room and the agent rooms,
        # whose ids name no session, and loading one answered an empty history for it.
        # `autoLoad`: the server picked this chat. A browser that already shows another one (a
        # reconnect) asks for its own chat again instead of being moved here. A chat that cannot
        # be shown is passed over for the next one of the list, and after AUTO_LOAD_TRIES of
        # them for a new one: the client was promised one chat. It is told nothing about the
        # others, because it asked for none, and one that asked for a chat of its own meanwhile
        # would take an `error` for the answer to that.
        rows = web_sessions
        for _try in range(AUTO_LOAD_TRIES):
            sid = first_conversation_id(rows)
            if not sid:
                break
            try:
                seen = manager.live_view.turn_ids(sid)
                # A chat gone since the list was read is shown empty and not saved here.
                loaded = session_mgr.load_or_new(sid, user_scope_id=user_scope_id, name="New Chat")
                # Another account can own the id by now: the list was read some awaits ago.
                if not _ws_session_owner_ok(websocket, sid, loaded=loaded, allow_missing=True)[0]:
                    raise _NoLongerAllowed(f"chat {sid} is not this account's")
                await _open_chat_view(websocket, sid, loaded, seen, auto_load=True)
                break
            except Exception as e:
                append_domain_log("webui", f"auto-load of chat {sid} failed: {_why(e)}")
                rows = [row for row in rows if str(row.get("id") or "") != sid]
        else:
            sid = None
        if not sid:
            # Create a new default session for the user if they have none
            new_sess = session_mgr.new(user_scope_id=user_scope_id)
            try:
                session_mgr.save(new_sess)
            except Exception as e:
                # Shown all the same: the first message stores it, and says so when it cannot.
                append_domain_log("webui", f"new chat {new_sess.id} not stored: {_why(e)}")
            # Refresh the list for the client so they see the new session
            web_sessions = await _sidebar_sessions(user_scope_id)
            await websocket.send_json({
                "type": "session_list",
                "sessions": session_list_payload(web_sessions)
            })
            try:
                await _open_chat_view(websocket, new_sess.id, new_sess, (), auto_load=True)
            except Exception as e:
                # The connection stays: the list is there, and any chat of it can be asked for.
                append_domain_log("webui", f"new chat {new_sess.id} not shown: {_why(e)}")

        # Frames a waiting voice turn read ahead come first, in arrival order (_ReadAhead).
        _rx = _ReadAhead(websocket)
        autosuggest_task = None  # the answer to this connection's newest get_autosuggest
        while True:
            # Listen for client commands
            data_str = await _rx.next_frame()
            if manager.is_closing(websocket):
                # Closed as too slow, signed out or revoked: what still arrives is not taken.
                raise WebSocketDisconnect(code=1008)
            tray_context.register_websocket_activity()
            try:
                # The gate (vaf/harness/ws_protocol.py): a frame that is no JSON object, or whose
                # type is not registered, is answered with an error frame and the socket stays
                # open; the chain below only ever sees a registered type.
                cmd, refused = read_command(data_str)
                if refused is not None:
                    await websocket.send_json(refusal_frame(refused))
                    continue
                # Several handlers below read the incoming message via `data`; keep it as an alias of
                # `cmd` so they work on a fresh connection. (Handlers that fetch over HTTP locally
                # rebind `data = resp.json()`, which is unaffected by this alias.)
                data = cmd
                type = cmd.get("type")
                if manager.identity_lost(websocket):
                    # Never the machine owner by default, whatever the command does.
                    await websocket.send_json(error_frame("access_denied", "Access denied", command=type))
                    continue

                # --- SESSION MANAGEMENT ---
                
                if type == "get_sessions":
                    # user_scope_id is required for correct RAG scope and filtered session listing
                    user_scope_id = manager.get_connection_user(websocket)
                    web_sessions = await _sidebar_sessions(user_scope_id)
                    await websocket.send_json({
                        "type": "session_list",
                        "sessions": session_list_payload(web_sessions)
                    })                
                elif type == "room_task_history":
                    # The room's whole record, ON DEMAND and READ-ONLY.
                    #
                    # Its own branch rather than a sixth entry in the acting-commands
                    # block below: that block JOINS the person into the room when they
                    # are not a member yet, which is right for speaking and wrong for
                    # looking - opening a record must not make anybody a member of
                    # anything. Membership is decided by the same function that decided
                    # the sidebar, exactly as `open_room` does. Read on the room lane's
                    # threads (`_room_lane_pool`): the record folds the whole room.
                    user_scope_id = manager.get_connection_user(websocket)
                    wanted = str(cmd.get("room_id") or "")
                    try:
                        from vaf import Room
                        from vaf.core.session import member_room_ids

                        def _history():
                            if wanted not in member_room_ids(user_scope_id):
                                return None
                            room = Room.open(wanted)
                            return {"type": "room_task_history", "roomId": wanted, "tasks": [
                                {"id": t["id"], "title": t["title"], "status": t["status"],
                                 "assignee": t["assignee_label"],
                                 "requester": t["requester_label"],
                                 "result": str(t.get("result") or "")[:400],
                                 "reports": t["reports"],
                                 "started": t["created_ts"], "ts": t["updated_ts"]}
                                for t in room.tasks()
                            ][:400]}

                        frame = await asyncio.get_running_loop().run_in_executor(
                            _room_lane_pool(), _history)
                        if frame is None:
                            await websocket.send_json(error_frame("access_denied", "Access denied", command=type))
                            continue
                    except Exception as _hist_err:
                        log("API", f"room_task_history failed: {_hist_err}")
                        frame = {"type": "room_task_history", "roomId": wanted, "tasks": []}
                    await websocket.send_json(frame)

                elif type == "open_room":
                    # A room is NOT a session and must never reach the session loader:
                    # Session.save rewrites the whole message list, which with N peers
                    # is exactly the lost update the room store is built to avoid. It
                    # gets its own command, and the reply is read-only.
                    user_scope_id = manager.get_connection_user(websocket)
                    wanted = str(cmd.get("room_id") or "")
                    try:
                        from vaf import Room, describe_room_entry as describe
                        from vaf.core.session import _room_rows

                        # Membership is decided by the SAME function that decided the
                        # sidebar. A second predicate here would be a second answer to
                        # "is this user in that room", and the two would drift. Read on the
                        # room lane's threads (`_room_lane_pool`), the room opened there too.
                        def _open_row():
                            mine = {row["room_id"]: row for row in _room_rows(user_scope_id)}
                            found = mine.get(wanted)
                            return found, (Room.open(wanted) if found is not None else None)
                        row, opened = await asyncio.get_running_loop().run_in_executor(
                            _room_lane_pool(), _open_row)
                        if row is None:
                            log("API", f"Access denied: open_room for a room the user has not joined")
                            await websocket.send_json(error_frame("access_denied", "Access denied", command=type))
                            continue

                        if row.get("invited"):
                            # Invited, not in: the door opens in the same place the
                            # room would, and carries no transcript. Accepting is a
                            # command of its own below; looking is never a join.
                            await _send_room_door(websocket, opened, row)
                            continue

                        await _send_room_transcript(websocket, room=opened,
                                                   user_scope_id=user_scope_id)
                    except Exception as e:
                        log("API", f"open_room failed: {e}", "ERROR")
                        await websocket.send_json(error_frame("room_failed", "Room could not be opened", command=type))

                elif type == "open_app_room":
                    # The Veyllo App room (vaf/core/app_link/room.py): answered as a room view,
                    # always for the connection's own account. The command names nothing, so
                    # it cannot ask for another account's room.
                    user_scope_id = manager.get_connection_user(websocket)
                    try:
                        from vaf.core.app_link import room as app_room
                        _app_view = await asyncio.to_thread(app_room.view, user_scope_id)
                        if not _app_view["room"]["appRoom"]["devices"]:
                            await websocket.send_json(error_frame("app_not_paired", "No Veyllo App is paired", command=type))
                            continue
                        await websocket.send_json({"type": "room_transcript", **_app_view})
                        # Read up to the newest line of what was SENT, after it went out: a
                        # line arriving meanwhile stays new. A move tells the account's screens
                        # (the row's count); the poll that follows moves nothing more. A
                        # request with "seen": false only looks (the page checking whether a
                        # line it gave up on arrived, maybe while another chat is open), and
                        # marks nothing read that the person has not seen.
                        newest = max((float(m.get("ts") or 0) for m in _app_view["messages"]),
                                     default=0.0)
                        if cmd.get("seen", True) is not False and await asyncio.to_thread(
                                app_room.mark_seen, user_scope_id, newest):
                            app_room.changed(user_scope_id)
                    except Exception as e:
                        log("API", f"open_app_room failed: {e}", "ERROR")
                        await websocket.send_json(error_frame("room_failed",
                                                             "The Veyllo App room could not be opened", command=type))

                elif type == "room_typing":
                    # A keypress in the room's input box. Presence, not
                    # conversation: it lands in an in-memory map the 3s room
                    # poll reads, never in the store and never on the wire (the
                    # protocol deliberately has no typing frame kind). Fire and
                    # forget - no reply, the poll carries the effect to the
                    # other viewers, and the timestamp expires on its own. The
                    # membership check is the same question room_say asks: a room
                    # the user is not in takes no presence from them either. It
                    # READS the store (`member_room_ids` opens every room on this
                    # machine: 250-300 ms with one room of 400 lines), so it runs
                    # on the room lane's threads, and only the map write stays here.
                    try:
                        user_scope_id = manager.get_connection_user(websocket)
                        wanted = str(cmd.get("room_id") or "")
                        from vaf import derive_peer_id, participant_key
                        from vaf.core.session import member_room_ids
                        if wanted and wanted in await asyncio.get_running_loop().run_in_executor(
                                _room_lane_pool(), member_room_ids, user_scope_id):
                            peer = derive_peer_id(
                                participant_key("cli", user_scope_id), wanted)
                            import time as _time
                            _ROOM_KEYS_TYPING.setdefault(wanted, {})[peer] = _time.time()
                    except Exception:
                        pass
                elif type in ("room_say", "close_room", "delete_room", "kick_peer",
                              "rename_room", "set_room_agent_mode",
                              "cast_room_vote", "room_react"):
                    # The person at the browser acting in a room themselves, rather
                    # than their agent doing it for them. They act on the CLI lane and
                    # not on a lane of their own, deliberately: the lanes separate the
                    # HUMAN from the AGENT, and a browser and a terminal in front of
                    # the same person are the same actor. A "web" lane would derive a
                    # second handle and split one person into two members of the same
                    # room, so that whoever spoke last would look like somebody else.
                    user_scope_id = manager.get_connection_user(websocket)
                    wanted = str(cmd.get("room_id") or "")
                    try:
                        from vaf import Room, RoomError, derive_peer_id, participant_key
                        from vaf.core.session import member_room_ids

                        # The page names each write it sends (a UUID, `client_id`): the answer
                        # to it carries the name back, so the page settles exactly that write
                        # and never takes an older line of the same text, or another member's,
                        # for it.
                        from vaf.core.app_link.room import client_line_id
                        write_id = client_line_id(cmd.get("client_id"))

                        # A line, a reaction or a ballot is charged to the account BEFORE any
                        # store work, on the loop: a refused one costs nothing
                        # (`ROOM_WRITES_PER_MINUTE`).
                        if type in ("room_say", "room_react", "cast_room_vote") \
                                and not _ROOM_WRITES.take(str(user_scope_id or ""),
                                                          limit=ROOM_WRITES_PER_MINUTE):
                            # `code` for the page, which words it from its catalogues
                            # (`appRoomRateLimited`); `message` for any other client;
                            # `client_id` names the write that was refused.
                            await websocket.send_json(error_frame("room_rate", ROOM_WRITES_REFUSED,
                                                                 client_id=write_id, command=type))
                            continue

                        # The store work runs on the room lane's threads (`_room_lane_pool`), not
                        # on the loop every connection shares. It answers None when the command
                        # was carried out, the message of a refusal, `not_member` for a caller
                        # outside the room, or "" for a command that does nothing.
                        not_member = object()
                        files_left: list = []

                        def _act():
                            # Members only. An INVITED person has a row in the sidebar
                            # too, and speaking here would join them past the door they
                            # have not answered - the filter keeps them at it.
                            if wanted not in member_room_ids(user_scope_id):
                                log("API", f"Access denied: {type} for a room the user is not in")
                                return not_member

                            room = Room.open(wanted)
                            key = participant_key("cli", user_scope_id)
                            identity = room.identity_for(key, scope_id=user_scope_id)
                            if identity is None:
                                # The room reached the sidebar because the user's AGENT is
                                # in it. Speaking for themselves makes them a member too,
                                # and Room.join carries the tenant check that decides
                                # whether this account may be in this room at all.
                                display = str(cmd.get("display") or "").strip()
                                if not display:
                                    # THIS account's name, not the machine owner's. The old fallback
                                    # printed the local admin for whoever was speaking, so on an
                                    # installation with several people the room learned one name for
                                    # all of them - and the moment a surface says who belongs to
                                    # whom, that becomes the room asserting, with its own authority,
                                    # that the admin is somebody else's user.
                                    # `resolve_caller_username` is the one definition of this
                                    # question; the lookup is one database round trip, paid once
                                    # when a person first speaks here.
                                    from vaf.core.config import resolve_caller_username
                                    display = str(resolve_caller_username(
                                        None, user_scope_id, allow_lookup=True) or "user")
                                identity = room.join(display=display, scope_id=user_scope_id,
                                                     peer_id=derive_peer_id(key, wanted),
                                                     participant_key=key)
                            # A member record still carrying the lane literal as its name is
                            # healed in _send_room_transcript, which every one of these
                            # commands answers with - a second heal here would be a second
                            # copy of the same rule waiting to drift.

                            if type == "delete_room":
                                # What the bin means everywhere else in this product. It
                                # closes first, so a peer reading the room over a wire is
                                # told WHY its access ended rather than finding a
                                # conversation that is simply not there any more.
                                room.delete(identity, reason=Room.TERMINATED_BY_USER)
                                files_left.append(room.files_left)
                            elif type == "close_room":
                                room.close(identity, reason=Room.TERMINATED_BY_USER)
                            elif type == "kick_peer":
                                # The room decides whether this is allowed, including the
                                # rule that its own host handles can never be removed. A
                                # second check here would be a second answer.
                                room.kick(identity, str(cmd.get("peer") or ""),
                                          reason=str(cmd.get("reason") or "").strip())
                            elif type == "set_room_agent_mode":
                                # The mode is THE USER'S standing decision about their own
                                # agent (mode_of's contract), so the person setting it here
                                # is the authority the member file exists to record - and
                                # they may only ever set it for the agent of their OWN
                                # account: the handle is derived from the caller's scope,
                                # so another user's agent is unreachable by construction.
                                # Wirkung: the next room wake reads mode_of live, so
                                # "autonomous" is exactly "work while I sleep", granted
                                # per room and revocable the same way.
                                from vaf.core.a2a.room import ROOM_MODES
                                wanted_mode = str(cmd.get("mode") or "").strip()
                                if wanted_mode not in ROOM_MODES:
                                    return f"Unknown room mode '{wanted_mode}'"
                                agent_identity = room.identity_for(
                                    participant_key("agent", user_scope_id))
                                if agent_identity is None:
                                    return "Your agent is not in this room"
                                room.set_mode(agent_identity, wanted_mode)
                            elif type == "cast_room_vote":
                                # The person votes as themselves - the cli lane, the same
                                # handle their messages carry - and voting again replaces
                                # their earlier ballot, exactly as it does on the CLI.
                                vote_id = str(cmd.get("vote_id") or "").strip()
                                choice = str(cmd.get("choice") or "").strip()
                                if not vote_id or not choice:
                                    return ""
                                try:
                                    room.cast(identity, vote_id, choice)
                                except Exception as _vote_err:
                                    return f"Could not cast that vote: {describe_error(_vote_err)}"

                            elif type == "room_react":
                                # The person reacting as themselves, on the same lane their
                                # words and ballots travel. Shown to everybody and a wake for
                                # nobody; the room writes the line, so the browser sends the
                                # emoji and the id and nothing else.
                                target = str(cmd.get("reply_to") or "").strip()
                                emoji = str(cmd.get("emoji") or "").strip()
                                if not target or not emoji:
                                    return "A reaction needs the message id and an emoji"
                                try:
                                    room.react(identity, target, emoji)
                                except Exception as _react_err:
                                    return f"Could not react: {describe_error(_react_err)}"

                            elif type == "rename_room":
                                title = str(cmd.get("title") or "").strip()
                                if not title:
                                    return ""
                                # The topic lives in the manifest, not in a frame: it is a
                                # property of the room rather than something somebody said,
                                # and a renamed room must not look like a message nobody
                                # wrote. Only the host may change it.
                                if not room.is_host(identity):
                                    return "Only the room's host can rename it"
                                room.store.update_manifest(topic=title[:200])
                            else:
                                text = str(cmd.get("text") or "").strip()
                                if not text:
                                    return ""
                                # A leading "@Name" is resolved by the ROOM, the one place
                                # that knows who is in it - the same call the terminal and
                                # the agent's tool make.
                                room.ingest({"kind": "say", "body": {"text": text},
                                             "to": room.addressee(text)}, identity=identity)
                            return None

                        refusal = await asyncio.get_running_loop().run_in_executor(
                            _room_lane_pool(), _act)
                        if refusal is not None:
                            if refusal is not_member:
                                await websocket.send_json(error_frame("access_denied", "Access denied", command=type))
                            elif refusal:
                                await websocket.send_json(error_frame("room_refused", refusal, command=type))
                            continue

                        # Answer with the room as it now stands, so the view repaints
                        # from the store rather than from what the browser assumed. A
                        # deleted room has no "as it stands" - the sidebar push below
                        # is the whole answer, and the view closes itself when the row
                        # goes.
                        if type != "delete_room":
                            reopened = await asyncio.get_running_loop().run_in_executor(
                                _room_lane_pool(), Room.open, wanted)
                            await _send_room_transcript(websocket, reopened, user_scope_id,
                                                        ack=write_id)

                        # Anything that changes what the SIDEBAR says has to push the
                        # sidebar. Closing takes the room out of the list and renaming
                        # changes its name, and neither reaches the browser through the
                        # transcript reply - so a closed room kept sitting there with
                        # its own farewell in it, which is precisely what it should
                        # never do. Broadcast rather than reply: the same person may
                        # have the app open twice.
                        if type in ("close_room", "delete_room", "rename_room"):
                            await manager.broadcast_to_user(user_scope_id, {
                                "type": "session_list",
                                "sessions": session_list_payload(
                                    await _sidebar_sessions(user_scope_id)),
                            })
                        if any(files_left):
                            await websocket.send_json(error_frame(
                                "room_files_left", "The room is deleted, but its shared folder "
                                "could not be removed completely. Files may still be in it, under "
                                "VAF_Projects in your Documents folder.", command=type))
                    except RoomError as e:
                        await websocket.send_json(error_frame("room_refused", str(e), command=type))
                    except Exception as e:
                        log("API", f"{type} failed: {e}", "ERROR")
                        await websocket.send_json(error_frame("room_failed", "Room action failed", command=type))

                elif type in ("accept_room_invite", "decline_room_invite"):
                    # The invitee answering at the door. Membership is exactly what
                    # they do not have yet, so the check is the INVITATION: the row
                    # the sidebar built for them, from the same function every other
                    # room command trusts. The framework does the admitting and the
                    # joining in one step (Room.accept_invitation); this only says
                    # who is answering and hands the person their new room.
                    user_scope_id = manager.get_connection_user(websocket)
                    wanted = str(cmd.get("room_id") or "")
                    try:
                        from vaf.core.a2a.room import TicketInvalid
                        from vaf import Room, RoomError
                        from vaf.core.session import _room_rows

                        # The invitation check, the answer and the account lookup are
                        # store work: on the room lane's threads (`_room_lane_pool`). None
                        # when there is no invitation to answer.
                        def _answer():
                            row = next((r for r in _room_rows(user_scope_id)
                                        if r["room_id"] == wanted and r.get("invited")), None)
                            if row is None:
                                return None
                            opened = Room.open(wanted)
                            if type == "accept_room_invite":
                                # THIS account's name, resolved the way the room commands
                                # resolve it when a person first speaks (one lookup, once).
                                from vaf.core.config import resolve_caller_username
                                display = str(resolve_caller_username(
                                    None, user_scope_id, allow_lookup=True) or "user")
                                opened.accept_invitation(user_scope_id, display=display)
                                try:
                                    from vaf.core.security_events import log_security_event
                                    log_security_event(
                                        "room_account_admitted", username=display,
                                        path=opened.room_id,
                                        detail=f"accepted the invitation from "
                                               f"{row.get('invited_by') or 'a member'}")
                                except Exception:
                                    pass
                            else:
                                opened.decline_invitation(user_scope_id)
                            return opened

                        room = await asyncio.get_running_loop().run_in_executor(
                            _room_lane_pool(), _answer)
                        if room is None:
                            await websocket.send_json(error_frame(
                                "invitation_closed", "There is no open invitation for you here", command=type))
                            continue
                        # The sidebar first: the row changes from a door into a room
                        # (or leaves the list), and the same person may have the app
                        # open twice. Then the room itself, for whoever accepted.
                        await manager.broadcast_to_user(user_scope_id, {
                            "type": "session_list",
                            "sessions": session_list_payload(
                                await _sidebar_sessions(user_scope_id)),
                        })
                        if type == "accept_room_invite":
                            reopened = await asyncio.get_running_loop().run_in_executor(
                                _room_lane_pool(), Room.open, wanted)
                            await _send_room_transcript(websocket, reopened, user_scope_id)
                        # The inviter reads the answer through the room's 3s poll;
                        # their sidebar count of members changed too, so nudge it.
                        try:
                            from vaf.core.a2a.room import owner_tenant
                            from vaf import announce_change
                            announce_change(owner_tenant(room.manifest.get("owner_scope")),
                                            "rooms_changed")
                        except Exception:
                            pass
                    except (TicketInvalid, RoomError) as e:
                        await websocket.send_json(error_frame("room_refused", str(e), command=type))
                    except Exception as e:
                        log("API", f"{type} failed: {e}", "ERROR")
                        await websocket.send_json(error_frame("room_failed", "Room action failed", command=type))

                elif type in ("invite_account", "revoke_room_invite", "room_invite_agent",
                              "room_invitation_text", "room_invite_candidates"):
                    # A member handing out, withdrawing or reading the room's
                    # invitations. Members only, and NEVER a join: looking at the
                    # invitations must not make anybody a member, which is why this
                    # is its own branch and not five more entries in the acting block
                    # above (that one joins a non-member the moment they speak).
                    user_scope_id = manager.get_connection_user(websocket)
                    wanted = str(cmd.get("room_id") or "")
                    try:
                        from vaf import Room, RoomError
                        from vaf.core.session import member_room_ids

                        # Every store read and write of this branch runs on the room
                        # lane's threads (`_room_lane_pool`); the invitation's own host
                        # choice keeps its pool (`_room_invite_pool`).
                        def _enter():
                            if wanted not in member_room_ids(user_scope_id):
                                log("API", f"Access denied: {type} for a room the user is not in")
                                return None, None
                            opened = Room.open(wanted)
                            return opened, _room_actor(opened, user_scope_id)

                        room, identity = await asyncio.get_running_loop().run_in_executor(
                            _room_lane_pool(), _enter)
                        if room is None or identity is None:
                            await websocket.send_json(error_frame("access_denied", "Access denied", command=type))
                            continue

                        if type == "room_invite_candidates":
                            _role = manager.get_connection_user_role(websocket)
                            await websocket.send_json(await _room_invite_candidates(
                                room, user_scope_id,
                                is_admin=is_admin_identity(_role, user_scope_id)))
                            continue

                        if type == "invite_account":
                            account = str(cmd.get("account") or "").strip()
                            if not account:
                                continue
                            try:
                                ttl = int(float(cmd.get("ttl") or 3600))
                            except (TypeError, ValueError):
                                ttl = 3600
                            ttl = max(300, min(ttl, 7 * 86400))
                            from vaf.core.config import (resolve_caller_username,
                                                         scope_id_for_username)
                            # A database round trip: off the loop, like every other
                            # blocking lookup the handlers make.
                            scope = await asyncio.get_running_loop().run_in_executor(
                                None, scope_id_for_username, account)
                            if not scope:
                                await websocket.send_json(error_frame(
                                    "unknown_account", f"There is no account called '{account}'", command=type))
                                continue
                            if str(scope) == str(user_scope_id):
                                await websocket.send_json(error_frame("own_account", "That is your own account", command=type))
                                continue
                            # The first invitation OPENS a one-account room to other
                            # accounts. The browser warned before the click (the
                            # panel's note), so this is the decision the note named
                            # and not a side effect: the room's host does it here, in
                            # one place, and the framework refuses everybody else.
                            def _invite():
                                if not room.manifest.get("multi_scope"):
                                    room.open_to_accounts(identity)
                                invitation_row = room.invite_account(
                                    identity, scope, display=account, ttl_s=float(ttl))
                                try:
                                    from vaf.core.user_notifications import announce_room_invitation
                                    announce_room_invitation(
                                        room, invitation_row, inviter_scope=user_scope_id,
                                        invitee_scope=scope,
                                        inviter_name=str(resolve_caller_username(
                                            None, user_scope_id, allow_lookup=True) or ""))
                                except Exception:
                                    pass

                            await asyncio.get_running_loop().run_in_executor(
                                _room_lane_pool(), _invite)
                        elif type == "revoke_room_invite":
                            await asyncio.get_running_loop().run_in_executor(
                                _room_lane_pool(), room.revoke_invitation, identity,
                                str(cmd.get("invitation_id") or ""))
                        elif type == "room_invite_agent":
                            from vaf import room_invitation as invitation
                            display = str(cmd.get("display") or "guest").strip() or "guest"
                            try:
                                ttl = int(float(cmd.get("ttl") or 3600))
                            except (TypeError, ValueError):
                                ttl = 3600
                            ttl = max(300, min(ttl, 7 * 86400))
                            # Off the loop, like the account lookup above: choosing the
                            # host may look names up (ssl_utils.room_host_choice, bounded
                            # but not instant), and every connection shares this loop. On
                            # a pool of its own, not the default executor (see the pool).
                            minted = await asyncio.get_running_loop().run_in_executor(
                                _room_invite_pool(),
                                lambda: invitation(room, identity, display=display[:60],
                                                   ttl_s=float(ttl)))
                            await websocket.send_json({
                                "type": "room_invitation",
                                "roomId": room.room_id,
                                "invitation": {
                                    "id": minted["ticket"], "display": minted["display"],
                                    "role": minted["role"],
                                    "expiresAt": time.time() + float(minted["expires_in"]),
                                    "briefing": minted["briefing"],
                                },
                            })
                        elif type == "room_invitation_text":
                            from vaf.core.a2a.invite import invitation_text
                            invitation_id = str(cmd.get("invitation_id") or "")
                            listed = await asyncio.get_running_loop().run_in_executor(
                                _room_lane_pool(), room.invitations, identity)
                            record = next((r for r in listed if r["id"] == invitation_id), None)
                            if record is None:
                                await websocket.send_json(error_frame(
                                    "invitation_closed", "That invitation is not open any more", command=type))
                                continue
                            try:
                                # Off the loop for the same reason as the minting above.
                                text = await asyncio.get_running_loop().run_in_executor(
                                    _room_invite_pool(), invitation_text, room, record)
                            except ValueError as _text_err:
                                await websocket.send_json(error_frame("room_refused", str(_text_err), command=type))
                                continue
                            await websocket.send_json({
                                "type": "room_invitation",
                                "roomId": room.room_id,
                                "invitation": {
                                    "id": record["id"], "display": record["display"],
                                    "role": "peer" if room.kind == "round" else "worker",
                                    "expiresAt": record["expires_at"],
                                    "briefing": text,
                                },
                            })
                            continue

                        # The panel repaints from the store, exactly as the acting
                        # commands do: the invitation list rides in the transcript.
                        reopened = await asyncio.get_running_loop().run_in_executor(
                            _room_lane_pool(), Room.open, wanted)
                        await _send_room_transcript(websocket, reopened, user_scope_id)
                    except RoomError as e:
                        await websocket.send_json(error_frame("room_refused", str(e), command=type))
                    except Exception as e:
                        log("API", f"{type} failed: {e}", "ERROR")
                        await websocket.send_json(error_frame("room_failed", "Room action failed", command=type))

                elif type == "load_session":
                    sid = cmd.get("id")
                    user_scope_id = manager.get_connection_user(websocket)
                    # Before the load: a turn stored and gone from the record while the chat is
                    # read is recognised by it (_open_chat_view). Ids only, used for nothing else.
                    seen = manager.live_view.turn_ids(sid)
                    try:
                        # 1. Load from disk + verify ownership before subscribing (strict, role-aware gate).
                        allowed, loaded = _ws_session_owner_ok(websocket, sid)
                        if not allowed:
                            log("API", f"Access denied: load_session {sid} does not belong to user {user_scope_id}")
                            await websocket.send_json(error_frame("access_denied", "Access denied", command=type))
                            continue
                        if loaded is None:
                            loaded = session_mgr.load(sid)

                        # 2. Its history and its live record, and the connection on this chat.
                        loaded, _history_frame = await _open_chat_view(websocket, sid, loaded, seen)
                        frontend_messages = _history_frame["messages"]

                        # 3. Push command to the runner to switch session, with the connection's
                        # scope: a loop that serves one person tells by it whose chat the
                        # command names. Behind the chat: a refused load does not move the
                        # runner, and a command that cannot be queued does not cost the chat.
                        try:
                            from vaf.core.task_queue import enqueue_system_command
                            enqueue_system_command(f"LOAD_SESSION:{sid}", user_scope_id=user_scope_id)
                        except Exception as e:
                            append_domain_log("webui", f"LOAD_SESSION:{sid} not queued: {_why(e)}")

                        # 4. Send initial estimated stats (so UI is not empty)
                        try:
                            # Estimate based on loaded history
                            total_chars = sum(len(str(m.get("content", ""))) for m in frontend_messages)
                            est_tokens = total_chars // 3  # Rough estimate

                            # Get max context from config
                            cfg = Config.load()
                            max_ctx = cfg.get("n_ctx", 8192)
                            is_api = cfg.get("provider", "local") != "local"

                            if is_api and max_ctx <= 16384:
                                max_ctx = 128000

                            stats = {
                                "used": est_tokens,
                                "total": max_ctx,
                                "percent": round((est_tokens / max_ctx) * 100, 1) if max_ctx else 0.0,
                                "api": is_api
                            }
                            # With the chat: 0 for an empty one is its size, and without a
                            # chat it would mean "the window alone".
                            await websocket.send_json({
                                "type": "stats",
                                "sessionId": sid,
                                "stats": stats
                            })
                        except Exception as e:
                            print(f"[WebServer] Stats estimation error: {e}")

                        # 5. Send context_status with persisted user_turn_count so the
                        #    compaction progress bar is correct immediately after load/restart.
                        try:
                            from vaf.core.config import Config as _Cfg
                            _compaction_interval = int(_Cfg.get("memory_compaction_interval", 15))
                            _runtime = getattr(loaded, "runtime_state", None) or {}
                            _user_turn_count = _runtime.get("user_turn_count", 0)
                            if _user_turn_count == 0:
                                # Fallback: count from saved messages
                                _user_turn_count = sum(
                                    1 for m in loaded.messages
                                    if (m.get("role") if isinstance(m, dict) else getattr(m, "role", None)) == "user"
                                )
                            await websocket.send_json({
                                "type": "context_status",
                                "sessionId": sid,
                                "stats": {
                                    "user_turn_count": _user_turn_count,
                                    "compaction_interval": _compaction_interval,
                                    "compaction_progress": round((_user_turn_count % _compaction_interval) / _compaction_interval * 100) if _compaction_interval else 0,
                                    "message_count": len(loaded.messages),
                                }
                            })
                        except Exception as e:
                            print(f"[WebServer] context_status on load error: {e}")

                    except Exception as e:
                        # Only past the gate: for an administrator, or for the account that was
                        # just recognised as the owner. Everybody else got `access_denied`,
                        # which says neither whether the chat exists nor whether it is intact.
                        # The reason goes to the log alone, it can hold a path.
                        append_domain_log("webui", f"load_session {sid} failed: {_why(e)}")
                        if isinstance(e, _NoLongerAllowed):
                            await websocket.send_json(error_frame("access_denied", "Access denied", command=type))
                        elif isinstance(e, FileNotFoundError) and not _chat_file_exists(sid):
                            await websocket.send_json(error_frame(
                                "not_found", "This chat does not exist any more.", command=type))
                        else:
                            await websocket.send_json(error_frame("failed", CHAT_UNREADABLE, command=type))

                elif type == "delete_session":
                    sid = cmd.get("id")
                    if not sid:
                        continue
                    user_scope_id = manager.get_connection_user(websocket)
                    allowed, loaded = _ws_session_owner_ok(websocket, sid)
                    if not allowed:
                        log("API", f"Access denied: delete_session {sid} not owned by {user_scope_id}")
                        await websocket.send_json(error_frame("access_denied", "Access denied", command=type))
                        continue
                    # WHETHER TO ASK IS DECIDED HERE, not in the browser.
                    #
                    # The sidebar row is a cached copy and nothing refreshes it
                    # after a turn - no session_list is pushed when a chat gains
                    # messages - so a chat that filled up while the list stood
                    # still went on reporting zero, and the trash icon skipped its
                    # dialog for it. That is the one guess in the product that
                    # destroys something when it is wrong (live incident: a full
                    # conversation deleted with no dialog and no archive).
                    #
                    # `confirmed` is the browser reporting that a person read the
                    # dialog; without it the RECORD has to be untouched, judged by
                    # the framework's one definition. A record that cannot be read
                    # (an admin clearing a corrupt file) counts as not untouched:
                    # being unable to prove a chat is empty must never read as
                    # "it is empty". No title is logged here - a chat name is user
                    # text, and this branch has no encoding-safe printer.
                    if (not bool(cmd.get("confirmed"))
                            and _session_record_exists(sid)
                            and not (loaded is not None and loaded.is_untouched())):
                        await websocket.send_json({
                            "type": "session_delete_result",
                            "id": sid, "deleted": False, "needsConfirm": True,
                        })
                        continue
                    # Archive-then-delete, in that order and never both: archiving
                    # MOVES the file, so a delete afterwards would have nothing to
                    # remove - and if the move failed we must still delete rather
                    # than silently leave a chat the user asked to be gone.
                    #
                    # No await between the check above and the removal: another connection
                    # could fill the chat in between. Only what follows the removal waits in a
                    # thread, discarding the chat's drafts, which opens the message and the
                    # mail store.
                    gone = False
                    afterwards = []
                    if bool(cmd.get("archive")):
                        if not session_mgr.archive(sid, user_scope_id=user_scope_id):
                            gone = session_mgr.delete(sid, later=afterwards.append)
                        else:
                            gone = True          # the move IS the removal
                    else:
                        gone = session_mgr.delete(sid, later=afterwards.append)
                    for step in afterwards:
                        await asyncio.to_thread(step)
                    if gone:
                        manager.live_view.forget(sid)
                    # The answer goes out BEFORE the list. The browser decides where
                    # to go next from the row it is about to lose - its title, and
                    # whether it was a thinking run - and the broadcast below takes
                    # that row out of its hands.
                    await websocket.send_json({
                        "type": "session_delete_result",
                        "id": sid, "deleted": bool(gone), "needsConfirm": False,
                    })
                    # Broadcast update ONLY to this user's connections
                    web_sessions = await _sidebar_sessions(user_scope_id)
                    await manager.broadcast_to_user(user_scope_id, {
                        "type": "session_list",
                        "sessions": session_list_payload(web_sessions)
                    })

                elif type == "hide_session":
                    sid = cmd.get("id")
                    if not sid:
                        continue
                    user_scope_id = manager.get_connection_user(websocket)
                    allowed, loaded = _ws_session_owner_ok(websocket, sid)
                    if not allowed:
                        log("API", f"Access denied: hide_session {sid} not owned by {user_scope_id}")
                        await websocket.send_json(error_frame("access_denied", "Access denied", command=type))
                        continue
                    # A thinking run leaves the list the same way a chat leaves the
                    # store, so it is asked about the same way. Hiding keeps the
                    # record (the age-based sweep removes it later), but from the
                    # sidebar it is just as gone, and the row this decision used to
                    # be taken from is just as stale.
                    if (not bool(cmd.get("confirmed"))
                            and _session_record_exists(sid)
                            and not (loaded is not None and loaded.is_untouched())):
                        await websocket.send_json({
                            "type": "session_delete_result",
                            "id": sid, "deleted": False, "needsConfirm": True,
                        })
                        continue
                    hidden = bool(session_mgr.hide(sid))
                    if hidden:
                        manager.live_view.forget(sid)
                    await websocket.send_json({
                        "type": "session_delete_result",
                        "id": sid, "deleted": hidden, "needsConfirm": False,
                    })
                    if hidden:
                        web_sessions = await _sidebar_sessions(user_scope_id)
                        await manager.broadcast_to_user(user_scope_id, {
                            "type": "session_list",
                            "sessions": session_list_payload(web_sessions)
                        })

                elif type == "new_session":
                    user_scope_id = manager.get_connection_user(websocket)
                    # Push command to main loop to create new session
                    from vaf.core.task_queue import enqueue_system_command
                    enqueue_system_command("NEW_SESSION", user_scope_id=user_scope_id)
                    
                    # Create new session object AND SAVE IT IMMEDIATELY (temp, main loop will take over)
                    new_sess = session_mgr.new(user_scope_id=user_scope_id)
                    session_mgr.save(new_sess)
                    
                    # Subscribe this connection to the new session for scoped updates
                    manager.subscribe_to_session(websocket, new_sess.id)
                    
                    # Refresh list
                    web_sessions = await _sidebar_sessions(user_scope_id)
                    await websocket.send_json({
                        "type": "session_list",
                        "sessions": session_list_payload(web_sessions)
                    })
                    # Clear frontend chat
                    await websocket.send_json({
                        "type": "history_update",
                        "messages": [],
                        "sessionId": new_sess.id
                    })

                elif type == "rename_session":
                    sid = cmd.get("id")
                    new_name = cmd.get("newName")
                    user_scope_id = manager.get_connection_user(websocket)
                    if sid and new_name:
                        allowed, _ = _ws_session_owner_ok(websocket, sid)
                        if not allowed:
                            log("API", f"Access denied: rename_session {sid} not owned by {user_scope_id}")
                            await websocket.send_json(error_frame("access_denied", "Access denied", command=type))
                            continue
                        session_mgr.rename(sid, new_name)
                        # Notify Main Loop to update in-memory object
                        from vaf.core.task_queue import enqueue_system_command
                        enqueue_system_command(f"RENAME_SESSION:{sid}:{new_name}",
                                               user_scope_id=user_scope_id)
                        
                        # Broadcast update ONLY to this user's connections
                        web_sessions = await _sidebar_sessions(user_scope_id)
                        await manager.broadcast_to_user(user_scope_id, {
                            "type": "session_list",
                            "sessions": session_list_payload(web_sessions)
                        })

                elif type == "get_config":
                    # Send config to frontend; non-admins get scoped view (only their own connections)
                    user_scope_id = manager.get_connection_user(websocket) if manager else None
                    stored_role = manager.get_connection_user_role(websocket) if manager else None
                    is_admin = is_admin_identity(stored_role, user_scope_id)
                    role = "admin" if is_admin else "user"
                    full_cfg = Config.load()
                    cfg = Config.config_for_user(
                        full_cfg, str(user_scope_id) if user_scope_id else None, role,
                        username=manager.get_connection_username(websocket) if manager else None)
                    await websocket.send_json({
                        "type": "config_update",
                        "config": cfg
                    })

                elif type == "get_maintenance_status":
                    # Late-joiner snapshot: a client connecting mid-job has
                    # missed every pushed maintenance_progress frame.
                    from vaf.harness.web_interface import maintenance_snapshot_frame
                    await websocket.send_json(maintenance_snapshot_frame())

                elif type == "get_models":
                    # Scan models directory for .gguf files
                    # Use absolute path based on project root (parent of 'vaf' package)
                    # harness/web_server.py -> harness/ -> vaf/ -> VAF/ -> VAF/models
                    project_root = Path(__file__).parent.parent.parent
                    models_dir = project_root / "models"
                    # print(f"[DEBUG] Looking for models in: {models_dir}")
                    models = []
                    if models_dir.exists():
                        from vaf.core.backend import is_selectable_model
                        models = [f.name for f in models_dir.glob("*.gguf")
                                  if is_selectable_model(f.name)]
                        # print(f"[DEBUG] Found models: {models}")
                    else:
                        # print(f"[DEBUG] Models directory not found at {models_dir}")
                        pass
                    
                    await websocket.send_json({
                        "type": "models_list",
                        "models": models
                    })

                elif type == "get_model_preview":
                    repo_id = (cmd.get("repo_id") or "").strip()
                    if not repo_id:
                        await websocket.send_json({
                            "type": "model_preview",
                            "repo_id": "",
                            "error": "repo_id is required (e.g. Nanbeige/Nanbeige4.1-3B)",
                            "code": "invalid_command"
                        })
                    else:
                        try:
                            from huggingface_hub import HfApi
                            try:
                                from huggingface_hub import ModelCard
                            except ImportError:
                                ModelCard = None
                            api = HfApi()
                            model_info = api.model_info(repo_id=repo_id, files_metadata=True)
                            siblings = getattr(model_info, "siblings", [])
                            gguf_files = []
                            for f in siblings:
                                rfilename = getattr(f, "rfilename", f) if not isinstance(f, str) else f
                                if isinstance(rfilename, str) and rfilename.endswith(".gguf"):
                                    size_bytes = getattr(f, "size", None) or 0
                                    gguf_files.append({"filename": rfilename, "size_bytes": size_bytes})
                            gguf_files.sort(key=lambda x: x["size_bytes"])
                            card_content = None
                            if ModelCard is not None:
                                try:
                                    card = ModelCard.load(repo_id)
                                    card_content = getattr(card, "content", None) or getattr(card, "text", None) or ""
                                except Exception:
                                    pass
                            if not gguf_files:
                                try:
                                    all_files = api.list_repo_files(repo_id=repo_id)
                                    gguf_from_list = [p for p in all_files if isinstance(p, str) and p.endswith(".gguf")]
                                    if gguf_from_list:
                                        gguf_files = [{"filename": p, "size_bytes": 0} for p in gguf_from_list]
                                except Exception:
                                    pass
                                if not gguf_files:
                                    await websocket.send_json({
                                        "type": "model_preview",
                                        "repo_id": repo_id,
                                        "error": f"No GGUF files found in {repo_id}. This repo may be a base model (safetensors only). Try a GGUF repo instead, e.g. search on Hugging Face for \"<model name> GGUF\".",
                                        "code": "not_found",
                                        "gguf_files": []
                                    })
                                else:
                                    await websocket.send_json({
                                        "type": "model_preview",
                                        "repo_id": repo_id,
                                        "card_content": card_content,
                                        "gguf_files": gguf_files
                                    })
                            else:
                                await websocket.send_json({
                                    "type": "model_preview",
                                    "repo_id": repo_id,
                                    "card_content": card_content,
                                    "gguf_files": gguf_files
                                })
                        except Exception as e:
                            await websocket.send_json({
                                "type": "model_preview",
                                "repo_id": repo_id,
                                "error": describe_error(e),
                                "code": "failed",
                                "gguf_files": []
                            })

                elif type == "download_model":
                    repo_id = (cmd.get("repo_id") or "").strip()
                    filename = (cmd.get("filename") or "").strip() or None
                    # The machine's model folder, filled from any repository the client names:
                    # disk and bandwidth of the whole installation, so an admin's decision like
                    # every other model setting.
                    if not (manager and manager.connection_is_admin(websocket)):
                        await websocket.send_json({
                            "type": "model_download_done",
                            "success": False,
                            "error": "Admin permission required to download models.",
                            "code": "admin_required",
                            "models": []
                        })
                    elif not repo_id:
                        await websocket.send_json({
                            "type": "model_download_done",
                            "success": False,
                            "error": "repo_id is required (e.g. Nanbeige/Nanbeige4.1-3B)",
                            "code": "invalid_command",
                            "models": []
                        })
                    elif not _inference_profile.local_inference_allowed():
                        # A model downloaded by hand is a model too (inference_profile = api).
                        await websocket.send_json({
                            "type": "model_download_done",
                            "success": False,
                            "error": _inference_profile.refusal("downloading a local model"),
                            "code": "unavailable",
                            "models": []
                        })
                    else:
                        project_root = Path(__file__).parent.parent.parent
                        models_dir = project_root / "models"
                        progress_queue: queue.Queue = queue.Queue()
                        cancel_event = threading.Event()
                        ws_id = id(websocket)
                        _active_model_download_cancels[ws_id] = cancel_event

                        _profile_guard = _inference_profile.download_guard()

                        def make_progress_tqdm(pq: queue.Queue, ce: threading.Event):
                            class ProgressTqdm:
                                def __init__(self, total=None, **kwargs):
                                    self.n = 0
                                    self.total = total or 0
                                    self._pq = pq
                                    self._ce = ce
                                    self._start = time.time()
                                def update(self, n=1):
                                    self.n += n
                                    if self._ce.is_set():
                                        raise InterruptedError("Download cancelled")
                                    _profile_guard()
                                    if self.total and self._pq is not None:
                                        pct = 100.0 * self.n / self.total
                                        elapsed = time.time() - self._start
                                        speed = self.n / elapsed if elapsed > 0 else 0
                                        if speed >= 1024 * 1024:
                                            speed_str = f"{speed / (1024 * 1024):.2f} MB/s"
                                        else:
                                            speed_str = f"{speed / 1024:.2f} KB/s"
                                        try:
                                            self._pq.put_nowait({
                                                "bytes_done": self.n, "bytes_total": self.total,
                                                "progress_pct": round(pct, 2), "speed_str": speed_str
                                            })
                                        except queue.Full:
                                            pass
                                def close(self): pass
                                def __enter__(self): return self
                                def __exit__(self, *a): return None
                            return ProgressTqdm

                        def _do_download() -> tuple[bool, str | None, list]:
                            try:
                                from huggingface_hub import HfApi, hf_hub_download
                                models_dir.mkdir(parents=True, exist_ok=True)
                                api = HfApi()
                                tqdm_class = make_progress_tqdm(progress_queue, cancel_event)
                                if not filename:
                                    try:
                                        model_info = api.model_info(repo_id=repo_id, files_metadata=True)
                                        siblings = getattr(model_info, "siblings", [])
                                    except Exception:
                                        siblings = []
                                        for f in api.list_repo_files(repo_id=repo_id):
                                            class _F:
                                                rfilename = f
                                                size = 0
                                            siblings.append(_F())
                                    gguf = [f for f in siblings if (getattr(f, "rfilename", f) if not isinstance(f, str) else f).endswith(".gguf")]
                                    if not gguf:
                                        return False, f"No GGUF files in {repo_id}", []
                                    gguf.sort(key=lambda x: getattr(x, "size", 0) or 0)
                                    chosen = gguf[0]
                                    fname = getattr(chosen, "rfilename", chosen) if not isinstance(chosen, str) else chosen
                                    hf_hub_download(repo_id=repo_id, filename=fname, local_dir=str(models_dir), tqdm_class=tqdm_class)
                                else:
                                    hf_hub_download(repo_id=repo_id, filename=filename, local_dir=str(models_dir), tqdm_class=tqdm_class)
                                from vaf.core.backend import is_selectable_model
                                new_models = [f.name for f in models_dir.glob("*.gguf")
                                              if is_selectable_model(f.name)]
                                return True, None, new_models
                            except InterruptedError as e:
                                return False, describe_error(e) or "Download cancelled", []
                            except Exception as e:
                                return False, describe_error(e), []

                        async def run_download():
                            nonlocal progress_queue, ws_id
                            download_task = asyncio.create_task(asyncio.to_thread(_do_download))

                            async def drain_progress():
                                while not download_task.done():
                                    await asyncio.sleep(0.2)
                                    while True:
                                        try:
                                            msg = progress_queue.get_nowait()
                                            await websocket.send_json({
                                                "type": "model_download_progress",
                                                "progress_pct": msg.get("progress_pct"),
                                                "bytes_done": msg.get("bytes_done"),
                                                "bytes_total": msg.get("bytes_total"),
                                                "speed_str": msg.get("speed_str")
                                            })
                                        except queue.Empty:
                                            break
                                # Final drain
                                while True:
                                    try:
                                        msg = progress_queue.get_nowait()
                                        await websocket.send_json({
                                            "type": "model_download_progress",
                                            "progress_pct": msg.get("progress_pct"),
                                            "bytes_done": msg.get("bytes_done"),
                                            "bytes_total": msg.get("bytes_total"),
                                            "speed_str": msg.get("speed_str")
                                        })
                                    except queue.Empty:
                                        break

                            drain_task = asyncio.create_task(drain_progress())
                            try:
                                success, err, new_models = await download_task
                            except Exception as e:
                                success, err, new_models = False, describe_error(e), []
                            finally:
                                _active_model_download_cancels.pop(ws_id, None)
                                drain_task.cancel()
                                try:
                                    await drain_task
                                except asyncio.CancelledError:
                                    pass
                            try:
                                await websocket.send_json({
                                    "type": "model_download_done",
                                    "success": success,
                                    "error": err,
                                    "code": None if success else "failed",
                                    "models": new_models
                                })
                            except Exception:
                                pass

                        asyncio.create_task(run_download())

                elif type == "cancel_model_download":
                    cancel_model_download(id(websocket),
                                          bool(manager and manager.connection_is_admin(websocket)))

                elif type == "get_api_models":
                    # Fetch available models from API providers. The discovery
                    # URL + auth kind come from the provider registry (single
                    # source of truth, includes the config-overridable Veyllo
                    # base); the response FILTERING below stays provider-specific.
                    provider = cmd.get("provider", "openai")
                    api_key = cmd.get("api_key", "")
                    # The stored key, when the client sends none. The client USED to send
                    # one because the form field carried it - but since keys moved into the
                    # encrypted store the field is empty by design (the value never travels
                    # to the browser), so a payload key only exists while the user is
                    # typing a new one. Without this fallback, "fetch models" refused for
                    # every already-configured provider.
                    if not str(api_key or "").strip():
                        try:
                            from vaf.core.api_keys import resolve_api_key
                            api_key = resolve_api_key(provider)
                        except Exception:                    # noqa: BLE001 - unreadable store = no key here
                            api_key = ""
                    models = []

                    try:
                        from vaf.core.provider_registry import models_discovery

                        disc = models_discovery(provider)
                        # None = no remote listing for this provider (e.g. local):
                        # keep today's empty-result behavior.
                        if disc is not None and api_key:
                            url, auth = disc
                            headers = {}
                            params = {}
                            if auth == "bearer":
                                headers["Authorization"] = f"Bearer {api_key}"
                            elif auth == "x-api-key":
                                headers["X-Api-Key"] = api_key
                                headers["anthropic-version"] = "2023-06-01"
                            elif auth == "query-key":
                                params["key"] = api_key
                            if provider == "google":
                                params["pageSize"] = 1000
                            import httpx
                            async with httpx.AsyncClient() as client:
                                resp = await client.get(
                                    url,
                                    headers=headers,
                                    params=params,
                                    timeout=10.0
                                )
                                if resp.status_code == 200:
                                    data = resp.json()
                                    if provider == "openai":
                                        # Filter to chat models only
                                        models = sorted([
                                            m["id"] for m in data.get("data", [])
                                            if "gpt" in m["id"] or "o1" in m["id"] or "o3" in m["id"]
                                        ])
                                    elif provider == "google":
                                        raw_models = data.get("models", [])
                                        unique_models = []
                                        for model in raw_models:
                                            methods = model.get("supportedGenerationMethods", [])
                                            if "generateContent" not in methods:
                                                continue
                                            model_id = model.get("baseModelId") or model.get("name", "")
                                            if model_id.startswith("models/"):
                                                model_id = model_id.split("/", 1)[1]
                                            if model_id and model_id not in unique_models:
                                                unique_models.append(model_id)
                                        models = sorted(unique_models)
                                    elif provider == "deepseek":
                                        models = [m["id"] for m in data.get("data", [])]
                                    elif provider == "openrouter":
                                        models = [m["id"] for m in data.get("data", [])][:50]  # Limit
                                    else:
                                        # anthropic, veyllo and any future
                                        # OpenAI-compatible provider: plain id list.
                                        models = [m["id"] for m in data.get("data", []) if m.get("id")]
                                        if provider == "veyllo":
                                            # /v1/models also lists veyllo-transcribe (STT); keep chat only.
                                            from vaf.core.provider_registry import is_veyllo_chat_model
                                            models = [mid for mid in models if is_veyllo_chat_model(mid)]
                    except Exception as e:
                        log("WebServer", f"Failed to fetch models for {provider}: {e}")
                    
                    await websocket.send_json({
                        "type": "api_models_list",
                        "provider": provider,
                        "models": models
                    })

                elif type == "save_config":
                    new_config = cmd.get("config")
                    user_scope_id = manager.get_connection_user(websocket) if manager else None
                    stored_role = manager.get_connection_user_role(websocket) if manager else None
                    is_admin = is_admin_identity(stored_role, user_scope_id)
                    try:
                        # Not an object (a list of [key, value] pairs became one in
                        # `dict(body)` and skipped every strip below), null, nested deeper
                        # than any config value, or holding text UTF-8 cannot encode;
                        # PATCH answers these with 422. In a thread, as the save below: both
                        # walk the whole body, and everybody's socket runs on this loop.
                        await asyncio.to_thread(Config.require_save_body, new_config, is_admin=is_admin)
                    except (TypeError, ValueError) as e:
                        await websocket.send_json({
                            "type": "config_saved",
                            "status": "error",
                            "error": f"Settings not saved: {e}.",
                            "code": "invalid_command",
                            "requires_refresh": False,
                        })
                        continue
                    if new_config:
                        _save_name = manager.get_connection_username(websocket) if manager else None
                        try:
                            existing, merged = await asyncio.to_thread(lambda: Config.apply_settings_save(
                                new_config, user_scope_id=user_scope_id, is_admin=is_admin,
                                username=_save_name, checked=True))
                        except OSError as e:
                            # config.json cannot be read or written now: answered as below.
                            log("WebServer", f"Config save refused: {e}")
                            await websocket.send_json({
                                "type": "config_saved",
                                "status": "error",
                                "error": f"Settings not saved: {describe_error(e)}",
                                "code": "failed",
                                "requires_refresh": False,
                            })
                            continue
                        except Exception as e:  # noqa: BLE001 - answered below, never raised
                            # A credential the key ring refused (channel_secrets refuses to
                            # save around it, so config.json keeps the only copy). No setting is
                            # saved, and the client hears so: an exception here would end
                            # this whole socket, and the page would keep showing the change
                            # as if it had landed.
                            log("WebServer", f"Config save refused: {e}")
                            await websocket.send_json({
                                "type": "config_saved",
                                "status": "error",
                                "error": describe_error(e),
                                "code": "failed",
                                "requires_refresh": False,
                            })
                            continue
                        provider_changed = existing.get("provider") != merged.get("provider")

                        # Prefetch the dedicated voice GGUF when the user (admin) picks the
                        # local voice lane, so the recommended Gemma default is fetched at
                        # selection instead of only lazily at the first call. Download-only
                        # (no server swap - the live server may hold the MAIN model here);
                        # the helper no-ops when the file is already present. Non-admin saves
                        # cannot change voice_agent_* keys, so voice_changed stays False.
                        try:
                            voice_local = merged.get("voice_agent_provider") == "local"
                            voice_changed = (
                                existing.get("voice_agent_provider") != merged.get("voice_agent_provider")
                                or existing.get("voice_agent_model") != merged.get("voice_agent_model")
                            )
                            if voice_local and voice_changed:
                                from vaf.core import voice_model as _vvm
                                _vvm.ensure_voice_model_downloaded_async()
                        except Exception as e:
                            log("WebServer", f"Voice model prefetch failed: {e}")

                        try:
                            if "tray_autostart" in merged:
                                from vaf.core.platform import Platform
                                Platform.set_tray_autostart(bool(merged.get("tray_autostart")))
                        except Exception as e:
                            log("WebServer", f"Tray autostart update failed: {e}")

                        # Use TaskQueue for commands (headless_runner only reads from TaskQueue)
                        # Priority 1 so RELOAD_CONFIG is processed before any pending chat (priority 10)
                        from vaf.core.task_queue import enqueue_system_command
                        enqueue_system_command("RELOAD_CONFIG", priority=1)
                        await websocket.send_json({
                            "type": "config_saved",
                            "status": "success",
                            "requires_refresh": provider_changed
                        })

                elif type == "get_autosuggest":
                    autosuggest_task = _ask_autosuggest(
                        autosuggest_task, websocket, manager.get_connection_user(websocket),
                        cmd.get("text"))
                
                elif type == "artifact_edit":
                    session_id = cmd.get("sessionId") or manager.get_session_for_connection(websocket)
                    user_scope_id = manager.get_connection_user(websocket)
                    if not session_id:
                        # Use user-scoped default to prevent crosstalk
                        session_id = default_session_id(user_scope_id)
                    allowed, _ = _ws_session_owner_ok(websocket, session_id, allow_missing=True)
                    if not allowed:
                        log("API", f"Access denied: artifact_edit {session_id} not owned by {user_scope_id}")
                        # The chat the save was for (the id the client sent): a page saves for
                        # chats it has left, and marks the answer on that chat alone.
                        await websocket.send_json(error_frame("access_denied", "Access denied", command=type,
                                                              sessionId=session_id))
                        continue
                    file = cmd.get("file", "")
                    code = cmd.get("code", "")
                    source = cmd.get("source", "web")
                    try:
                        from datetime import datetime
                        updated_at = datetime.now().isoformat()
                        loaded = session_mgr.load(session_id)
                        loaded.update_runtime_state("artifact", {
                            "file": file,
                            "code": code,
                            "updatedAt": updated_at,
                            "source": source
                        })
                        session_mgr.save(loaded, sync_state=False)
                    except Exception as e:
                        # Answered, not only logged: the page says "Saving" until a save is
                        # echoed or refused, so an unanswered failure would keep it there.
                        log("WebServer", f"Artifact update failed: {e}")
                        await websocket.send_json(error_frame("failed", "The artifact could not be saved", command=type,
                                                              sessionId=session_id))
                    else:
                        # The save happened; a failed echo is only logged (the next load
                        # sends the stored artifact).
                        try:
                            await manager.broadcast_to_session(session_id, {
                                "type": "artifact_update",
                                "file": file,
                                "code": code,
                                "updatedAt": updated_at,
                                "source": source
                            })
                        except Exception as e:
                            log("WebServer", f"Artifact broadcast failed: {e}")

                elif type == "contact_reply_decision":
                    reply_id = cmd.get("replyId")
                    decision = cmd.get("decision")
                    if not reply_id or decision not in ("approve", "reject"):
                        await websocket.send_json({"type": "contact_reply_result", "ok": False, "error": "missing replyId or decision", "code": "invalid_command", "replyId": reply_id or ""})
                    else:
                        try:
                            from vaf.core.contact_reply_pending import get_and_remove
                            payload = get_and_remove(reply_id)
                            if not payload:
                                await websocket.send_json({"type": "contact_reply_result", "ok": False, "error": "expired", "code": "not_found", "replyId": reply_id})
                            elif decision == "approve":
                                src = payload.get("source")
                                text = payload.get("text") or "[No reply text]"
                                if src == "telegram":
                                    from vaf.core.telegram_reply import send_telegram_reply
                                    send_telegram_reply(str(payload["chat_id_or_jid"]), text)
                                    await websocket.send_json({"type": "contact_reply_result", "ok": True, "decision": "approve", "replyId": reply_id})
                                elif src == "whatsapp":
                                    from vaf.core.whatsapp_reply import send_whatsapp_reply
                                    # Unreachable today: contact_reply_pending.store_pending has no
                                    # caller. Its payload carries no scope; a writer wired up later
                                    # must store the account's scope and pass it here as
                                    # user_scope_id, which holds the send to that account's process
                                    # (whatsapp_bridge._process_for) and its reply check.
                                    send_whatsapp_reply(payload.get("username") or "admin", str(payload["chat_id_or_jid"]), text)
                                    await websocket.send_json({"type": "contact_reply_result", "ok": True, "decision": "approve", "replyId": reply_id})
                                else:
                                    await websocket.send_json({"type": "contact_reply_result", "ok": False, "error": "unknown source", "code": "failed", "replyId": reply_id})
                            else:
                                await websocket.send_json({"type": "contact_reply_result", "ok": True, "decision": "reject", "replyId": reply_id})
                        except Exception as e:
                            log("WebServer", f"contact_reply_decision failed: {e}")
                            await websocket.send_json({"type": "contact_reply_result", "ok": False, "error": describe_error(e)[:200], "code": "failed", "replyId": reply_id})

                elif type == "speaker_confirm_reply":
                    # Web-card answer to a speaker confirmation (yes / no /
                    # no+name). Ownership: the reply only applies to the
                    # PENDING RECORD OF THIS CONNECTION'S OWN SCOPE - a name
                    # answer writes into the voice DB, so this is fail-closed
                    # on the connection identity, never on client-sent ids.
                    try:
                        from vaf.core import speaker_confirm as _scr
                        from vaf.core.config import get_local_admin_scope_id as _glas
                        _scope_r = str(manager.get_connection_user(websocket) or _glas())
                        _answer = cmd.get("answer")
                        _name_r = (cmd.get("name") or "").strip() or None
                        if _answer not in ("yes", "no"):
                            await websocket.send_json({
                                "type": "speaker_confirm_result", "ok": False,
                                "error": "bad answer", "code": "invalid_command", "confirmId": cmd.get("confirmId") or "",
                            })
                        else:
                            loop = asyncio.get_running_loop()
                            _res = await loop.run_in_executor(
                                None, lambda: _scr.resolve(
                                    _scope_r, _answer,
                                    _name_r if _answer == "no" else None,
                                    confirm_id=cmd.get("confirmId") or None))
                            _res_payload = {
                                "type": "speaker_confirm_result",
                                "ok": _res.get("ok", False),
                                "outcome": _res.get("outcome", ""),
                                "ack": _res.get("ack", ""),
                                "confirmId": cmd.get("confirmId") or "",
                            }
                            await websocket.send_json(_res_payload)
                    except Exception as e:
                        log("WebServer", f"speaker_confirm_reply failed: {e}")
                        await websocket.send_json({
                            "type": "speaker_confirm_result", "ok": False,
                            "error": describe_error(e)[:200], "code": "failed", "confirmId": cmd.get("confirmId") or "",
                        })

                elif type == "gate_response":
                    # The person answered the confirmation dialog. The accepted answers are
                    # the trust module's Decision type, not a second list kept here.
                    from typing import get_args as _get_args
                    from vaf.core.trust import Decision as _GateDecision
                    decision = cmd.get("decision")
                    _gate_id = str(cmd.get("gate_id") or "").strip()
                    _gate_session = str(cmd.get("sessionId")
                                        or manager.get_session_for_connection(websocket) or "")
                    if decision in _get_args(_GateDecision) and _gate_session:
                        _ok_gate, _ = _ws_session_owner_ok(websocket, _gate_session, allow_missing=True)
                        if not _ok_gate:
                            log("API", f"Access denied: gate_response {_gate_session} not owned by caller")
                            await websocket.send_json(error_frame("access_denied", "Access denied", command=type))
                            continue
                        from vaf import answer_confirmation as _answer_confirmation
                        # An answer belongs to ONE question. Without the id of the dialog it
                        # answers, or for one that is no longer open (another tab answered,
                        # Stop, a later question), it changes nothing: a stale "always" must
                        # not approve a different command. The tab is told, so it closes.
                        if not _gate_id or not _answer_confirmation(_gate_session, decision,
                                                                    gate_id=_gate_id):
                            await websocket.send_json({"type": "gate_expired", "gate_id": _gate_id,
                                                       "sessionId": _gate_session})

                elif type == "chat":
                    content = cmd.get("content")
                    # As typed, before any document or editor block is added to it: the shape
                    # the person's own message has on screen (the in-flight prompt below).
                    typed_content = content if isinstance(content, str) else ""
                    files = cmd.get("files", [])  # List of file objects with {name, data, mimeType}
                    sidebar_docs_payload = cmd.get("sidebarDocuments") or []  # Document Viewer docs to inject into this turn
                    turn_fields, problem = _chat_fields(cmd, typed_content,
                                                        this_machine=is_localhost_client)
                    if problem:
                        # Before anything of the message is learned, stored or queued.
                        await websocket.send_json(error_frame("invalid_command", problem,
                                                              command=type))
                        continue

                    if content or files:
                        tray_context.register_activity()
                        # Learn from user input, into this account's own corpus
                        if typed_content:
                            _autosuggest_pool().submit(TypedLine(
                                manager.get_connection_user(websocket), typed_content).learn)

                        # Separate image files from document/text files
                        image_files = [f for f in files if (f.get("mimeType") or "").startswith("image/")]
                        text_files  = [f for f in files if not (f.get("mimeType") or "").startswith("image/")]

                        # Process text/document files (extract content as before)
                        if text_files:
                            print(f"[WebUI] Processing {len(text_files)} attached file(s)...")
                            file_contents = await process_uploaded_files(
                                text_files, user_scope_id=manager.get_connection_user(websocket))
                            if file_contents:
                                content = content + "\n\n" + file_contents if content else file_contents

                        # Build raw image list for vision providers (base64, no data-URI prefix)
                        attached_images = []
                        if image_files:
                            import base64 as _b64
                            print(f"[WebUI] Passing {len(image_files)} image(s) to vision pipeline...")
                            for img_f in image_files:
                                raw = img_f.get("data", "")
                                if raw.startswith("data:"):
                                    raw = raw.split(",", 1)[1] if "," in raw else raw
                                attached_images.append({
                                    "data": raw,
                                    "mime_type": img_f.get("mimeType", "image/jpeg"),
                                    "name": img_f.get("name", "image"),
                                })
                        
                        # Get session ID: prefer explicit message field, then safe connection session, then fallback.
                        requested_session_id = cmd.get("sessionId")
                        connection_session_id = manager.get_session_for_connection(websocket)
                        session_id = requested_session_id or connection_session_id
                        user_scope_id = manager.get_connection_user(websocket)
                        if (
                            not requested_session_id
                            and isinstance(connection_session_id, str)
                            and connection_session_id.startswith(CHAT_SESSION_PREFIXES)
                        ):
                            # Defensive guard: never route WebUI chat into channel sessions implicitly.
                            session_id = None
                        if not session_id:
                            # Use user-scoped default to prevent crosstalk
                            session_id = default_session_id(user_scope_id)

                        # Ownership gate: never subscribe to / enqueue into a session owned by another user
                        # (subscribe itself leaks the live stream). allow_missing lets the first message into
                        # a brand-new session through.
                        _chat_allowed, _chat_now = _ws_session_owner_ok(websocket, session_id, allow_missing=True)
                        if _chat_allowed and _chat_now is None and _chat_file_exists(session_id) \
                                and not is_admin_identity(manager.get_connection_user_role(websocket),
                                                          user_scope_id):
                            # Let through for an id that was free, and there is a file by now:
                            # another account's. Whether it can be read is not said.
                            _chat_allowed = False
                        if not _chat_allowed:
                            log("API", f"Access denied: chat into {session_id} not owned by {user_scope_id}")
                            await websocket.send_json(error_frame("access_denied", "Access denied", command=type))
                            continue
                        # A chat that cannot be opened takes no message either: the same answer
                        # as to a load of it, before anything is stored or queued.
                        _unreadable = _why_unreadable(_chat_now, session_id)
                        if _unreadable:
                            append_domain_log("webui", f"message into {session_id} refused: {_unreadable}")
                            await websocket.send_json(error_frame("failed", CHAT_UNREADABLE, command=type))
                            continue

                        # Ensure this connection is subscribed to the session we're queueing for,
                        # so streaming (agent_message_update) reaches this client (fixes non-admin/LAN).
                        manager.subscribe_to_session(websocket, session_id)

                        # Editor document: prepend to this turn so agent has current editor content (like Document Viewer)
                        editor_doc = cmd.get("editorDocument")
                        if editor_doc and isinstance(editor_doc, dict):
                            name = editor_doc.get("name") or "Document"
                            ed_content = editor_doc.get("content") or ""
                            if ed_content:
                                block = f"--- CURRENT DOCUMENT (Editor): {name} ---\n{ed_content}\n----------------\n\n"
                                content = (block + content) if content else block
                            # A first message into a fresh chat creates it here, before the runner has
                            # seen the turn: it is the connection's chat from the start, or the account
                            # is refused it while the turn waits and a claim at boot takes it for good.
                            loaded = session_mgr.load_or_new(session_id, user_scope_id=user_scope_id,
                                                             name=f"Session {session_id}")
                            if not getattr(loaded, "runtime_state", None):
                                loaded.runtime_state = {}
                            loaded.runtime_state["editor_document"] = editor_doc
                            session_mgr.save(loaded, sync_state=False)
                        else:
                            try:
                                loaded = session_mgr.load(session_id)
                                if getattr(loaded, "runtime_state", None) and "editor_document" in loaded.runtime_state:
                                    loaded.runtime_state["editor_document"] = {}
                                    session_mgr.save(loaded, sync_state=False)
                            except Exception:
                                pass

                        # Code viewer file: store in runtime_state so headless_runner injects it per-turn.
                        # Do NOT prepend to content — that would store the full file in message history.
                        code_viewer_file = cmd.get("codeViewerFile")
                        if code_viewer_file and isinstance(code_viewer_file, dict) and code_viewer_file.get("content"):
                            loaded = session_mgr.load_or_new(session_id, user_scope_id=user_scope_id,
                                                             name=f"Session {session_id}")
                            if not getattr(loaded, "runtime_state", None):
                                loaded.runtime_state = {}
                            loaded.runtime_state["code_viewer_file"] = code_viewer_file
                            session_mgr.save(loaded, sync_state=False)
                        else:
                            try:
                                loaded = session_mgr.load(session_id)
                                if getattr(loaded, "runtime_state", None) and "code_viewer_file" in loaded.runtime_state:
                                    del loaded.runtime_state["code_viewer_file"]
                                    session_mgr.save(loaded, sync_state=False)
                            except Exception:
                                pass

                        # Which sub-agent window this chat has open, if any. The browser's
                        # equivalent below is read from its LEASE and needs nothing from the
                        # client; these windows exist only in the tab, so the client states
                        # the fact and this scopes it to the message's own session (already
                        # ownership-checked on this path). Validated against the known kinds
                        # rather than stored raw: it ends up in a prompt block, and an
                        # unchecked client string in a prompt is an injection lane.
                        _saw_kind = cmd.get("subAgentWindow")
                        _known_kinds = ("coder", "research", "document", "librarian")
                        try:
                            loaded = session_mgr.load(session_id)
                        except FileNotFoundError:
                            loaded = None
                        except Exception:
                            loaded = None
                        if loaded is not None:
                            if not getattr(loaded, "runtime_state", None):
                                loaded.runtime_state = {}
                            if isinstance(_saw_kind, str) and _saw_kind in _known_kinds:
                                _sw_dirty = loaded.runtime_state.get("subagent_window") != _saw_kind
                                loaded.runtime_state["subagent_window"] = _saw_kind
                                # What the person is doing inside the window (the idle
                                # librarian's folder). Client-sent prose that ends up in a
                                # prompt, so it is flattened and capped rather than trusted:
                                # newlines/control chars would let it impersonate the
                                # block's own structure.
                                _saw_detail = cmd.get("subAgentWindowDetail")
                                if isinstance(_saw_detail, str) and _saw_detail.strip():
                                    _clean = " ".join(_saw_detail.split())[:200]
                                    if loaded.runtime_state.get("subagent_window_detail") != _clean:
                                        loaded.runtime_state["subagent_window_detail"] = _clean
                                        _sw_dirty = True
                                elif "subagent_window_detail" in loaded.runtime_state:
                                    del loaded.runtime_state["subagent_window_detail"]
                                    _sw_dirty = True
                                if _sw_dirty:
                                    session_mgr.save(loaded, sync_state=False)
                            elif "subagent_window" in loaded.runtime_state:
                                # The delete branch IS the feature: close the window and the
                                # block stops appearing, without any close event of its own.
                                del loaded.runtime_state["subagent_window"]
                                loaded.runtime_state.pop("subagent_window_detail", None)
                                session_mgr.save(loaded, sync_state=False)

                        # Interactive browser context: while THIS chat's window drives the
                        # sandbox browser, the current page rides along with the message -
                        # URL + selected text into runtime_state (the code-viewer pattern,
                        # injected per turn by headless_runner and cleared there), and a
                        # screenshot through the EXISTING attached-images lane, so it shows
                        # under the user's message like any upload and reaches the model as
                        # vision input. Captured server-side at send time: fresher than
                        # anything the client could claim, and nothing to trust.
                        try:
                            # Whichever browser (shared or pooled) this chat's
                            # lease lives on answers; no lease, no context.
                            from vaf.core.browser_interactive import manager_for_session as _bi_for
                            _bi = _bi_for(str(session_id))
                            if _bi is not None:
                                _snap = await asyncio.get_running_loop().run_in_executor(
                                    None, lambda: _bi.snapshot_context(str(session_id)))
                                if _snap and _snap.get("url"):
                                    loaded = session_mgr.load_or_new(session_id, user_scope_id=user_scope_id,
                                                                     name=f"Session {session_id}")
                                    if not getattr(loaded, "runtime_state", None):
                                        loaded.runtime_state = {}
                                    loaded.runtime_state["browser_context"] = {
                                        "url": _snap["url"], "selection": _snap.get("selection", "")}
                                    session_mgr.save(loaded, sync_state=False)
                                    if _snap.get("screenshot_b64"):
                                        attached_images.append({
                                            "data": _snap["screenshot_b64"],
                                            "mime_type": "image/jpeg",
                                            "name": "browser-view.jpg",
                                        })
                            else:
                                try:
                                    loaded = session_mgr.load(session_id)
                                    if getattr(loaded, "runtime_state", None) and "browser_context" in loaded.runtime_state:
                                        del loaded.runtime_state["browser_context"]
                                        session_mgr.save(loaded, sync_state=False)
                                except Exception:
                                    pass
                        except Exception:
                            pass

                        # Image viewer context: while the Image Viewer is open, the frontend sends the
                        # open image's vision description each turn. Store it in runtime_state so
                        # headless_runner injects it per-turn (kept in context only while the viewer is
                        # open), exactly like code_viewer_file.
                        image_viewer_ctx = cmd.get("imageViewerContext")
                        if image_viewer_ctx and isinstance(image_viewer_ctx, dict) and image_viewer_ctx.get("description"):
                            loaded = session_mgr.load_or_new(session_id, user_scope_id=user_scope_id,
                                                             name=f"Session {session_id}")
                            if not getattr(loaded, "runtime_state", None):
                                loaded.runtime_state = {}
                            loaded.runtime_state["image_viewer_context"] = image_viewer_ctx
                            session_mgr.save(loaded, sync_state=False)
                        else:
                            try:
                                loaded = session_mgr.load(session_id)
                                if getattr(loaded, "runtime_state", None) and "image_viewer_context" in loaded.runtime_state:
                                    del loaded.runtime_state["image_viewer_context"]
                                    session_mgr.save(loaded, sync_state=False)
                            except Exception:
                                pass

                        # Marked region: the user drew a yellow box on an image and is asking about it.
                        # Run vision ONCE on the annotated full image + zoomed crop with the user's
                        # question, and stash the answer text so headless injects it this turn (one-shot,
                        # like image_viewer_context). Vision is offloaded so the event loop stays free.
                        marked_region = cmd.get("markedRegion")
                        if marked_region and isinstance(marked_region, dict) and (marked_region.get("annotated") or marked_region.get("crop")):
                            try:
                                import asyncio as _asyncio
                                from vaf.core.vision_infer import vision_infer as _vinfer
                                _rname = marked_region.get("name") or "image"
                                _mr_imgs = []
                                for _k in ("annotated", "crop"):
                                    _d = marked_region.get(_k) or ""
                                    if not _d:
                                        continue
                                    _mime = "image/png"
                                    if _d.startswith("data:"):
                                        if ";" in _d:
                                            _mime = _d[5:].split(";", 1)[0] or "image/png"
                                        _d = _d.split(",", 1)[1] if "," in _d else _d
                                    _mr_imgs.append({"data": _d, "mime_type": _mime, "name": _rname})
                                _q = (content or "").strip() or "What is in the marked region?"
                                _prompt = (
                                    f"The user marked a region of the image '{_rname}' with a YELLOW rectangle. "
                                    f"The first image is the full image with the box; the second is a zoomed crop of it. "
                                    f"Answer specifically about what is INSIDE the marked region:\n{_q}"
                                )
                                _ans = await _asyncio.to_thread(_vinfer, _mr_imgs, _prompt)
                                # A first message into a fresh chat: created here, owned by the connection,
                                # so the (already-paid) vision answer is not silently dropped.
                                loaded = session_mgr.load_or_new(session_id, user_scope_id=user_scope_id,
                                                                 name=f"Session {session_id}")
                                if not getattr(loaded, "runtime_state", None):
                                    loaded.runtime_state = {}
                                if _ans:
                                    loaded.runtime_state["marked_region_answer"] = {"name": _rname, "text": _ans}
                                else:
                                    loaded.runtime_state.pop("marked_region_answer", None)
                                session_mgr.save(loaded, sync_state=False)
                            except Exception as _mre:
                                log("WebServer", f"markedRegion vision failed: {_mre}")
                                # Don't leave a stale answer from a previous turn if this one failed.
                                try:
                                    _l = session_mgr.load(session_id)
                                    if getattr(_l, "runtime_state", None) and "marked_region_answer" in _l.runtime_state:
                                        del _l.runtime_state["marked_region_answer"]
                                        session_mgr.save(_l, sync_state=False)
                                except Exception:
                                    pass
                        else:
                            try:
                                loaded = session_mgr.load(session_id)
                                if getattr(loaded, "runtime_state", None) and "marked_region_answer" in loaded.runtime_state:
                                    del loaded.runtime_state["marked_region_answer"]
                                    session_mgr.save(loaded, sync_state=False)
                            except Exception:
                                pass

                        # Editor selections: store for replace_editor_selection tool (start/end per index)
                        editor_selections = cmd.get("editorSelections")
                        if isinstance(editor_selections, list) and editor_selections:
                            loaded = session_mgr.load_or_new(session_id, user_scope_id=user_scope_id,
                                                             name=f"Session {session_id}")
                            if not getattr(loaded, "runtime_state", None):
                                loaded.runtime_state = {}
                            loaded.runtime_state["editor_selections"] = editor_selections
                            session_mgr.save(loaded, sync_state=False)
                        else:
                            try:
                                loaded = session_mgr.load(session_id)
                                if getattr(loaded, "runtime_state", None) and "editor_selections" in loaded.runtime_state:
                                    loaded.runtime_state["editor_selections"] = []
                                    session_mgr.save(loaded, sync_state=False)
                            except Exception:
                                pass

                        # Ensure sidebar documents are in session before queueing (so headless has context).
                        # NOTE: the frontend now sends only name+mimeType (no base64) so we skip
                        # process_files_to_sidebar_list unless a payload entry actually has file data.
                        # Documents are already in the session from the earlier set_sidebar_documents WS call.
                        if sidebar_docs_payload:
                            contents, _chat, _saved = [], None, False
                            try:
                                has_data = any(doc.get("data") for doc in sidebar_docs_payload)
                                if has_data:
                                    try:
                                        _chat = session_mgr.load(session_id, restore_state=False,
                                                                 repoint=False)
                                    except FileNotFoundError:
                                        _chat = None
                                    contents = await process_files_to_sidebar_list(
                                        sidebar_docs_payload, session_id=session_id,
                                        user_scope_id=user_scope_id,
                                        notify=_recording_notify(websocket.send_json, session_id),
                                        chat=_chat)
                                    manager.record_live(session_id, {"type": "sidebar_documents_set"})
                                    if contents:
                                        _slim = [as_stored(doc) for doc in contents]
                                        loaded = session_mgr.load_or_new(session_id, user_scope_id=user_scope_id,
                                                                         name=f"Session {session_id}")
                                        if not getattr(loaded, "runtime_state", None):
                                            loaded.runtime_state = {}
                                        loaded.runtime_state["sidebar_documents"] = _slim
                                        session_mgr.save(loaded, sync_state=False)
                                        _saved = True
                                        log("WebServer", f"Injected {len(contents)} sidebar doc(s) for session {session_id} before chat")
                                        if bool(Config.get("attachment_rag_enabled", False)):
                                            try:
                                                from vaf.memory.attachment_rag import index_session_attachments_async
                                                await index_session_attachments_async(
                                                    session_id=session_id,
                                                    user_scope_id=user_scope_id,
                                                    documents=contents,
                                                )
                                            except Exception as e:
                                                log("WebServer", f"attachment index (chat inject) failed: {e}")
                                # else: no file data — session already has documents from set_sidebar_documents
                            except Exception as e:
                                log("WebServer", f"sidebar_documents on chat failed: {e}")
                                if not _saved:
                                    _list_not_stored(contents, _chat, session_id, user_scope_id)

                        # Use TaskQueue for serialized execution
                        from vaf.core.task_queue import TaskQueue
                        tq = TaskQueue()
                        # user_scope_id is required for correct RAG scope (Auto-Recall and memory_save)
                        user_scope_id = manager.get_connection_user(websocket)
                        username = manager.get_connection_username(websocket)
                        user_role = manager.get_connection_user_role(websocket)
                        metadata = {}
                        if user_scope_id:
                            metadata["user_scope_id"] = user_scope_id
                        if username:
                            metadata["username"] = username
                        if user_role:
                            metadata["role"] = user_role
                        metadata["origin_channel"] = "web"
                        metadata["enqueue_session_id"] = str(session_id)
                        if user_scope_id:
                            metadata["enqueue_user_scope_id"] = str(user_scope_id)
                        metadata["task_class"] = "interactive"
                        metadata.update(turn_fields)
                        log("WebServer", f"Chat message from user_scope_id={user_scope_id}, username={username}")
                        # Mark user activity for thinking mode (idle detection). Off the event
                        # loop: the record reads the whole message for credentials before it
                        # keeps its preview (last_interaction), and a long paste would hold
                        # every account's connection meanwhile. Not awaited: nothing here waits
                        # between the message and its queued turn (tq.add below), so a Stop from
                        # another tab, a second message or the shared session state never see a
                        # message that is neither queued nor dropped.
                        try:
                            from functools import partial

                            from vaf.core.last_interaction import update_last_interaction
                            asyncio.get_running_loop().run_in_executor(None, partial(
                                update_last_interaction,
                                user_scope_id=user_scope_id,
                                source="web",
                                preview=content or "",
                                session_id=str(session_id),
                            ))
                        except Exception:
                            pass
                        # NOTE: do NOT clear waiting_for_reply here. If the background run asked a
                        # question and the user is now replying, the MAIN agent's chat_step needs the
                        # waiting state to reconstruct the question context (_thinking_reply_context) and
                        # to advance the tracked request (asked -> confirmed/done) + mark the source
                        # note/todo handled. It reads the context and then clears the waiting state itself
                        # (see Agent.chat_step). Clearing it here first destroyed that handoff — the agent
                        # found nothing and answered without the question's context (observed 2026-06-22).
                        if attached_images:
                            # Persist images as files in the user-siloed chat folder; entries
                            # then reference them by path (lean session.json, real file location).
                            attached_images = _persist_attached_images_to_files(
                                attached_images, session_id, user_scope_id
                            )
                            metadata["images"] = attached_images
                        # The task is queued BEFORE the upload is announced, because the
                        # announcement needs the turn's identity to say which message the
                        # image belongs to. Announcing first is what made an uploaded
                        # image appear under the PREVIOUS answer: at that moment the turn
                        # it belongs to did not exist yet, and the browser could only
                        # attach it to the newest answer it already had.
                        _task = tq.add(session_id=session_id, input_text=content, source="web",
                                       metadata=metadata,
                                       on_wait=_chat_wait_sender(asyncio.get_running_loop(),
                                                                 session_id))
                        # The prompt of a turn that is not stored yet, for a view that opens
                        # the chat before the turn ends (vaf/harness/live_view.py).
                        try:
                            from datetime import datetime as _dt_prompt
                            _live_prompt = _prompt_entry(typed_content, _dt_prompt.now().isoformat(),
                                                         attached_images)
                            manager.live_view.set_prompt(
                                str(session_id), getattr(_task, "turn_id", None), _live_prompt,
                                owner=(manager._session_owner_scope(str(session_id))
                                       or (str(user_scope_id) if user_scope_id else None)))
                        except Exception as _lp_err:
                            log("WebServer", f"live prompt not recorded: {_lp_err}")
                        if attached_images:
                            # Surface the stored file(s) to the Web UI so the chat's workspace box
                            # appears (same notify the agent's file-creating tools use). Uploading an
                            # image now creates a real file in the chat folder, so it should show up
                            # there just like agent-created files.
                            try:
                                from vaf import announce_file
                                for _ai in attached_images:
                                    if _ai.get("path"):
                                        announce_file(session_id, _ai["path"], title=_ai.get("name"),
                                                      turn_id=getattr(_task, "turn_id", None))
                            except Exception as _nfe:
                                log("WebServer", f"announce_file (image upload) failed: {_nfe}")
                        # The sender learns which turn its message became, so it can tell that
                        # turn's end from another's. The first await after the message was
                        # queued: what a worker sends for this turn is handed to this loop, so it
                        # goes out behind this frame.
                        from vaf.core.app_link.room import client_line_id
                        await websocket.send_json({
                            "type": "chat_queued", "sessionId": str(session_id),
                            "turnId": _task.turn_id,
                            "client_id": client_line_id(cmd.get("client_id")),
                        })
                        try:
                            if is_debug_logging_enabled():
                                from datetime import datetime as _dt
                                qpath = get_dated_log_path("queue", "log")
                                qpath.parent.mkdir(parents=True, exist_ok=True)
                                qsize = tq.get_queue_size()
                                with open(qpath, "a", encoding="utf-8") as f:
                                    f.write(f"{_dt.now().isoformat()} QUEUE_ADD session_id={session_id} preview={repr((content or '')[:60])} queue_size_after={qsize}\n")
                        except Exception:
                            pass
                        # Ack to console only; do not push to chat UI (avoids duplicating user message as system "Queued input...")
                        file_info = f" [{len(files)} file(s)]" if files else ""
                        print(f"[WebUI] Queued input{file_info} for session {session_id}: {content[:50]}...")
                    else:
                        # Every `chat` is answered, by `chat_queued` or an error that names it: a
                        # client that counts its messages would wait for this one for good.
                        await websocket.send_json(error_frame(
                            "invalid_command", "A message needs text or a file", command=type))

                elif type == "learn_document_start":
                    # The learn button: start the batched learn job for ONE
                    # persisted chat attachment. The click IS the confirmation.
                    session_id = cmd.get("sessionId") or manager.get_session_for_connection(websocket)
                    user_scope_id = manager.get_connection_user(websocket)
                    doc_name = str(cmd.get("name") or "").strip()
                    # The document's `id` when the client sends one: two attachments can
                    # have the same name. Every answer names the document it is about by it.
                    doc_id = cmd.get("id") if isinstance(cmd.get("id"), str) else ""

                    def _deny(reason: str, **more):
                        return websocket.send_json({
                            "type": "learn_denied", "sessionId": session_id,
                            "id": doc_id, "name": doc_name, "reason": reason, **more,
                        })

                    if not session_id or not doc_name:
                        await _deny("missing_session_or_name")
                        continue
                    allowed, _loaded_sess = _ws_session_owner_ok(websocket, session_id)
                    if not allowed:
                        log("API", f"Access denied: learn_document_start {session_id} not owned by {user_scope_id}")
                        await _deny("not_owned")
                        continue
                    # The button does what the tool does, so the account's list decides here
                    # too. On a thread: the lookup can wait for the store.
                    from vaf.core.tool_dispatch import PERMISSIONS_UNREADABLE_HINT, account_refusal
                    _role = manager.get_connection_user_role(websocket)
                    _refused = await asyncio.to_thread(
                        account_refusal, "learn_document", user_scope_id, _role)
                    if _refused:
                        await _deny("permission_unreadable" if PERMISSIONS_UNREADABLE_HINT in _refused
                                    else "tool_not_allowed", message=_refused)
                        continue
                    # The document must carry a REAL persisted path inside the
                    # session's attachments dir - never a client-supplied path.
                    _doc_path = ""
                    try:
                        for _d in _stored_sidebar_documents(_loaded_sess):
                            if (_d["id"] == doc_id if doc_id
                                    else str(_d.get("name") or "") == doc_name):
                                _doc_path, doc_id = str(_d.get("path") or ""), _d["id"]
                                break
                    except Exception:
                        _doc_path = ""
                    import os as _os
                    from vaf.core.session import get_session_attachments_dir as _gsad
                    try:
                        _adir = str(_gsad(session_id, user_scope_id, create=False))
                    except Exception:
                        _adir = ""
                    if (not _doc_path or not _os.path.isfile(_doc_path)
                            or not _adir
                            or not _os.path.realpath(_doc_path).startswith(_os.path.realpath(_adir))):
                        await _deny("no_persisted_file")
                        continue
                    from vaf.core.subagent_ipc import get_ipc as _get_ipc
                    try:
                        if _get_ipc().has_live_task("learn_agent", session_id):
                            await _deny("already_learning")
                            continue
                    except Exception:
                        pass
                    from vaf.core.subagent_spawn import spawn_subagent
                    from vaf.tools.learn_document import _clean_title, _normalize_doc_tag
                    from vaf.tools.learn_job import LearnJobSpec
                    _title = _clean_title(doc_name)
                    # Judged for the account and read as the file that was judged, before
                    # anything is looked up or started. The child does the same at each read.
                    from vaf.core.learn_ledger import file_sha256 as _fsha
                    from vaf import user_jail
                    from vaf.tools.filesystem import open_stored
                    try:
                        with user_jail(user_scope_id, _role, mode="read"), \
                                open_stored(_doc_path) as _doc:
                            _digest = _fsha(_doc)
                    except (PathEscape, OSError):
                        await _deny("no_persisted_file")
                        continue
                    # Already learned? Ask BEFORE spawning so the answer is a
                    # friendly frame instead of a spawned child's refusal. The
                    # child re-checks authoritatively via the same helper.
                    try:
                        from vaf.tools.learn_job import find_completed_learn as _fcl, learn_scope
                        _done = await _fcl(_digest, learn_scope(user_scope_id, _role))
                    except Exception:
                        _done = None  # best-effort; the job is the authority
                    if _done:
                        await websocket.send_json({
                            "type": "learn_denied", "sessionId": session_id,
                            "id": doc_id, "name": doc_name, "reason": "already_learned",
                            "message": (
                                f'"{_done["doc_title"] or _title}" is already learned '
                                f'({_done["total_pages"]} page(s), '
                                f'{_done["sections"]} section(s)).'),
                        })
                        continue
                    _spec = LearnJobSpec(path=_doc_path, document_title=_title,
                                         doc_tag=_normalize_doc_tag(_title),
                                         document_id=doc_id)
                    # Both also when empty, over a value this process inherited.
                    _sub_env = {"VAF_USER_SCOPE_ID": str(user_scope_id or ""),
                                "VAF_USER_ROLE": str(_role or "")}
                    spawned = spawn_subagent(
                        "learn_agent", f"Learn document: {_title}",
                        payload=_spec.to_json(),
                        extra_env=_sub_env, session_id=session_id,
                        marker_note=f"Learning \"{_title}\" batch by batch.",
                    )
                    if spawned:
                        await websocket.send_json({
                            "type": "learn_started", "sessionId": session_id,
                            "id": doc_id, "name": doc_name, "taskId": spawned.task_id,
                        })
                    else:
                        await _deny("spawn_failed")

                elif type == "learn_document_cancel":
                    # Graceful cancel: touch the flag file the job polls at batch
                    # boundaries. One writer (this handler), one reader (the job) -
                    # deliberately NOT a field on the IPC record, which the
                    # heartbeat rewrites every 3 seconds.
                    session_id = cmd.get("sessionId") or manager.get_session_for_connection(websocket)
                    task_id = str(cmd.get("taskId") or "").strip()
                    allowed, _ = _ws_session_owner_ok(websocket, session_id)
                    if not allowed:
                        log("API", f"Access denied: learn_document_cancel {session_id} not owned by caller")
                        await websocket.send_json(error_frame("access_denied", "Access denied", command=type))
                        continue
                    if not task_id:
                        await websocket.send_json(error_frame("invalid_command", "A taskId is required",
                                                              command=type))
                        continue
                    # The task must belong to THIS session (never cancel another
                    # tenant's job by guessing ids). A task of another chat and a task that
                    # does not exist get the same answer, so the command tells nothing about
                    # another account's task ids.
                    try:
                        from vaf.core.subagent_ipc import get_ipc as _get_ipc
                        _mine = any(getattr(t, "task_id", "") == task_id
                                    for t in _get_ipc().get_active_tasks(session_id=session_id))
                        if not _mine:
                            log("API", f"Access denied: learn_document_cancel task not in {session_id}")
                            await websocket.send_json(error_frame("access_denied", "Access denied", command=type))
                            continue
                        from vaf.tools.learn_job import cancel_flag_path
                        cancel_flag_path(task_id).touch()
                    except Exception:
                        pass

                elif type == "set_sidebar_documents":
                    session_id = cmd.get("sessionId") or manager.get_session_for_connection(websocket)
                    user_scope_id = manager.get_connection_user(websocket)
                    if not session_id:
                        # Use user-scoped default to prevent crosstalk
                        session_id = default_session_id(user_scope_id)
                    # OWNERSHIP. Without it this handler loads the named session, replaces its
                    # sidebar_documents and saves the file - on BOTH paths, with no scope filter
                    # anywhere: an empty payload wipes another user's sidebar, a full one plants
                    # documents into it. The victim finds them on next load (nothing is pushed),
                    # confirms, and learn_attached_knowledge ingests foreign content under THEIR
                    # scope.
                    # NOT via the attachment RAG, although that was the first reading: both RAG
                    # calls below carry the CALLER's scope, and _scope_filters never yields an
                    # empty filter (a None scope becomes `user_scope_id IS NULL`), so
                    # caller-scope plus foreign-session matches zero rows. That filter is a real
                    # backstop and is named here so nobody removes it as redundant - but it is
                    # not what was broken. The session FILE was.
                    def _refusal(reason):
                        return {"type": "sidebar_documents_denied", "sessionId": session_id,
                                "reason": reason}
                    allowed, _gate_loaded = _ws_session_owner_ok(websocket, session_id,
                                                                 allow_missing=True)
                    if not allowed:
                        log("API", f"Access denied: set_sidebar_documents {session_id} not owned by {user_scope_id}")
                        # Say so. A silent `continue` is indistinguishable from "attachments are
                        # broken", and one legitimate caller lands here: the owner of a session
                        # whose file went corrupt or 0-byte, who is refused because ownership of
                        # an unreadable file cannot be established.
                        # The answer names no cause, deliberately, and never depends on the chat
                        # the gate loaded (kept only for the reasons after a pass, see
                        # `_sidebar_documents_chat`): another account's chat, a chat whose file
                        # cannot be read and an id the caller may not claim answer alike. If they did not, an
                        # account could test which `telegram_<id>` or `whatsapp_<user>_<jid>`
                        # chats exist (who talks to the bot) and whether another account has a
                        # default chat. The owner of an unreadable chat is told their account
                        # cannot open it, which is true. A cause is named only after the gate
                        # let the caller through (`_sidebar_documents_chat`).
                        await websocket.send_json(_refusal("access_denied"))
                        continue
                    documents = cmd.get("documents") or []
                    from vaf.core.log_helper import log_attachment
                    log_attachment("WS_RECEIVED", session=session_id, doc_count=len(documents),
                        doc_names=[d.get("name","?") for d in documents[:5]])
                    contents, _first, _saved = [], None, False
                    try:
                        if not documents:
                            log_attachment("CLEAR_PATH", session=session_id)
                            loaded = session_mgr.load(session_id)
                            if not getattr(loaded, "runtime_state", None):
                                loaded.runtime_state = {}
                            loaded.runtime_state["sidebar_documents"] = []
                            session_mgr.save(loaded, sync_state=False)
                            if bool(Config.get("attachment_rag_enabled", False)):
                                try:
                                    from vaf.memory.attachment_rag import clear_session_attachments_async
                                    await clear_session_attachments_async(session_id=session_id, user_scope_id=user_scope_id)
                                except Exception as e:
                                    log("WebServer", f"attachment clear failed: {e}")
                            await websocket.send_json({
                                "type": "sidebar_documents_set",
                                "contents": [],
                                "sessionId": session_id
                            })
                        else:
                            # Look at the chat before any work. The gate above lets an admin
                            # through for a file that cannot be read; converting would save the
                            # uploads in the chat's folder for a list that is never stored.
                            _had_file = _gate_loaded is not None
                            _first, _reason = _sidebar_documents_chat(
                                websocket, session_id, user_scope_id, had_file=_had_file,
                                first_look=True)
                            if _first is None:
                                await websocket.send_json(_refusal(_reason))
                                continue
                            log_attachment("PROCESS_START", session=session_id, doc_count=len(documents))
                            contents = await process_files_to_sidebar_list(
                                documents, session_id=session_id, user_scope_id=user_scope_id,
                                notify=_recording_notify(websocket.send_json, session_id),
                                chat=_first)
                            # The preview is done either way: its place is no longer news.
                            manager.record_live(session_id, {"type": "sidebar_documents_set"})
                            log_attachment("PROCESS_DONE", session=session_id, results=len(contents),
                                content_lens=[len(c.get("content","")) for c in contents],
                                content_types=[
                                    "ERROR" if "[ERROR]" in (c.get("content",""))[:80]
                                    else "SCANNED" if "[Scanned PDF" in (c.get("content",""))[:200]
                                    else "OK"
                                    for c in contents
                                ])
                            for _dc in contents:
                                _dc_name = _dc.get("name", "?")
                                _dc_content = _dc.get("content", "")
                                log("WebServer", f"set_sidebar_documents: doc={_dc_name!r} content_len={len(_dc_content)} preview={repr(_dc_content[:120])}")
                            # Opened again for the save: the conversion can wait in the preview
                            # queue, and a chat written meanwhile is saved from its current
                            # state, not from the first look. Refused if the file stopped being
                            # readable or another account took the free id in between; nothing
                            # is stored or indexed then, and this attempt's uploads are removed.
                            loaded, _reason = _sidebar_documents_chat(
                                websocket, session_id, user_scope_id, had_file=_had_file)
                            if loaded is None:
                                _list_not_stored(contents, _first, session_id, user_scope_id)
                                await websocket.send_json(_refusal(_reason))
                                continue
                            if not getattr(loaded, "runtime_state", None):
                                loaded.runtime_state = {}
                            # Stored without the base64 data (see as_stored).
                            # The frontend already received 'data' in the WS response below;
                            # the headless_runner only needs 'content' (extracted text).
                            def _sanitize_str(s):
                                """Strip lone Unicode surrogates (lone surrogates from PDF emoji)  
                                that break UTF-8 JSON serialization in session.save()."""
                                if not isinstance(s, str):
                                    return s
                                return s.encode("utf-8", errors="replace").decode("utf-8")
                            _slim = [
                                {k: (_sanitize_str(v) if k == "content" else v)
                                 for k, v in as_stored(doc).items()}
                                for doc in contents
                            ]
                            loaded.runtime_state["sidebar_documents"] = _slim
                            session_mgr.save(loaded, sync_state=False)
                            _saved = True
                            log_attachment("SAVE_OK", session=session_id, docs=len(_slim),
                                names=[d.get("name","?") for d in _slim])
                            if bool(Config.get("attachment_rag_enabled", False)):
                                # Show the banner immediately, then index in a cancellable
                                # background task so the WS loop stays free for the stop button.
                                await _notify_attachment_index(manager, session_id, "attachment_indexing", count=len(contents))
                                _spawn_attachment_index(manager, session_id, user_scope_id, contents)
                            await websocket.send_json({
                                "type": "sidebar_documents_set",
                                "contents": contents,
                                "sessionId": session_id
                            })
                    except FileNotFoundError:
                        # Reached by the clear path (`documents == []`) for a chat with no
                        # file: there is nothing to clear in it, so no empty chat is written;
                        # only the attachment index is cleared. The documents path does not
                        # come here for a missing chat: `load_or_new` creates it, owned by the
                        # connection's account, and the documents are saved into it.
                        if not documents:
                            if bool(Config.get("attachment_rag_enabled", False)):
                                try:
                                    from vaf.memory.attachment_rag import clear_session_attachments_async
                                    await clear_session_attachments_async(session_id=session_id, user_scope_id=user_scope_id)
                                except Exception as e:
                                    log("WebServer", f"attachment clear failed (new session): {e}")
                        else:
                            if not _saved:
                                contents = _list_not_stored(contents, _first, session_id, user_scope_id)
                            if bool(Config.get("attachment_rag_enabled", False)):
                                await _notify_attachment_index(manager, session_id, "attachment_indexing", count=len(contents))
                                _spawn_attachment_index(manager, session_id, user_scope_id, contents)
                        await websocket.send_json({
                            "type": "sidebar_documents_set",
                            "contents": contents,
                            "sessionId": session_id
                        })
                    except Exception as e:
                        import traceback as _tb
                        log("WebServer", f"set_sidebar_documents FAILED: {e}\n{_tb.format_exc()}")
                        log_attachment("SAVE_FAILED", session=session_id, error=str(e),
                            tb=_tb.format_exc()[-400:])
                        # Use whatever contents were computed before the failure.
                        # Sending [] here would wipe the user's attached documents from
                        # the viewer even when file extraction succeeded but session save
                        # raised (e.g. stale corrupt JSON from before the atomic-write fix).
                        # A list that was stored keeps its files, whatever failed after it.
                        if not _saved:
                            contents = _list_not_stored(contents, _first, session_id, user_scope_id)
                        await websocket.send_json({
                            "type": "sidebar_documents_set",
                            "contents": contents,
                            "sessionId": session_id,
                            "error": describe_error(e),
                            "code": "failed"
                        })

                elif type == "get_tools":
                    # Return list of available tools, filtered by the requesting
                    # user's role and custom-tool visibility permissions.
                    try:
                        await _send_tools_list(manager, websocket)
                    except Exception as e:
                        await websocket.send_json({
                            "type": "tools_list",
                            "tools": [],
                            "error": describe_error(e),
                            "code": "failed",
                        })

                # ── Custom Tool Management (admin-only) ───────────────────────────
                # All four handlers share the same admin-check pattern used
                # throughout the WS loop (see line ~2192 for the reference pattern).

                elif type == "create_custom_tool":
                    # Upload or write a new custom tool from the WebUI editor.
                    # Payload: { name: str, code: str, shared_with: list[str] }
                    try:
                        from vaf.core import custom_tools_registry as _ctr

                        _ct_scope = manager.get_connection_user(websocket) if manager else None
                        _ct_role  = manager.get_connection_user_role(websocket) if manager else None
                        _ct_is_admin = is_admin_identity(_ct_role, _ct_scope)
                        if not _ct_is_admin:
                            await websocket.send_json({
                                "type": "custom_tool_error",
                                "error": "Admin permission required to create tools.",
                                "code": "admin_required",
                            })
                        else:
                            _ct_name       = (data.get("name") or "").strip()
                            _ct_code       = data.get("code", "")
                            _ct_shared     = data.get("shared_with", ["*"])
                            _ct_username   = manager.get_connection_username(websocket) or "admin"

                            # Basic name validation: snake_case identifiers only
                            import re as _re
                            if not _re.match(r'^[a-z][a-z0-9_]*$', _ct_name):
                                raise InvalidCommand(
                                    "Tool name must be lowercase snake_case (e.g. my_tool)."
                                )

                            # Write file + validate BaseTool subclass, then register
                            _ct_filename = f"{_ct_name}.py"
                            _ctr.save_tool_file(_ct_filename, _ct_code)
                            # register_tool also validates via load_custom_tool_class
                            _ctr.register_tool(
                                tool_name=_ct_name,
                                filename=_ct_filename,
                                created_by=_ct_username,
                                shared_with=_ct_shared,
                            )

                            # Hot-reload so the live agent immediately has the new tool
                            agent = manager.agent_instance
                            if agent and hasattr(agent, "reload_custom_tools"):
                                agent.reload_custom_tools()

                            await websocket.send_json({
                                "type": "custom_tool_created",
                                "name": _ct_name,
                            })
                            # Broadcast updated tool list to all connected clients
                            # so other open tabs / admin panels refresh automatically.
                            await _broadcast_tools_update(manager)

                    except Exception as e:
                        await websocket.send_json({
                            "type": "custom_tool_error",
                            "error": describe_error(e),
                            "code": _answer_code(e),
                        })

                elif type == "update_custom_tool":
                    # Edit the source code of an existing custom tool.
                    # Payload: { name: str, code: str }
                    try:
                        from vaf.core import custom_tools_registry as _ctr

                        _ut_scope = manager.get_connection_user(websocket) if manager else None
                        _ut_role  = manager.get_connection_user_role(websocket) if manager else None
                        _ut_is_admin = is_admin_identity(_ut_role, _ut_scope)
                        if not _ut_is_admin:
                            await websocket.send_json({
                                "type": "custom_tool_error",
                                "error": "Admin permission required to edit tools.",
                                "code": "admin_required",
                            })
                        else:
                            _ut_name     = (data.get("name") or "").strip()
                            _ut_code     = data.get("code", "")
                            _ut_username = manager.get_connection_username(websocket) or "admin"

                            # update_tool_source validates BaseTool presence before overwriting
                            _ctr.update_tool_source(_ut_name, _ut_code, _ut_username)

                            agent = manager.agent_instance
                            if agent and hasattr(agent, "reload_custom_tools"):
                                agent.reload_custom_tools()

                            await websocket.send_json({
                                "type": "custom_tool_updated",
                                "name": _ut_name,
                            })
                            await _broadcast_tools_update(manager)

                    except Exception as e:
                        await websocket.send_json({
                            "type": "custom_tool_error",
                            "error": describe_error(e),
                            "code": "failed",
                        })

                elif type == "delete_custom_tool":
                    # Remove a custom tool permanently.
                    # Payload: { name: str }
                    try:
                        from vaf.core import custom_tools_registry as _ctr

                        _dt_scope = manager.get_connection_user(websocket) if manager else None
                        _dt_role  = manager.get_connection_user_role(websocket) if manager else None
                        _dt_is_admin = is_admin_identity(_dt_role, _dt_scope)
                        if not _dt_is_admin:
                            await websocket.send_json({
                                "type": "custom_tool_error",
                                "error": "Admin permission required to delete tools.",
                                "code": "admin_required",
                            })
                        else:
                            _dt_name = (data.get("name") or "").strip()
                            _ctr.delete_tool(_dt_name)

                            # Remove from the live agent immediately
                            agent = manager.agent_instance
                            if agent and hasattr(agent, "reload_custom_tools"):
                                agent.reload_custom_tools()

                            await websocket.send_json({
                                "type": "custom_tool_deleted",
                                "name": _dt_name,
                            })
                            await _broadcast_tools_update(manager)

                    except Exception as e:
                        await websocket.send_json({
                            "type": "custom_tool_error",
                            "error": describe_error(e),
                            "code": "failed",
                        })

                elif type == "get_mcp_servers":
                    # List configured MCP servers + live connection status for the Settings UI.
                    try:
                        agent = manager.agent_instance if manager else None
                        _ml_scope = manager.get_connection_user(websocket) if manager else None
                        _ml_role  = manager.get_connection_user_role(websocket) if manager else None
                        _ml_admin = is_admin_identity(_ml_role, _ml_scope)
                        await websocket.send_json({"type": "mcp_servers", "servers": _mcp_servers_payload(agent, admin=_ml_admin)})
                    except Exception as e:
                        await websocket.send_json({"type": "mcp_server_error", "error": describe_error(e), "code": "failed"})

                elif type in ("create_mcp_server", "update_mcp_server"):
                    # Add or edit an MCP server in mcp_servers.json, then hot-reload.
                    # Payload: { name, command, transport?, url?, enabled?, permission_level?,
                    # env?, token?, clear_token?, auth?, oauth_client_id?, oauth_client_secret?,
                    # clear_oauth_client_secret? }; secrets go to the key ring
                    # (mcp_registry.upsert_server), a sign-in per account is mcp_oauth.py.
                    try:
                        from vaf.core.mcp_registry import upsert_server

                        _ms_scope = manager.get_connection_user(websocket) if manager else None
                        _ms_role  = manager.get_connection_user_role(websocket) if manager else None
                        _ms_admin = is_admin_identity(_ms_role, _ms_scope)
                        if not _ms_admin:
                            await websocket.send_json({"type": "mcp_server_error", "error": "Admin permission required to manage MCP servers.", "code": "admin_required"})
                        else:
                            _ms_name = (data.get("name") or "").strip()
                            upsert_server(
                                _ms_name,
                                command=data.get("command") or "",
                                transport=data.get("transport") or "stdio",
                                url=data.get("url") or "",
                                enabled=bool(data.get("enabled", True)),
                                permission_level=data.get("permission_level") or "write",
                                env=data.get("env") if isinstance(data.get("env"), dict) else None,
                                token=data.get("token") or None,
                                clear_token=bool(data.get("clear_token")),
                                auth=data.get("auth") if isinstance(data.get("auth"), str) else None,
                                oauth_client_id=data.get("oauth_client_id") if isinstance(data.get("oauth_client_id"), str) else None,
                                oauth_client_secret=data.get("oauth_client_secret") or None,
                                clear_oauth_client_secret=bool(data.get("clear_oauth_client_secret")),
                            )
                            agent = manager.agent_instance if manager else None
                            if agent and hasattr(agent, "reload_mcp_tools"):
                                agent.reload_mcp_tools()
                            # Return the refreshed list with the reply so the UI updates without a refetch.
                            await websocket.send_json({"type": "mcp_server_saved", "name": _ms_name, "servers": _mcp_servers_payload(agent, admin=_ms_admin)})
                            await _broadcast_tools_update(manager)
                    except Exception as e:
                        await websocket.send_json({"type": "mcp_server_error", "error": describe_error(e), "code": "failed"})

                elif type == "delete_mcp_server":
                    # Remove an MCP server from mcp_servers.json, then hot-reload. Payload: { name }
                    try:
                        from vaf.core.mcp_registry import remove_server

                        _md_scope = manager.get_connection_user(websocket) if manager else None
                        _md_role  = manager.get_connection_user_role(websocket) if manager else None
                        _md_admin = is_admin_identity(_md_role, _md_scope)
                        if not _md_admin:
                            await websocket.send_json({"type": "mcp_server_error", "error": "Admin permission required to manage MCP servers.", "code": "admin_required"})
                        else:
                            _md_name = (data.get("name") or "").strip()
                            remove_server(_md_name)       # and its secrets in the key ring
                            agent = manager.agent_instance if manager else None
                            if agent and hasattr(agent, "reload_mcp_tools"):
                                agent.reload_mcp_tools()
                            # Return the refreshed list with the reply so the UI updates without a refetch.
                            await websocket.send_json({"type": "mcp_server_deleted", "name": _md_name, "servers": _mcp_servers_payload(agent, admin=_md_admin)})
                            await _broadcast_tools_update(manager)
                    except Exception as e:
                        await websocket.send_json({"type": "mcp_server_error", "error": describe_error(e), "code": "failed"})

                elif type == "test_mcp_server":
                    # Probe a server config (without saving) so the admin can validate it in the
                    # editor. Payload: { name?, command, transport?, url?, env?, token?, auth? } - an
                    # empty token or env value falls back to the stored one (the token only on the
                    # saved server's host, mcp_registry.probe_mcp_server); a server with a sign-in per
                    # account is tested as the tester's own account. Reply: mcp_server_test_result.
                    try:
                        from vaf.core.config import Config as _CfgMcp
                        from vaf.core.mcp_registry import probe_mcp_server

                        _tm_scope = manager.get_connection_user(websocket) if manager else None
                        _tm_role  = manager.get_connection_user_role(websocket) if manager else None
                        _tm_admin = is_admin_identity(_tm_role, _tm_scope)
                        if not _tm_admin:
                            await websocket.send_json({"type": "mcp_server_test_result", "connected": False, "tool_count": 0, "tools": [], "error": "Admin permission required.", "code": "admin_required"})
                        else:
                            _tm_env = data.get("env") if isinstance(data.get("env"), dict) else {}
                            _tm_cfg = {
                                "command": (data.get("command") or "").strip(),
                                "transport": (data.get("transport") or "stdio").strip(),
                                "url": (data.get("url") or "").strip(),
                                "env": {str(k): str(v) for k, v in _tm_env.items()},
                                "auth": (data.get("auth") or "").strip() if isinstance(data.get("auth"), str) else "",
                            }
                            _tm_timeout = float(_CfgMcp.get("mcp_discovery_timeout_seconds", 5) or 5)
                            # Off the event loop: the test waits up to its timeout on the server,
                            # and every other connection's messages would wait with it.
                            _tm_res = await asyncio.to_thread(
                                probe_mcp_server, _tm_cfg, _tm_timeout,
                                name=(data.get("name") or "").strip(),
                                token=data.get("token") or None, user_scope_id=_tm_scope)
                            await websocket.send_json({"type": "mcp_server_test_result", **_tm_res})
                    except Exception as e:
                        await websocket.send_json({"type": "mcp_server_test_result", "connected": False, "tool_count": 0, "tools": [], "error": describe_error(e), "code": "failed"})

                elif type == "update_custom_tool_permissions":
                    # Change which users can see a custom tool.
                    # Payload: { name: str, shared_with: list[str] }
                    #   shared_with: ["*"] → all users
                    #   shared_with: []    → admin only
                    #   shared_with: ["<scope_id>", ...] → specific users
                    try:
                        from vaf.core import custom_tools_registry as _ctr

                        _pp_scope = manager.get_connection_user(websocket) if manager else None
                        _pp_role  = manager.get_connection_user_role(websocket) if manager else None
                        _pp_is_admin = is_admin_identity(_pp_role, _pp_scope)
                        if not _pp_is_admin:
                            await websocket.send_json({
                                "type": "custom_tool_error",
                                "error": "Admin permission required to change tool permissions.",
                                "code": "admin_required",
                            })
                        else:
                            _pp_name       = (data.get("name") or "").strip()
                            _pp_shared     = data.get("shared_with", ["*"])
                            _ctr.update_tool_permissions(_pp_name, _pp_shared)

                            await websocket.send_json({
                                "type": "custom_tool_permissions_updated",
                                "name":        _pp_name,
                                "shared_with": _pp_shared,
                            })
                            # Broadcast so other clients refresh their tool lists
                            await _broadcast_tools_update(manager)

                    except Exception as e:
                        await websocket.send_json({
                            "type": "custom_tool_error",
                            "error": describe_error(e),
                            "code": "failed",
                        })

                elif type == "get_custom_tool_source":
                    # Return the Python source code of a custom tool for the editor.
                    # Payload: { name: str }
                    # Admin-only — non-admins must not be able to exfiltrate source.
                    try:
                        from vaf.core import custom_tools_registry as _ctr

                        _gs_scope = manager.get_connection_user(websocket) if manager else None
                        _gs_role  = manager.get_connection_user_role(websocket) if manager else None
                        _gs_is_admin = is_admin_identity(_gs_role, _gs_scope)
                        if not _gs_is_admin:
                            await websocket.send_json({
                                "type": "custom_tool_error",
                                "error": "Admin permission required to view tool source.",
                                "code": "admin_required",
                            })
                        else:
                            _gs_name   = (data.get("name") or "").strip()
                            _gs_source = _ctr.get_tool_source(_gs_name)
                            await websocket.send_json({
                                "type": "custom_tool_source",
                                "name":   _gs_name,
                                "source": _gs_source or "",
                            })

                    except Exception as e:
                        await websocket.send_json({
                            "type": "custom_tool_error",
                            "error": describe_error(e),
                            "code": "failed",
                        })
                
                elif type == "get_custom_tool_users":
                    # Return non-admin users for the share picker in CustomToolEditor.
                    # Admin-only: non-admins have no reason to query the user list.
                    try:

                        _gu_scope = manager.get_connection_user(websocket) if manager else None
                        _gu_role  = manager.get_connection_user_role(websocket) if manager else None
                        _gu_is_admin = is_admin_identity(_gu_role, _gu_scope)
                        if not _gu_is_admin:
                            await websocket.send_json({
                                "type": "custom_tool_error",
                                "error": "Admin permission required.",
                                "code": "admin_required",
                            })
                        else:
                            # Reuse the existing /api/users logic by querying the DB directly
                            try:
                                from vaf.auth.database import get_auth_db
                                from vaf.auth.models import LocalUser
                                from sqlalchemy import select as _sa_select
                                async with get_auth_db() as _db:
                                    _result = await _db.execute(
                                        _sa_select(LocalUser).where(LocalUser.is_active == True)
                                    )
                                    _users = _result.scalars().all()
                                    _user_list = [
                                        {
                                            "id":            str(u.id),
                                            "username":      u.username,
                                            "user_scope_id": str(u.user_scope_id),
                                            "role":          u.role,
                                        }
                                        for u in _users
                                        if u.role != "admin"  # admins always see everything; no point including them
                                    ]
                            except Exception:
                                _user_list = []
                            await websocket.send_json({
                                "type":  "custom_tool_users",
                                "users": _user_list,
                            })
                    except Exception as e:
                        await websocket.send_json({
                            "type": "custom_tool_error",
                            "error": describe_error(e),
                            "code": "failed",
                        })

                elif type == "get_workflows":
                    # Return list of available workflow templates
                    try:
                        from vaf.workflows.templates import list_templates
                        workflows = list_templates()
                        await websocket.send_json({
                            "type": "workflows_list",
                            "workflows": workflows
                        })
                    except Exception as e:
                        await websocket.send_json({
                            "type": "workflows_list",
                            "workflows": [],
                            "error": describe_error(e),
                            "code": "failed"
                        })

                elif type == "get_workflow_run_state":
                    # "Is the run my panel is showing actually still going?"
                    #
                    # Workflow panel events are fire and forget (no queue, no replay, no
                    # sequence numbers), so a socket that dies mid-run leaves the panel stuck
                    # on the last state it received, with no way for the client to detect the
                    # gap (live incident 2026-07-20). This is how it asks instead of guessing.
                    #
                    # Scoped to the session the CLIENT names, verified against the connection's
                    # own subscription (Rule 4.4): a fresh connection is auto-subscribed to the
                    # newest session, so answering from the connection alone would report about
                    # a different run than the one on screen.
                    _rs_req = str(data.get("sessionId") or "").strip()
                    _rs_conn = str(manager.get_session_for_connection(websocket) or "").strip()
                    _rs_session = _rs_req or _rs_conn
                    _rs_wf = str(data.get("workflowId") or "").strip()
                    _rs_template = str(data.get("templateId") or "").strip()
                    try:
                        if _rs_req and _rs_conn and _rs_req != _rs_conn:
                            # Never answer about a session this connection is not on.
                            _rs_state = "unknown"
                        else:
                            from vaf.core.subagent_ipc import get_ipc as _rs_get_ipc
                            _rs_state = _rs_get_ipc().workflow_run_state_for_session(
                                _rs_session, _rs_template
                            )
                    except Exception:
                        _rs_state = "unknown"
                    await websocket.send_json({
                        "type": "workflow_run_state",
                        "workflowId": _rs_wf,
                        "sessionId": _rs_session,
                        "state": _rs_state,   # running | paused | ended | unknown
                    })

                elif type == "create_workflow":
                    _wf_scope       = manager.get_connection_user(websocket)
                    _wf_role        = manager.get_connection_user_role(websocket)
                    _wf_is_admin = is_admin_identity(_wf_role, _wf_scope)
                    if not _wf_is_admin:
                        await websocket.send_json({
                            "type": "workflow_error",
                            "error": "Admin permission required to create workflows.",
                            "code": "admin_required",
                        })
                    else:
                        try:
                            import os as _os_wf
                            import re as _re_wf
                            from vaf.workflows.templates import (list_templates, reload_workflows,
                                                                 workflow_text_problem,
                                                                 write_workflow_file)

                            _wf_id       = str(cmd.get("workflow_id") or "").strip()
                            _wf_name     = str(cmd.get("name") or "").strip()
                            _wf_desc     = str(cmd.get("description") or "").strip()
                            _wf_triggers = [str(t) for t in (cmd.get("triggers") or []) if str(t).strip()]
                            _wf_steps    = cmd.get("steps") or []

                            if not _re_wf.match(r'^[a-z][a-z0-9_]*$', _wf_id):
                                raise InvalidCommand(f"workflow_id must be lowercase snake_case, got '{_wf_id}'")
                            # `con.py` is a device on Windows, and an over-long id no file anywhere.
                            portable_entry_name(f"{_wf_id}.py")
                            if not _wf_name:
                                raise InvalidCommand("name is required")
                            if workflow_text_problem("name", _wf_name):
                                raise InvalidCommand(workflow_text_problem("name", _wf_name))
                            if not _wf_steps:
                                raise InvalidCommand("at least one step is required")

                            _user_wf_dir = _os_wf.path.expanduser("~/.vaf/workflows")
                            _os_wf.makedirs(_user_wf_dir, exist_ok=True)
                            _wf_path = _os_wf.path.join(_user_wf_dir, f"{_wf_id}.py")

                            if _os_wf.path.exists(_wf_path):
                                raise CommandConflict(
                                    f"Workflow '{_wf_id}' already exists. "
                                    "Use update_workflow to modify it."
                                )

                            _wf_dict = {
                                "name": _wf_name,
                                "description": _wf_desc,
                                "triggers": _wf_triggers,
                                "steps": _wf_steps,
                            }
                            write_workflow_file(_wf_path, _wf_dict,
                                                ["User-created workflow"])

                            reload_workflows()
                            await websocket.send_json({"type": "workflow_created", "workflow_id": _wf_id})
                            await websocket.send_json({"type": "workflows_list", "workflows": list_templates()})
                        except Exception as e:
                            await websocket.send_json({"type": "workflow_error", "error": describe_error(e), "code": _answer_code(e)})

                elif type == "update_workflow":
                    _wf_scope       = manager.get_connection_user(websocket)
                    _wf_role        = manager.get_connection_user_role(websocket)
                    _wf_is_admin = is_admin_identity(_wf_role, _wf_scope)
                    if not _wf_is_admin:
                        await websocket.send_json({
                            "type": "workflow_error",
                            "error": "Admin permission required to update workflows.",
                            "code": "admin_required",
                        })
                    else:
                        try:
                            import os as _os_wf
                            from vaf.workflows.templates import (is_builtin_workflow, list_templates,
                                                                 reload_workflows, workflow_text_problem,
                                                                 write_workflow_file)

                            _wf_id       = str(cmd.get("workflow_id") or "").strip()
                            _wf_name     = str(cmd.get("name") or "").strip()
                            _wf_desc     = str(cmd.get("description") or "").strip()
                            _wf_triggers = [str(t) for t in (cmd.get("triggers") or []) if str(t).strip()]
                            _wf_steps    = cmd.get("steps") or []

                            # The id becomes a file name: one entry, never a path
                            # (PathEscape is a ValueError and answers as workflow_error).
                            safe_entry_name(f"{_wf_id}.py")
                            if not _wf_name:
                                raise InvalidCommand("name is required")
                            if workflow_text_problem("name", _wf_name):
                                raise InvalidCommand(workflow_text_problem("name", _wf_name))
                            if not _wf_steps:
                                raise InvalidCommand("at least one step is required")

                            _user_wf_dir = _os_wf.path.expanduser("~/.vaf/workflows")
                            _wf_path = _os_wf.path.join(_user_wf_dir, f"{_wf_id}.py")

                            if not _os_wf.path.exists(_wf_path):
                                # No user file: a built-in id is refused as it always was; an
                                # id that names no workflow at all (deleted in another tab) is
                                # missing, not a built-in.
                                if is_builtin_workflow(_wf_id):
                                    raise InvalidCommand(
                                        f"Workflow '{_wf_id}' is a built-in workflow and cannot be modified."
                                    )
                                raise CommandTargetMissing(f"Workflow '{_wf_id}' does not exist.")

                            _wf_dict = {
                                "name": _wf_name,
                                "description": _wf_desc,
                                "triggers": _wf_triggers,
                                "steps": _wf_steps,
                            }
                            write_workflow_file(_wf_path, _wf_dict,
                                                ["User-created workflow"])

                            reload_workflows()
                            await websocket.send_json({"type": "workflow_updated", "workflow_id": _wf_id})
                            await websocket.send_json({"type": "workflows_list", "workflows": list_templates()})
                        except Exception as e:
                            await websocket.send_json({"type": "workflow_error", "error": describe_error(e), "code": _answer_code(e)})

                elif type == "delete_workflow":
                    _wf_scope       = manager.get_connection_user(websocket)
                    _wf_role        = manager.get_connection_user_role(websocket)
                    _wf_is_admin = is_admin_identity(_wf_role, _wf_scope)
                    if not _wf_is_admin:
                        await websocket.send_json({
                            "type": "workflow_error",
                            "error": "Admin permission required to delete workflows.",
                            "code": "admin_required",
                        })
                    else:
                        try:
                            import os as _os_wf
                            from vaf.workflows.templates import (is_builtin_workflow, list_templates,
                                                                 reload_workflows)

                            _wf_id = str(cmd.get("workflow_id") or "").strip()
                            # One entry, never a path (PathEscape answers as workflow_error).
                            safe_entry_name(f"{_wf_id}.py")
                            _user_wf_dir = _os_wf.path.expanduser("~/.vaf/workflows")
                            _wf_path = _os_wf.path.join(_user_wf_dir, f"{_wf_id}.py")

                            if not _os_wf.path.exists(_wf_path):
                                if is_builtin_workflow(_wf_id):
                                    raise InvalidCommand(
                                        f"Workflow '{_wf_id}' is a built-in workflow and cannot be deleted."
                                    )
                                raise CommandTargetMissing(f"Workflow '{_wf_id}' does not exist.")

                            _os_wf.remove(_wf_path)
                            reload_workflows()
                            await websocket.send_json({"type": "workflow_deleted", "workflow_id": _wf_id})
                            await websocket.send_json({"type": "workflows_list", "workflows": list_templates()})
                        except Exception as e:
                            await websocket.send_json({"type": "workflow_error", "error": describe_error(e), "code": _answer_code(e)})

                # ─────────────────────────────────────────────────────────────
                # SKILLS (Anthropic Agent Skills / SKILL.md). The second routing
                # tier under workflows: file I/O mirrors the workflow handlers;
                # visibility/scoping mirrors the custom-tools handlers.
                # ─────────────────────────────────────────────────────────────
                elif type == "get_skills":
                    try:
                        from vaf.skills.templates import list_skills as _list_skills
                        _sk_scope = manager.get_connection_user(websocket) if manager else None
                        _sk_role  = manager.get_connection_user_role(websocket) if manager else None
                        _sk_is_admin = is_admin_identity(_sk_role, _sk_scope)
                        _filter_scope = None if _sk_is_admin else _sk_scope
                        # Admins also see invalid skills so they can fix them in the editor.
                        _skills = _list_skills(user_scope_id=_filter_scope, include_invalid=_sk_is_admin)
                        if _sk_is_admin:
                            from vaf.core import skills_registry as _skr_g
                            for _s in _skills:
                                _s["can_manage"] = True
                                _s["source"] = _skr_g.get_skill_md_source(_s["id"]) or ""
                        else:
                            for _s in _skills:
                                _s["can_manage"] = False
                        await websocket.send_json({"type": "skills_list", "skills": _skills})
                    except Exception as e:
                        await websocket.send_json({"type": "skills_list", "skills": [], "error": describe_error(e), "code": "failed"})

                elif type == "get_skill_source":
                    # Return the raw SKILL.md text for the editor (admin-only).
                    try:
                        from vaf.core import skills_registry as _skr
                        _ss_scope = manager.get_connection_user(websocket) if manager else None
                        _ss_role  = manager.get_connection_user_role(websocket) if manager else None
                        _ss_is_admin = is_admin_identity(_ss_role, _ss_scope)
                        if not _ss_is_admin:
                            await websocket.send_json({"type": "skill_error", "error": "Admin permission required to view skill source.", "code": "admin_required"})
                        else:
                            _ss_id = (cmd.get("skill_id") or "").strip()
                            _ss_src = _skr.get_skill_md_source(_ss_id)
                            await websocket.send_json({"type": "skill_source", "skill_id": _ss_id, "source": _ss_src or ""})
                    except Exception as e:
                        await websocket.send_json({"type": "skill_error", "error": describe_error(e), "code": "failed"})

                elif type in ("create_skill", "update_skill"):
                    _sk_scope = manager.get_connection_user(websocket)
                    _sk_role  = manager.get_connection_user_role(websocket)
                    _sk_is_admin = is_admin_identity(_sk_role, _sk_scope)
                    if not _sk_is_admin:
                        await websocket.send_json({"type": "skill_error", "error": "Admin permission required to manage skills.", "code": "admin_required"})
                    else:
                        try:
                            import yaml as _yaml_sk
                            from vaf.core import skills_registry as _skr
                            from vaf.skills.skill_md import (
                                parse_skill_md_text as _parse_text,
                                parse_skill_meta as _parse_meta,
                            )
                            from vaf.skills.templates import reload_skills as _reload_sk

                            _is_update = (type == "update_skill")
                            _sk_id = _skr.validate_skill_id(cmd.get("skill_id") or "", new=not _is_update)

                            # The editor may send raw SKILL.md, or name/description/body.
                            _raw = (cmd.get("skill_md") or "").strip()
                            if _raw:
                                _content = _raw if _raw.endswith("\n") else _raw + "\n"
                            else:
                                _name = (cmd.get("name") or "").strip()
                                _desc = (cmd.get("description") or "").strip()
                                _body = cmd.get("body") or ""
                                # MERGE, never replace: the format allows keys this
                                # editor has no field for (metadata, license,
                                # allowed-tools), and rebuilding the frontmatter from
                                # two fields deleted every one of them - so editing an
                                # imported skill once stripped what its author wrote.
                                # Only the two fields the editor owns are overwritten.
                                _keep: dict = {}
                                try:
                                    _existing_folder = _skr.resolve_skill_folder(_sk_id)
                                    if _existing_folder is not None:
                                        _prev = _parse_meta(_existing_folder / "SKILL.md")
                                        if isinstance(_prev, dict):
                                            _keep = dict(_prev.get("frontmatter") or {})
                                except Exception:
                                    _keep = {}
                                _keep["name"] = _name
                                _keep["description"] = _desc
                                _fm = _yaml_sk.safe_dump(
                                    _keep, sort_keys=False, allow_unicode=True,
                                ).strip()
                                _content = f"---\n{_fm}\n---\n\n{_body}\n"

                            # Validate BEFORE writing so a bad edit never clobbers a good skill.
                            _parsed = _parse_text(_content, _sk_id)
                            if not _parsed["valid"]:
                                raise InvalidCommand(f"invalid skill: {_parsed['error']}")

                            # resolve_skill_folder counts the shipped copy too. Updating
                            # a shipped skill IS the supported customisation: the save
                            # lands in the user dir and replaces the shipped copy at
                            # discovery. Creating under a shipped id is refused the same
                            # way any taken id is - it would shadow a working skill.
                            _sk_resolved = _skr.resolve_skill_folder(_sk_id)
                            if _is_update and _sk_resolved is None:
                                raise CommandTargetMissing(f"Skill '{_sk_id}' does not exist. Use create_skill.")
                            if not _is_update and _sk_resolved is not None:
                                raise CommandConflict(f"Skill '{_sk_id}' already exists. Use update_skill to modify it.")

                            # Security scan the instruction body. HIGH risk blocks unless the
                            # admin explicitly overrides; the result is recorded either way.
                            from vaf.skills.scanner import scan_skill_md_text as _scan_text_fn, format_findings as _fmt_findings
                            _scan = _scan_text_fn(_content)
                            _blocked = _scan["level"] == "high" and not cmd.get("override")
                            try:
                                from vaf.skills.scanner import emit_skill_security_event as _emit_sk
                                if _blocked:
                                    _emit_sk("skill_blocked", "editor", _sk_id, _scan)
                                elif _scan["level"] == "high":
                                    _emit_sk("skill_override", "editor", _sk_id, _scan)
                            except Exception:
                                pass
                            if _blocked:
                                await websocket.send_json({
                                    "type": "skill_error",
                                    "error": _fmt_findings(_scan),
                                    "code": "blocked",
                                    "scan": {"score": _scan["score"], "level": _scan["level"], "findings": _scan["findings"]},
                                    "can_override": True,
                                })
                            else:
                                _skr.save_skill_md(_sk_id, _content)

                                # shared_with: explicit value wins; on update keep existing if omitted.
                                _shared = cmd.get("shared_with")
                                if _shared is None:
                                    _existing = _skr.get_skill_manifest_entry(_sk_id) or {}
                                    _shared = _existing.get("shared_with", ["*"])
                                _skr.register_skill(
                                    _sk_id,
                                    created_by=(manager.get_connection_username(websocket) or "admin"),
                                    shared_with=_shared,
                                    scan=_scan,
                                )
                                _reload_sk()
                                await websocket.send_json({
                                    "type": "skill_updated" if _is_update else "skill_created",
                                    "skill_id": _sk_id,
                                })
                                await _broadcast_skills_update(manager)
                        except Exception as e:
                            await websocket.send_json({"type": "skill_error", "error": describe_error(e), "code": _answer_code(e)})

                elif type == "delete_skill":
                    _sk_scope = manager.get_connection_user(websocket)
                    _sk_role  = manager.get_connection_user_role(websocket)
                    _sk_is_admin = is_admin_identity(_sk_role, _sk_scope)
                    if not _sk_is_admin:
                        await websocket.send_json({"type": "skill_error", "error": "Admin permission required to delete skills.", "code": "admin_required"})
                    else:
                        try:
                            from vaf.core import skills_registry as _skr
                            from vaf.skills.templates import reload_skills as _reload_sk
                            _sk_id = (cmd.get("skill_id") or "").strip()
                            _skr.delete_skill(_sk_id)
                            _reload_sk()
                            await websocket.send_json({"type": "skill_deleted", "skill_id": _sk_id})
                            await _broadcast_skills_update(manager)
                        except Exception as e:
                            await websocket.send_json({"type": "skill_error", "error": describe_error(e), "code": "failed"})

                elif type == "update_skill_permissions":
                    # Change which users can see a skill (mirror update_custom_tool_permissions).
                    try:
                        from vaf.core import skills_registry as _skr
                        _sk_scope = manager.get_connection_user(websocket) if manager else None
                        _sk_role  = manager.get_connection_user_role(websocket) if manager else None
                        _sk_is_admin = is_admin_identity(_sk_role, _sk_scope)
                        if not _sk_is_admin:
                            await websocket.send_json({"type": "skill_error", "error": "Admin permission required to change skill permissions.", "code": "admin_required"})
                        else:
                            _sk_id = (cmd.get("skill_id") or "").strip()
                            _shared = cmd.get("shared_with", ["*"])
                            _skr.update_skill_permissions(_sk_id, _shared)
                            await websocket.send_json({"type": "skill_permissions_updated", "skill_id": _sk_id, "shared_with": _shared})
                            await _broadcast_skills_update(manager)
                    except Exception as e:
                        await websocket.send_json({"type": "skill_error", "error": describe_error(e), "code": "failed"})

                elif type == "upload_skill":
                    # Import an uploaded skill .zip (folder bundle). Payload:
                    #   { data: base64(zip), shared_with?: list[str] }
                    _sk_scope = manager.get_connection_user(websocket)
                    _sk_role  = manager.get_connection_user_role(websocket)
                    _sk_is_admin = is_admin_identity(_sk_role, _sk_scope)
                    if not _sk_is_admin:
                        await websocket.send_json({"type": "skill_error", "error": "Admin permission required to upload skills.", "code": "admin_required"})
                    else:
                        _tmpzip = None
                        try:
                            import base64 as _b64m
                            import os as _os_sk
                            import tempfile as _tf_sk
                            from vaf.core import skills_registry as _skr
                            from vaf.skills.templates import reload_skills as _reload_sk
                            from vaf.skills.scanner import SkillScanBlocked as _SkillScanBlocked

                            _raw_bytes = _b64m.b64decode(cmd.get("data") or "")
                            if not _raw_bytes:
                                raise InvalidCommand("no zip data received")
                            _fd, _tmpzip = _tf_sk.mkstemp(suffix=".zip")
                            with _os_sk.fdopen(_fd, "wb") as _f:
                                _f.write(_raw_bytes)
                            try:
                                _sid = _skr.import_skill_zip(
                                    _tmpzip,
                                    created_by=(manager.get_connection_username(websocket) or "admin"),
                                    shared_with=cmd.get("shared_with") or ["*"],
                                    override=bool(cmd.get("override")),
                                )
                            except _SkillScanBlocked as _blk:
                                await websocket.send_json({
                                    "type": "skill_error",
                                    "error": str(_blk),
                                    "code": "blocked",
                                    "scan": {"score": _blk.scan["score"], "level": _blk.scan["level"], "findings": _blk.scan["findings"]},
                                    "can_override": True,
                                })
                            else:
                                _reload_sk()
                                await websocket.send_json({"type": "skill_created", "skill_id": _sid})
                                await _broadcast_skills_update(manager)
                        except Exception as e:
                            await websocket.send_json({"type": "skill_error", "error": describe_error(e), "code": _answer_code(e)})
                        finally:
                            if _tmpzip:
                                try:
                                    import os as _os_sk2
                                    _os_sk2.unlink(_tmpzip)
                                except OSError:
                                    pass

                elif type == "get_trusted_sources":
                    try:
                        payload = _get_trusted_sources_for_ui()
                        await websocket.send_json({
                            "type": "trusted_sources_list",
                            **payload
                        })
                    except Exception as e:
                        await websocket.send_json({
                            "type": "trusted_sources_list",
                            "categories": [],
                            "error": describe_error(e),
                            "code": "failed"
                        })

                elif type in TRUSTED_SOURCE_WRITES and not manager.connection_is_admin(websocket):
                    await websocket.send_json({
                        "type": "trusted_source_updated",
                        "ok": False,
                        "error": "Admin permission required to change trusted sources.",
                        "code": "admin_required"
                    })

                elif type == "add_trusted_source":
                    try:
                        category_id = (cmd.get("category_id") or "").strip() or "custom"
                        name = (cmd.get("name") or "").strip()
                        url = (cmd.get("url") or "").strip()
                        domain = _trusted_source_domain(url)
                        if not name or not url:
                            await websocket.send_json({"type": "trusted_source_updated", "ok": False, "error": "name and url required", "code": "invalid_command"})
                        elif domain is None:
                            await websocket.send_json({"type": "trusted_source_updated", "ok": False, "error": "This is not a web address.", "code": "invalid_command"})
                        else:
                            await asyncio.to_thread(_add_trusted_source, category_id, name, url, domain)
                            payload = _get_trusted_sources_for_ui()
                            await websocket.send_json({"type": "trusted_source_updated", "ok": True, "categories": payload.get("categories", [])})
                    except Exception as e:
                        await websocket.send_json({"type": "trusted_source_updated", "ok": False, "error": describe_error(e), "code": "failed"})

                elif type == "create_trusted_category":
                    try:
                        name = (cmd.get("name") or "").strip()
                        if not name:
                            await websocket.send_json({"type": "trusted_source_updated", "ok": False, "error": "Category name required", "code": "invalid_command"})
                        elif not await asyncio.to_thread(_create_trusted_category, name):
                            await websocket.send_json({"type": "trusted_source_updated", "ok": False, "error": "Category name already exists", "code": "conflict"})
                        else:
                            payload = _get_trusted_sources_for_ui()
                            await websocket.send_json({"type": "trusted_source_updated", "ok": True, "categories": payload.get("categories", [])})
                    except Exception as e:
                        await websocket.send_json({"type": "trusted_source_updated", "ok": False, "error": describe_error(e), "code": "failed"})

                elif type == "delete_trusted_category":
                    try:
                        category_id = (cmd.get("category_id") or cmd.get("categoryId") or "").strip()
                        if not category_id:
                            await websocket.send_json({"type": "trusted_source_updated", "ok": False, "error": "category_id required", "code": "invalid_command"})
                        elif not await asyncio.to_thread(_delete_trusted_category, category_id):
                            await websocket.send_json({"type": "trusted_source_updated", "ok": False, "error": "Only custom categories can be deleted", "code": "invalid_command"})
                        else:
                            payload = _get_trusted_sources_for_ui()
                            await websocket.send_json({"type": "trusted_source_updated", "ok": True, "categories": payload.get("categories", [])})
                    except Exception as e:
                        await websocket.send_json({"type": "trusted_source_updated", "ok": False, "error": describe_error(e), "code": "failed"})

                elif type == "remove_trusted_source":
                    try:
                        domain = (cmd.get("domain") or "").strip().lower()
                        is_custom = bool(cmd.get("is_custom"))
                        if not domain:
                            await websocket.send_json({"type": "trusted_source_updated", "ok": False, "error": "domain required", "code": "invalid_command"})
                        else:
                            await asyncio.to_thread(_remove_trusted_source, domain, is_custom)
                        payload = _get_trusted_sources_for_ui()
                        await websocket.send_json({"type": "trusted_source_updated", "ok": True, "categories": payload.get("categories", [])})
                    except Exception as e:
                        await websocket.send_json({"type": "trusted_source_updated", "ok": False, "error": describe_error(e), "code": "failed"})

                # AUTOMATIONS. Every branch that reads or changes the task store asks
                # `AutomationAccess`: the unscoped `AutomationManager()` holds every account's
                # tasks, and a root task runs as the machine owner, so a lane that reaches it by
                # id hands one account another's automation. A foreign id answers exactly like a
                # missing one. `create_automation` writes into the connection's own scope only.
                elif type == "get_automations":
                    try:
                        from vaf.core.automation import AutomationAccess
                        user_scope_id = manager.get_connection_user(websocket) if manager else None
                        stored_role = manager.get_connection_user_role(websocket) if manager else None
                        access = AutomationAccess(user_scope_id, stored_role)
                        automations_list = await asyncio.get_running_loop().run_in_executor(
                            None, _automations_listing, access)
                        await websocket.send_json({
                            "type": "automations_list",
                            "automations": automations_list
                        })
                    except Exception as e:
                        await websocket.send_json({
                            "type": "automations_list",
                            "automations": [],
                            "error": describe_error(e),
                            "code": _answer_code(e)
                        })

                elif type == "create_automation":
                    try:
                        from vaf.core.automation import AutomationManager, AutomationTask
                        user_scope_id = manager.get_connection_user(websocket) if manager else None
                        if not str(user_scope_id or "").strip():
                            # Unreachable while every socket carries a scope; a scopeless one must
                            # not fall through to the global store.
                            await websocket.send_json({
                                "type": "create_automation_result",
                                "ok": False,
                                "error": "No account on this connection",
                                "code": "access_denied",
                            })
                            continue
                        mgr = AutomationManager(user_scope_id=user_scope_id)
                        prompt = (cmd.get("prompt") or "").strip()
                        if not prompt:
                            await websocket.send_json({
                                "type": "create_automation_result",
                                "ok": False,
                                "error": "prompt is required",
                                "code": "invalid_command"
                            })
                            continue
                        frequency = (cmd.get("frequency") or "daily").lower()
                        time_str = (cmd.get("time") or "06:00").strip()
                        if ":" not in time_str:
                            time_str = f"{int(time_str or 0) % 24:02d}:00"
                        else:
                            parts = time_str.split(":", 1)
                            h = max(0, min(23, int(parts[0] or 0)))
                            m = max(0, min(59, int(parts[1] or 0) if len(parts) > 1 else 0))
                            time_str = f"{h:02d}:{m:02d}"
                        name = (cmd.get("name") or "").strip() or (prompt[:50] + ("..." if len(prompt) > 50 else ""))
                        description = (cmd.get("description") or "").strip() or prompt[:200]
                        # Read as the clock rule needs them by AutomationTask itself
                        # (coerce_schedule_fields), like every other lane's.
                        weekday = cmd.get("weekday")
                        day = cmd.get("day")
                        # An event trigger replaces the clock: read at the boundary,
                        # and from here on the task has no time and no clock job.
                        from vaf.core.automation_triggers import read_trigger
                        trigger = read_trigger(cmd.get("trigger"))
                        if trigger is not None:
                            frequency, time_str = "on_event", ""
                        task = AutomationTask(
                            name=name,
                            description=description,
                            prompt=prompt,
                            frequency=frequency,
                            time=time_str,
                            weekday=weekday if frequency == "weekly" else None,
                            day=day if frequency == "monthly" else None,
                            enabled=True,
                            user_scope_id=user_scope_id,
                            trigger=trigger,
                        )
                        can_create, err_msg = mgr.check_can_create_automation(new_time=time_str, new_frequency=frequency)
                        if not can_create and err_msg:
                            await websocket.send_json({
                                "type": "create_automation_result",
                                "ok": False,
                                "error": err_msg[:500],
                                "code": "conflict"
                            })
                            continue
                        mgr.create(task)
                        await websocket.send_json({
                            "type": "create_automation_result",
                            "ok": True,
                            "automation": _automation_wire(task),
                        })
                    except Exception as e:
                        await websocket.send_json({
                            "type": "create_automation_result",
                            "ok": False,
                            "error": describe_error(e),
                            "code": _answer_code(e)
                        })

                elif type == "delete_automation":
                    try:
                        from vaf.core.automation import AutomationAccess
                        user_scope_id = manager.get_connection_user(websocket) if manager else None
                        stored_role = manager.get_connection_user_role(websocket) if manager else None
                        task_id = (cmd.get("task_id") or cmd.get("id") or "").strip()
                        if not task_id:
                            await websocket.send_json({"type": "delete_automation_result", "ok": False, "error": "task_id required", "code": "invalid_command"})
                            continue
                        mgr, _task = AutomationAccess(user_scope_id, stored_role).get(task_id)
                        ok = bool(mgr is not None and mgr.delete(task_id, permanent=True))
                        await websocket.send_json({"type": "delete_automation_result", "ok": ok})
                    except Exception as e:
                        await websocket.send_json({"type": "delete_automation_result", "ok": False, "error": describe_error(e), "code": _answer_code(e)})

                elif type == "update_automation":
                    try:
                        from vaf.core.automation import AutomationAccess
                        user_scope_id = manager.get_connection_user(websocket) if manager else None
                        stored_role = manager.get_connection_user_role(websocket) if manager else None
                        task_id = (cmd.get("task_id") or cmd.get("id") or "").strip()
                        if not task_id:
                            await websocket.send_json({"type": "update_automation_result", "ok": False, "error": "task_id required", "code": "invalid_command"})
                            continue
                        mgr, task = AutomationAccess(user_scope_id, stored_role).get(task_id)
                        if mgr is None or task is None:
                            await websocket.send_json({"type": "update_automation_result", "ok": False, "error": "Automation not found", "code": "not_found"})
                            continue
                        # day, weekday and enabled are coerced where every lane's update
                        # lands (AutomationManager.update, coerce_schedule_fields).
                        update_params = {}
                        for key in ("name", "description", "prompt", "frequency", "time", "weekday", "day", "enabled"):
                            if key in cmd and cmd[key] is not None:
                                update_params[key] = cmd[key]
                        if isinstance(cmd.get("trigger"), dict):
                            # Applied AFTER the ordinary fields: an event trigger replaces
                            # the clock, and a frequency or time sent beside it must not
                            # put a clock back on the task.
                            from vaf.core.automation_triggers import read_trigger
                            _trigger = read_trigger(cmd.get("trigger"))
                            if _trigger is not None:
                                update_params.update(trigger=_trigger, frequency="on_event", time="")
                        if not update_params:
                            await websocket.send_json({"type": "update_automation_result", "ok": False, "error": "No fields to update", "code": "invalid_command"})
                            continue
                        if "time" in update_params:
                            new_time = update_params["time"]
                            if isinstance(new_time, str) and ":" in new_time:
                                parts = new_time.strip().split(":", 1)
                                h = max(0, min(23, int(parts[0] or 0)))
                                m = max(0, min(59, int(parts[1] or 0) if len(parts) > 1 else 0))
                                update_params["time"] = f"{h:02d}:{m:02d}"
                                new_time = update_params["time"]
                            new_frequency = update_params.get("frequency", task.frequency)
                            can_update, err_msg = mgr.check_can_update_automation(task_id=task_id, new_time=str(new_time), new_frequency=new_frequency)
                            if not can_update and err_msg:
                                await websocket.send_json({
                                    "type": "update_automation_result",
                                    "ok": False,
                                    "error": (err_msg[:500] if err_msg else "Time too close to another automation"), "code": "conflict",
                                })
                                continue
                        updated = mgr.update(task_id, **update_params)
                        if not updated:
                            await websocket.send_json({"type": "update_automation_result", "ok": False, "error": "Update failed", "code": "failed"})
                            continue
                        await websocket.send_json({
                            "type": "update_automation_result",
                            "ok": True,
                            "automation": _automation_wire(updated),
                        })
                    except Exception as e:
                        await websocket.send_json({"type": "update_automation_result", "ok": False, "error": describe_error(e), "code": _answer_code(e)})

                elif type == "get_automation_notes":
                    try:
                        from vaf.core.automation_planner import list_notes
                        user_scope_id = manager.get_connection_user(websocket) if manager else None
                        notes = await asyncio.to_thread(list_notes, user_scope_id)
                        await websocket.send_json({"type": "automation_notes_list", "notes": notes})
                    except Exception as e:
                        await websocket.send_json({"type": "automation_notes_list", "notes": [], "error": describe_error(e), "code": _answer_code(e)})

                elif type == "get_automation_todos":
                    try:
                        from vaf.core.automation_planner import list_todos
                        user_scope_id = manager.get_connection_user(websocket) if manager else None
                        todos = await asyncio.to_thread(list_todos, user_scope_id)
                        await websocket.send_json({"type": "automation_todos_list", "todos": todos})
                    except Exception as e:
                        await websocket.send_json({"type": "automation_todos_list", "todos": [], "error": describe_error(e), "code": _answer_code(e)})

                elif type == "get_thinking_workspace_handoffs":
                    try:
                        from vaf.core.thinking_workspace import list_pending_handoffs

                        user_scope_id = manager.get_connection_user(websocket) if manager else None
                        handoffs = list_pending_handoffs(user_scope_id)
                        await websocket.send_json({"type": "thinking_workspace_handoffs_list", "handoffs": handoffs})
                    except Exception as e:
                        await websocket.send_json({"type": "thinking_workspace_handoffs_list", "handoffs": [], "error": describe_error(e), "code": "failed"})

                elif type == "approve_thinking_workspace_handoff":
                    try:
                        from vaf.core.thinking_workspace import (HandoffAlreadyDecided,
                                                                 HandoffBusy, HandoffNotSaved,
                                                                 approve_handoff, get_handoff)

                        user_scope_id = manager.get_connection_user(websocket) if manager else None
                        task_id = (cmd.get("task_id") or "").strip()
                        handoff_id = (cmd.get("handoff_id") or "").strip()
                        if not task_id or not handoff_id:
                            await websocket.send_json({
                                "type": "thinking_workspace_handoff_result",
                                "ok": False,
                                "action": "approve",
                                "error": "task_id and handoff_id required",
                                "code": "invalid_command",
                            })
                            continue
                        # Lookup and decision. A filesystem error here names the server's
                        # data path and is answered like a missing handoff; a handoff decided
                        # before is not applied again. Everything after a saved decision is
                        # best effort and never changes the answer to "not found". The
                        # decision runs on its own pool, one per account at a time, and a
                        # wait for another decision's lock happens on this loop between
                        # attempts (`_decide_handoff`), never holding a worker.
                        refusal, refusal_code = "handoff not found", "not_found"
                        try:
                            ok = await _decide_handoff(user_scope_id, approve_handoff,
                                                       user_scope_id, task_id, handoff_id)
                        except HandoffAlreadyDecided:
                            ok, refusal, refusal_code = False, "handoff already decided", "conflict"
                        except HandoffBusy:
                            ok, refusal, refusal_code = False, "handoff is being decided", "busy"
                        except HandoffNotSaved:
                            ok, refusal, refusal_code = False, "handoff decision not saved", "failed"
                        except OSError:
                            ok = False
                        if not ok:
                            # Nothing was decided: no log line and no notification that
                            # would read as a decision.
                            await websocket.send_json({
                                "type": "thinking_workspace_handoff_result",
                                "ok": False,
                                "action": "approve",
                                "task_id": task_id,
                                "handoff_id": handoff_id,
                                "automation_action_result": None,
                                "error": refusal,
                                "code": refusal_code,
                            })
                            continue
                        handoff = None
                        try:
                            handoff = get_handoff(user_scope_id, task_id, handoff_id)
                        except Exception as _hf_err:
                            log("API", f"handoff {handoff_id} approved; re-read failed: {_hf_err!r}")
                        action_result = handoff.get("automation_action_result") if isinstance(handoff, dict) else None
                        await _announce_handoff_approved(websocket, user_scope_id, task_id,
                                                         handoff_id, action_result)
                        await websocket.send_json({
                            "type": "thinking_workspace_handoff_result",
                            "ok": True,
                            "action": "approve",
                            "task_id": task_id,
                            "handoff_id": handoff_id,
                            "automation_action_result": action_result,
                            "error": None,
                        })
                    except Exception as e:
                        await websocket.send_json({
                            "type": "thinking_workspace_handoff_result",
                            "ok": False,
                            "action": "approve",
                            "error": describe_error(e),
                            "code": "failed",
                        })

                elif type == "reject_thinking_workspace_handoff":
                    try:
                        from vaf.core.thinking_workspace import (HandoffAlreadyApproved,
                                                                 HandoffAlreadyDecided,
                                                                 HandoffBusy, HandoffNotSaved,
                                                                 reject_handoff)
                        from vaf.core.user_notifications import append_notification

                        user_scope_id = manager.get_connection_user(websocket) if manager else None
                        task_id = (cmd.get("task_id") or "").strip()
                        handoff_id = (cmd.get("handoff_id") or "").strip()
                        # A lone surrogate (a valid JSON escape) cannot be encoded; the
                        # notification below would fail on it like the handoff save did.
                        reason = (str(cmd.get("reason") or "").strip()
                                  .encode("utf-8", errors="replace").decode("utf-8"))
                        if not task_id or not handoff_id:
                            await websocket.send_json({
                                "type": "thinking_workspace_handoff_result",
                                "ok": False,
                                "action": "reject",
                                "error": "task_id and handoff_id required",
                                "code": "invalid_command",
                            })
                            continue
                        # Same phases as approve: only the lookup and decision may answer
                        # "not found"; the notification after a saved decision is best effort.
                        refusal, refusal_code = "handoff not found", "not_found"
                        try:
                            ok = await _decide_handoff(user_scope_id, reject_handoff,
                                                       user_scope_id, task_id, handoff_id,
                                                       reason=reason)
                        except HandoffAlreadyApproved as approved:
                            # An approval claimed earlier had already created its automation;
                            # the reject finished it. Not rejected, and the account is told
                            # what was created, as after an approve.
                            await _announce_handoff_approved(websocket, user_scope_id, task_id,
                                                             handoff_id, approved.action_result)
                            await websocket.send_json({
                                "type": "thinking_workspace_handoff_result",
                                "ok": False,
                                "action": "reject",
                                "task_id": task_id,
                                "handoff_id": handoff_id,
                                "automation_action_result": approved.action_result,
                                "error": "handoff already approved",
                                "code": "conflict",
                            })
                            continue
                        except HandoffAlreadyDecided:
                            ok, refusal, refusal_code = False, "handoff already decided", "conflict"
                        except HandoffBusy:
                            ok, refusal, refusal_code = False, "handoff is being decided", "busy"
                        except HandoffNotSaved:
                            ok, refusal, refusal_code = False, "handoff decision not saved", "failed"
                        except OSError:
                            ok = False
                        if not ok:
                            await websocket.send_json({
                                "type": "thinking_workspace_handoff_result",
                                "ok": False,
                                "action": "reject",
                                "task_id": task_id,
                                "handoff_id": handoff_id,
                                "error": refusal,
                                "code": refusal_code,
                            })
                            continue
                        try:
                            append_notification(
                                user_scope_id,
                                kind="system",
                                title="Workspace handoff rejected",
                                status="success",
                                summary="\n".join(
                                    [
                                        "Action: reject",
                                        f"Task: {task_id}",
                                        f"Handoff: {handoff_id}",
                                        f"Reason: {(reason or 'n/a')[:500]}",
                                    ]
                                ),
                                task_id=task_id,
                                handoff_id=handoff_id,
                                action="reject",
                            )
                        except Exception as _nf_err:
                            log("API", f"handoff {handoff_id} reject notification failed: {_nf_err!r}")
                        await websocket.send_json(
                            {
                                "type": "new_log",
                                "entry": {
                                    "timestamp": time.time(),
                                    "message": f"Thinking Workspace handoff rejected ({handoff_id}).",
                                    "source": "System",
                                },
                            }
                        )
                        await websocket.send_json({
                            "type": "thinking_workspace_handoff_result",
                            "ok": True,
                            "action": "reject",
                            "task_id": task_id,
                            "handoff_id": handoff_id,
                            "error": None,
                        })
                    except Exception as e:
                        await websocket.send_json({
                            "type": "thinking_workspace_handoff_result",
                            "ok": False,
                            "action": "reject",
                            "error": describe_error(e),
                            "code": "failed",
                        })

                elif type == "get_notifications":
                    try:
                        from vaf.core.user_notifications import get_notifications
                        user_scope_id = manager.get_connection_user(websocket) if manager else None
                        limit = min(100, max(1, int(cmd.get("limit") or 50)))
                        notifications = get_notifications(user_scope_id, limit=limit)
                        await websocket.send_json({"type": "notifications_list", "notifications": notifications})
                    except Exception as e:
                        await websocket.send_json({"type": "notifications_list", "notifications": [], "error": describe_error(e), "code": "failed"})

                elif type == "create_automation_note":
                    # The page's name for the new entry: the answer gives it back.
                    from vaf.core.app_link.room import client_line_id
                    entry_id = client_line_id(cmd.get("client_id"))
                    try:
                        from vaf.core.automation_planner import add_note
                        user_scope_id = manager.get_connection_user(websocket) if manager else None
                        title = cmd.get("title")
                        content = (cmd.get("content") or "").strip()
                        if not content:
                            await websocket.send_json({"type": "create_automation_note_result", "client_id": entry_id, "ok": False, "error": "content required", "code": "invalid_command"})
                            continue
                        note = await asyncio.to_thread(add_note, user_scope_id, content, title=title)
                        await websocket.send_json({"type": "create_automation_note_result", "client_id": entry_id, "ok": True, "note": note})
                    except Exception as e:
                        await websocket.send_json({"type": "create_automation_note_result", "client_id": entry_id, "ok": False, "error": describe_error(e), "code": _answer_code(e)})

                elif type == "create_automation_todo":
                    # The page's name for the new entry: the answer gives it back.
                    from vaf.core.app_link.room import client_line_id
                    entry_id = client_line_id(cmd.get("client_id"))
                    try:
                        from vaf.core.automation_planner import add_todo
                        user_scope_id = manager.get_connection_user(websocket) if manager else None
                        text = (cmd.get("text") or "").strip()
                        if not text:
                            await websocket.send_json({"type": "create_automation_todo_result", "client_id": entry_id, "ok": False, "error": "text required", "code": "invalid_command"})
                            continue
                        due_at = cmd.get("due_at")
                        todo = await asyncio.to_thread(add_todo, user_scope_id, text, due_at=due_at)
                        await websocket.send_json({"type": "create_automation_todo_result", "client_id": entry_id, "ok": True, "todo": todo})
                    except Exception as e:
                        await websocket.send_json({"type": "create_automation_todo_result", "client_id": entry_id, "ok": False, "error": describe_error(e), "code": _answer_code(e)})

                elif type == "update_automation_todo":
                    try:
                        from vaf.core.automation_planner import update_todo
                        user_scope_id = manager.get_connection_user(websocket) if manager else None
                        todo_id = (cmd.get("id") or "").strip()
                        if not todo_id:
                            await websocket.send_json({"type": "update_automation_todo_result", "ok": False, "error": "id required", "code": "invalid_command"})
                            continue
                        text = cmd.get("text")
                        done = cmd.get("done")
                        due_at = cmd.get("due_at")
                        updated = await asyncio.to_thread(update_todo, user_scope_id, todo_id, text=text, done=done, due_at=due_at)
                        if not updated:
                            await websocket.send_json({"type": "update_automation_todo_result", "ok": False, "error": "Todo not found", "code": "not_found"})
                            continue
                        await websocket.send_json({"type": "update_automation_todo_result", "ok": True, "todo": updated})
                    except Exception as e:
                        await websocket.send_json({"type": "update_automation_todo_result", "ok": False, "error": describe_error(e), "code": _answer_code(e)})

                elif type == "delete_automation_note":
                    try:
                        from vaf.core.automation_planner import delete_note
                        user_scope_id = manager.get_connection_user(websocket) if manager else None
                        note_id = (cmd.get("id") or "").strip()
                        if not note_id:
                            await websocket.send_json({"type": "delete_automation_note_result", "ok": False, "error": "id required", "code": "invalid_command"})
                            continue
                        ok = await asyncio.to_thread(delete_note, user_scope_id, note_id)
                        if not ok:
                            await websocket.send_json({"type": "delete_automation_note_result", "ok": False, "id": None, "error": "Note not found", "code": "not_found"})
                            continue
                        await websocket.send_json({"type": "delete_automation_note_result", "ok": True, "id": note_id})
                    except Exception as e:
                        await websocket.send_json({"type": "delete_automation_note_result", "ok": False, "error": describe_error(e), "code": _answer_code(e)})

                elif type == "delete_automation_todo":
                    try:
                        from vaf.core.automation_planner import delete_todo
                        user_scope_id = manager.get_connection_user(websocket) if manager else None
                        todo_id = (cmd.get("id") or "").strip()
                        if not todo_id:
                            await websocket.send_json({"type": "delete_automation_todo_result", "ok": False, "error": "id required", "code": "invalid_command"})
                            continue
                        ok = await asyncio.to_thread(delete_todo, user_scope_id, todo_id)
                        if not ok:
                            await websocket.send_json({"type": "delete_automation_todo_result", "ok": False, "id": None, "error": "Todo not found", "code": "not_found"})
                            continue
                        await websocket.send_json({"type": "delete_automation_todo_result", "ok": True, "id": todo_id})
                    except Exception as e:
                        await websocket.send_json({"type": "delete_automation_todo_result", "ok": False, "error": describe_error(e), "code": _answer_code(e)})

                elif type == "process_audio":
                    # Process audio for STT: Docker (HTTP) or local (faster-whisper)
                    import tempfile
                    
                    temp_path = None
                    try:
                        audio_b64 = cmd.get("audio")
                        if not audio_b64:
                            await websocket.send_json({
                                "type": "stt_error",
                                "error": "No audio data provided",
                                "code": "invalid_command"
                            })
                            continue

                        audio_data = base64.b64decode(audio_b64)
                        # Use format hint from frontend (wav preferred for Whisper compatibility)
                        audio_format = cmd.get("format", "webm")
                        suffix = ".wav" if audio_format == "wav" else ".webm"
                        mime_type = "audio/wav" if audio_format == "wav" else "audio/webm"

                        with tempfile.NamedTemporaryFile(prefix="vaf_", suffix=suffix, delete=False) as temp_audio:
                            temp_audio.write(audio_data)
                            temp_path = temp_audio.name

                        from vaf.core.speech import SpeechManager
                        sm = SpeechManager.get_instance()
                        if not sm.is_stt_enabled():
                            await websocket.send_json({
                                "type": "stt_error",
                                "error": "STT is disabled in settings",
                                "code": "unavailable"
                            })
                            continue

                        text = ""

                        from vaf.core import speech_api as _speech_api
                        from vaf.core import speech_client
                        from vaf import QueueBusy
                        loop = asyncio.get_running_loop()
                        # Per-speaker language hint keyed on the user's scope (the
                        # language is a trait of the speaker, and the key is
                        # user-isolated); "local" for the no-scope local admin.
                        _stt_user = manager.get_connection_user(websocket) if manager else None
                        _stt_key = _stt_user or "local"
                        # A person is watching the mic spin: they learn their place
                        # (stt_wait) and, past WAIT_LIVE_S, an honest "busy".
                        _stt_on_wait = _queue_wait_sender(websocket, loop, _stt_wait_frame)
                        if _speech_api.resolve_stt_engine() == "docker":
                            # Shared speech client: cloud provider lane first when
                            # speech_stt_provider is set, then Docker Whisper
                            # (/asr with /transcribe fallback, parsing inside).
                            filename = f"audio{suffix}"
                            try:
                                stt_text, _stt_lang = await loop.run_in_executor(
                                    None,
                                    lambda: speech_client.transcribe(
                                        temp_path, mime=mime_type, filename=filename,
                                        cache_key=_stt_key, user_key=_stt_user,
                                        deadline_s=speech_client.WAIT_LIVE_S,
                                        on_wait=_stt_on_wait, busy_raises=True),
                                )
                            except QueueBusy as _busy:
                                await websocket.send_json(_stt_busy_payload(_busy))
                                continue
                            if not stt_text:
                                # Detail is in the server log (speech_client warns). Without
                                # local models there is no container to blame: the provider
                                # answered nothing, or none is set.
                                if not _inference_profile.local_inference_allowed():
                                    _stt_err = ("Speech-to-text gave no text: the provider set under "
                                                "Settings > Voice did not answer, or none is set "
                                                "(this installation runs without local models).")
                                else:
                                    _stt_err = ("Speech-to-text gave no text: no provider answered and the "
                                                "STT container did not either. `vaf repair` starts the "
                                                "services this installation needs.")
                                await websocket.send_json({"type": "stt_error", "error": _stt_err, "code": "unavailable"})
                                continue
                            text = stt_text
                        else:
                            # Local STT: faster-whisper (SINGLETON), in an executor thread
                            # under the `stt_local` queue - never on the event loop.
                            try:
                                text = await loop.run_in_executor(
                                    None,
                                    lambda: speech_client.transcribe_local(
                                        temp_path, _stt_user,
                                        deadline_s=speech_client.WAIT_LIVE_S,
                                        on_wait=_stt_on_wait))
                            except QueueBusy as _busy:
                                await websocket.send_json(_stt_busy_payload(_busy))
                                continue
                            except ImportError as import_error:
                                # Name the SETTING that led here and the REAL reason.
                                # "not installed" used to be printed for every
                                # ImportError, including an installed faster-whisper
                                # whose native dependency does not load (a common
                                # arch mismatch on macOS), which sent people looking
                                # in the wrong place. No installer ships the package,
                                # so choosing this engine at all is the usual cause.
                                await websocket.send_json({
                                    "type": "stt_error",
                                    "error": (
                                        "Local STT (faster-whisper) is selected in "
                                        "Settings > Voice, but it is not usable: "
                                        f"{import_error} Switch the engine to Docker "
                                        "in Settings to use the Whisper container instead."
                                    ),
                                    "code": "unavailable",
                                })
                                continue
                            except Exception as transcribe_error:
                                await websocket.send_json({
                                    "type": "stt_error",
                                    "error": f"Transcription failed: {describe_error(transcribe_error)}",
                                    "code": "failed"
                                })
                                continue

                        # Speaker identification: label the utterance against the
                        # user's voice profile (fail-closed: any problem -> no label).
                        _speaker = None
                        try:
                            from vaf.core import speaker_id as _sid
                            if suffix == ".wav" and _sid.is_enabled() and text.strip():
                                from vaf.core.config import get_local_admin_scope_id
                                _scope = str(manager.get_connection_user(websocket)
                                             or get_local_admin_scope_id())
                                if _sid.load_profile(_scope) is not None:
                                    _wav_bytes = open(temp_path, "rb").read()
                                    loop = asyncio.get_running_loop()
                                    _speaker = await loop.run_in_executor(
                                        None, lambda: _sid.score_wav(_wav_bytes, _scope))
                        except Exception:
                            _speaker = None

                        _payload = {"type": "stt_result", "text": text.strip()}
                        if _speaker:
                            try:
                                from vaf.core import speaker_id as _sid
                                _prof = _sid.load_profile(_scope)
                                _name = ((_prof or {}).get("meta") or {}).get("display_name", "Ich")
                                _payload["text"] = _sid.label_prefix(_speaker, _name) + _payload["text"]
                                _payload["speaker_label"] = _speaker["label"]
                                _payload["speaker_score"] = _speaker["score"]
                            except Exception:
                                pass
                            if _speaker.get("label") != "self":
                                # Non-owner mic turn: speaker_confirm decides whether to
                                # ask the owner - a spoofing check when the transcript
                                # CLAIMS to be the owner, or a restrained adaptive reclaim
                                # on a plain unsure (one pending per scope, cooldown inside).
                                try:
                                    from vaf.core import speaker_confirm as _sc
                                    _uname = manager.get_connection_username(websocket) or "admin"
                                    await loop.run_in_executor(
                                        None, lambda: _sc.maybe_request_confirmation(
                                            _scope, _uname, _wav_bytes, _speaker,
                                            transcript=text, owner_name=_name))
                                except Exception:
                                    pass
                        await websocket.send_json(_payload)
                    except Exception as e:
                        await websocket.send_json({
                            "type": "stt_error",
                            "error": describe_error(e),
                            "code": "failed"
                        })
                    finally:
                        if temp_path and os.path.exists(temp_path):
                            try:
                                os.unlink(temp_path)
                            except Exception:
                                pass
                
                elif type == "speak":
                    # TTS Output: only if Auto TTS is enabled; otherwise skip to avoid loading TTS when disabled.
                    text = cmd.get("text")
                    print(f"[WebSocket] speak request received, text_len={len(text) if text else 0}")
                    if text:
                        tts_enabled = Config.get("speech_tts_enabled", False)
                        print(f"[WebSocket] speech_tts_enabled = {tts_enabled}")
                        if not tts_enabled:
                            print("[WebSocket] TTS disabled, sending stopped state")
                            await websocket.send_json({"type": "tts_state", "status": "stopped"})
                        else:
                            from vaf.core.speech import SpeechManager
                            sm = SpeechManager.get_instance()
                            await websocket.send_json({"type": "tts_state", "status": "loading"})
                            lang = _detect_language_simple(text)
                            print(f"[WebSocket] Detected language: {lang}")
                            # asyncio is already imported at top of file
                            loop = asyncio.get_running_loop()
                            # Local Docker TTS answers within seconds (LAN); cloud
                            # providers legitimately need longer for long texts
                            # (observed: gpt-4o-mini-tts ~45s for a 4-minute answer),
                            # so the budget scales with the configured lane.
                            from vaf.core import speech_api as _sa
                            _TTS_SYNTH_TIMEOUT = 130.0 if _sa.select_tts_backend()[0] else 35.0
                            from vaf.core import speech_client as _sc_speak
                            from vaf import QueueBusy as _SpeakBusy
                            _speak_user = manager.get_connection_user(websocket) if manager else None
                            try:
                                configured_engine = Config.get("speech_tts_engine", "docker")
                                if configured_engine not in ("docker", "chatterbox"):
                                    configured_engine = "docker"
                                print(f"[WebSocket] Calling synthesize_audio with engine={configured_engine}")
                                # The queue wait (WAIT_LIVE_S) sits well below the budget
                                # below, so a refused read-aloud says "busy" instead of
                                # timing out with a thread still waiting behind it.
                                audio_bytes = await asyncio.wait_for(
                                    loop.run_in_executor(
                                        None,
                                        lambda: sm.synthesize_audio(
                                            text, lang, force_engine=configured_engine,
                                            user_key=_speak_user,
                                            deadline_s=_sc_speak.WAIT_LIVE_S,
                                            busy_raises=True),
                                    ),
                                    timeout=_TTS_SYNTH_TIMEOUT,
                                )
                                print(f"[WebSocket] synthesize_audio returned {len(audio_bytes) if audio_bytes else 0} bytes")
                                if audio_bytes:
                                    audio_b64 = base64.b64encode(audio_bytes).decode('utf-8')
                                    print(f"[WebSocket] Sending tts_audio, base64 len={len(audio_b64)}")
                                    await websocket.send_json({
                                        "type": "tts_audio",
                                        "audio": audio_b64,
                                        "format": "wav"
                                    })
                                else:
                                    print("[WebSocket] No audio bytes, sending stopped state")
                                    await websocket.send_json({"type": "tts_state", "status": "stopped"})
                            except _SpeakBusy as _busy:
                                log("WebServer", f"TTS read-aloud refused: {_busy}")
                                await websocket.send_json({"type": "tts_state", "status": "stopped",
                                                           "reason": "busy"})
                            except asyncio.TimeoutError:
                                log("WebServer", f"TTS synthesize timed out after {_TTS_SYNTH_TIMEOUT}s (WebSocket continues)")
                                await websocket.send_json({"type": "tts_state", "status": "stopped"})
                            except Exception as e:
                                print(f"[WebServer] TTS Error: {e}")
                                import traceback
                                traceback.print_exc()
                                await websocket.send_json({"type": "tts_state", "status": "stopped"})
                
                elif type == "stop_speech":
                    # Stop the machine's own player. It is one for the machine and only the
                    # terminal starts it (`host_audio`, vaf/cli/cmd/run.py), so its owner side
                    # may stop it. What a page reads aloud plays in that browser, which has
                    # stopped it already when it sends this.
                    if manager.connection_is_admin(websocket):
                        from vaf.core.speech import SpeechManager
                        SpeechManager.get_instance().stop()

                # ---- Speaker identification (voice profile, guided enrollment) ----
                # All replies are per-connection (websocket.send_json) and all
                # state is keyed on the connection's user_scope_id (isolation).
                # ---- Live-Call: voice-agent first layer ----
                # The tuple is the OUTER door and must list every voice_call_*
                # type the branches below handle. A branch whose type is missing
                # here is dead code that looks alive: the streaming endpointer
                # lane shipped that way (chunk/reset handled inside, never
                # admitted), so the browser streamed microphone audio the server
                # silently discarded while the feature read as available.
                # tests/test_voice_call_wiring.py pins door and branches together.
                elif type in ("voice_call_start", "voice_call_turn", "voice_call_end",
                              "voice_call_chunk", "voice_call_reset"):
                    # ONE door into the voice engine: everything engine-shaped in
                    # this block goes through voice_turn (the same discipline as
                    # agent.py consuming the tool pipeline only through
                    # tool_dispatch). Auth, Config, TTS, TaskQueue and tray
                    # concerns are the handler's own half and stay direct.
                    from vaf.core import voice_turn as _vt
                    from vaf.core.config import get_local_admin_scope_id
                    _scope = str(manager.get_connection_user(websocket) or get_local_admin_scope_id())
                    _conn_key = id(websocket)

                    if type == "voice_call_start":
                        # Base language: identity preferred_language first,
                        # then the configured default_language (the user's
                        # chosen default voice language), then the UI locale.
                        # Per-turn language follow can override on top.
                        from vaf.core.config import Config as _CfgL
                        _cfg_default = (_CfgL.get("default_language", "") or "").strip()
                        _lang = (_cfg_default or cmd.get("ui_lang") or "de")[:2].lower()
                        try:
                            from vaf.auth.user_workspace import get_user_workspace
                            _vuser = manager.get_connection_username(websocket)
                            if _vuser:
                                _pref = ((get_user_workspace(_vuser).get_user_identity() or {})
                                         .get("preferred_language") or "")
                                if str(_pref).strip():
                                    _lang = str(_pref).strip()[:2].lower()
                        except Exception:
                            pass
                        # Chat context: a compact structural digest of the OPEN
                        # chat so the voice agent knows what "here" refers to.
                        # Ownership-gated: never build it from another user's
                        # session (fail-closed skip).
                        _chat_ctx = ""
                        try:
                            _vc_sid = (cmd.get("sessionId") or "").strip()
                            if _vc_sid:
                                _ok_sess, _sess = _ws_session_owner_ok(websocket, _vc_sid)
                                if _ok_sess and _sess is not None:
                                    _chat_ctx = _vt.build_chat_digest(
                                        getattr(_sess, "messages", None) or [])
                        except Exception:
                            _chat_ctx = ""
                        # Agent persona name for the wake-word filter (fuzzy
                        # "you were addressed by name" - see voice_agent.
                        # addressed_by_name). Cached per call, fail-open "".
                        _agent_name = ""
                        _agent_soul = ""
                        try:
                            if _vuser:
                                _ws_p = get_user_workspace(_vuser)
                                _agent_name = str((_ws_p.get_identity() or {}).get("name") or "")
                                # Personality for the first layer: capped, the
                                # voice prompt is latency-bound.
                                _agent_soul = str(_ws_p.get_soul() or "")[:500]
                        except Exception:
                            _agent_name, _agent_soul = "", ""
                        _VOICE_CALLS[_conn_key] = {"history": [], "lang": _lang,
                                                   "scope": _scope, "chat_context": _chat_ctx,
                                                   "agent_name": _agent_name,
                                                   "agent_soul": _agent_soul,
                                                   # Reflex system (VOICE_REFLEX.md): a
                                                   # session/scope key for the durable
                                                   # rolling transcript, and a small
                                                   # ring of recent chime-ins for dedup.
                                                   "session": (cmd.get("sessionId") or str(_conn_key)),
                                                   "chime_recent": [],
                                                   # Set by a hang-up read while one of
                                                   # this call's requests waits in a
                                                   # speech queue (_ReadAhead).
                                                   "cancel": threading.Event()}
                        # The turn pipeline lives in the engine (vaf/core/voice_turn.py);
                        # it SHARES this record as its state - the registry keeps its
                        # exact dict shape and id(websocket) key, which the tray's
                        # model-keepalive probe and the teardown pops depend on.
                        try:
                            from vaf import VoiceTurnEngine
                            _VOICE_CALLS[_conn_key]["engine"] = VoiceTurnEngine(
                                _VOICE_CALLS[_conn_key],
                                log=lambda msg: log("WebServer", msg))
                        except Exception as _eng_e:
                            log("WebServer", f"voice_call engine init failed: {_eng_e}")
                        # Server-side semantic endpointing (opt-in): one StreamEndpointer
                        # PER CALL (per-stream Silero state + the caller's own audio ring,
                        # Rule 4.4 - never shared). The frontend only streams PCM chunks
                        # when `server_endpoint` in voice_call_started says the lane is on.
                        try:
                            _ep_new = _vt.make_endpointer()
                            if _ep_new is not None:
                                _VOICE_CALLS[_conn_key]["endpointer"] = _ep_new
                        except Exception:
                            pass
                        # Pre-warm the speaker-ID extractor in the background: it lazy-loads
                        # on the first score_wav (~seconds), and during that window the owner
                        # scores as 'unsure' and is treated as a guest (formal replies, a
                        # needless 'did you mean me?', side-talk silence) - live solo call:
                        # the owner was mislabeled for the whole cold-load window. Loading it
                        # now means the very first turn is scored correctly. Best-effort, off
                        # the event loop, only when a profile exists to score against.
                        try:
                            asyncio.get_running_loop().run_in_executor(
                                None, lambda: _vt.prewarm_speaker(_scope))
                        except Exception:
                            pass
                        _lane = _vt.lane_status()
                        _lane_ok = _lane["available"]
                        _lane_reason = None
                        if _lane_ok and _lane["dedicated_model"] and not _vt.subagents_hold_model():
                            # Server up but possibly holding the MAIN model
                            # (e.g. right after a chat): pre-warm the swap so
                            # the first voice turn does not pay it.
                            try:
                                _vt.prepare_dedicated_model_async()
                            except Exception:
                                pass
                        if not _lane_ok:
                            _vm_ref = _lane["dedicated_model"]
                            if _vt.subagents_hold_model():
                                # Never load/swap while a sub-agent computes
                                # on the one model: the call opens in the
                                # busy state and heals after the result.
                                _lane_reason = "model_loading"
                            elif _vm_ref:
                                # Dedicated voice model configured: load THAT
                                # (download on first use), not the main model.
                                # On success push model_state so the frontend
                                # self-heal re-sends voice_call_start.
                                _lane_reason = "model_loading"

                                def _vm_ready(ok: bool) -> None:
                                    if not ok:
                                        return
                                    try:
                                        tray_context.set_model_loaded(True)
                                        get_web_interface().push_update({
                                            "type": "model_state",
                                            "loaded": True,
                                            "persistent": tray_context.is_persistent(),
                                            "provider": "local",
                                        })
                                    except Exception:
                                        pass

                                _vt.prepare_dedicated_model_async(on_ready=_vm_ready)
                            elif _lane["exclusive"]:
                                # Local mode with the llama server down: load
                                # the MAIN model directly in a worker thread
                                # (closes the former headless gap - the tray
                                # watchdog is desktop-only and register_
                                # activity alone did nothing without it).
                                # ensure_local_model is lock-serialized and
                                # start_server reuses/waits, so a tray that
                                # also reacts to the heartbeat cannot spawn a
                                # second server. The frontend shows "loading"
                                # and re-sends voice_call_start once the
                                # model_state push reports loaded.
                                _lane_reason = "model_loading"
                                try:
                                    tray_context.register_activity()
                                except Exception:
                                    pass

                                def _main_load_work():
                                    try:
                                        from vaf.core.backend import (ServerManager,
                                                                      ensure_local_model)
                                        _mgr = ServerManager(skip_cleanup=True)
                                        _mpath = _mgr.ensure_model_present()
                                        if _mpath and os.path.exists(_mpath) and \
                                                ensure_local_model(_mpath, reason="voice call start"):
                                            tray_context.set_model_loaded(True)
                                            get_web_interface().push_update({
                                                "type": "model_state",
                                                "loaded": True,
                                                "persistent": tray_context.is_persistent(),
                                                "provider": "local",
                                            })
                                    except Exception as _ml_e:
                                        log("WebServer", f"voice_call main-model load failed: {_ml_e}")

                                threading.Thread(target=_main_load_work,
                                                 name="voice-main-model-load",
                                                 daemon=True).start()
                            else:
                                _lane_reason = "no_model"
                            log("WebServer",
                                f"voice_call_start: lane not ready (reason={_lane_reason})")
                        await websocket.send_json({
                            "type": "voice_call_started",
                            "ok": _lane_ok,
                            "lang": _lang,
                            # exclusive: ONE local model time-shared with the
                            # main agent - the frontend mutes the voice agent
                            # while a delegated task runs.
                            "exclusive": _lane["exclusive"],
                            "reason": _lane_reason,
                            # server_endpoint: the semantic turn-end lane is armed for
                            # this call - the frontend streams mic PCM chunks and lets
                            # voice_turn_end trigger the stop it would otherwise take
                            # from its own silence timer (which stays as the fallback).
                            "server_endpoint": bool(_VOICE_CALLS.get(_conn_key, {}).get("endpointer")),
                        })
                        # Greeting: the agent opens the call (deterministic
                        # line, no LLM round-trip) - also an audio check for
                        # the user. Skipped when the voice lane is deaf.
                        if _lane_ok:
                            try:
                                _greet = _vt.greeting_for(_VOICE_CALLS[_conn_key])
                                from vaf.core.speech import SpeechManager
                                _gsm = SpeechManager.get_instance()
                                loop = asyncio.get_running_loop()
                                _gcancel = _VOICE_CALLS[_conn_key]["cancel"]
                                _ggone = threading.Event()
                                _garmed, _gwait = _call_wait_hooks(websocket, loop)
                                # A refused greeting (QueueBusy) is a failed one: never heard,
                                # so it never happened, as below.
                                _gaudio = await asyncio.wait_for(
                                    _rx.wait(loop.run_in_executor(
                                        None,
                                        functools.partial(_gsm.synthesize_audio,
                                            _greet, _lang, force_engine="docker",
                                            user_key=_scope, deadline_s=_CALL_TTS_WAIT_S,
                                            cancelled=_call_tts_cancelled(_gcancel, _ggone),
                                            on_wait=_gwait, busy_raises=True),
                                    ), _garmed, _gcancel),
                                    timeout=_call_tts_budget("short"),
                                )
                                _call_rec = _VOICE_CALLS.get(_conn_key)
                                if _gaudio and _call_rec is not None:
                                    import base64 as _b64g
                                    # Success-gated on purpose: a greeting whose TTS
                                    # failed was never heard, so it never happened.
                                    _eng_g = _call_rec.get("engine")
                                    if _eng_g is not None:
                                        _eng_g.note_greeting(_greet)
                                    else:
                                        _call_rec["history"].append(
                                            {"role": "assistant", "content": _greet})
                                    await websocket.send_json({
                                        "type": "voice_call_reply",
                                        "user_text": "",
                                        "speaker_label": None,
                                        "reply": _greet,
                                        "audio": _b64g.b64encode(_gaudio).decode("utf-8"),
                                        "delegated": None,
                                        "greeting": True,
                                    })
                            except asyncio.TimeoutError:
                                _ggone.set()   # still queued: leave the line, nobody waits
                                log("WebServer", "voice_call greeting: no audio within its budget")
                            except Exception as _greet_e:
                                log("WebServer", f"voice_call greeting failed: {_greet_e}")

                    elif type == "voice_call_end":
                        _ended = _VOICE_CALLS.pop(_conn_key, None)
                        # Retention: drop the rolling transcript at call end (it is
                        # context, not a record - the age cap would prune it anyway).
                        try:
                            if _ended is not None:
                                _eng_end = _ended.get("engine")
                                if _eng_end is not None:
                                    _eng_end.end()
                                else:
                                    _vt.clear_transcript(_ended.get("scope"), _ended.get("session"))
                        except Exception:
                            pass
                        await websocket.send_json({"type": "voice_call_ended"})

                    elif type == "voice_call_chunk":
                        # Live mic PCM (16 kHz mono int16, base64) for the server-side
                        # endpointer. Pure OBSERVATION: the audio that becomes the turn
                        # still arrives complete via voice_call_turn - this stream only
                        # decides WHEN. The endpointer keys on the connection's call
                        # record, so one user's stream can never touch another's state.
                        _call = _VOICE_CALLS.get(_conn_key)
                        _ep = (_call or {}).get("endpointer")
                        if _ep is None:
                            continue   # lane off or no call: chunks are simply ignored
                        try:
                            import base64 as _b64c
                            _pcm = _b64c.b64decode(cmd.get("pcm") or "")
                            if not _pcm:
                                continue
                            loop = asyncio.get_running_loop()
                            # Silero + (optionally) the judge run off the event loop,
                            # like every other blocking step in the live turn.
                            _verdict = await loop.run_in_executor(None, _ep.feed_pcm, _pcm)
                            if _verdict == "end":
                                await websocket.send_json(
                                    {"type": "voice_turn_end", "reason": "semantic"})
                            elif _verdict == "hold":
                                log("WebServer", "voice_call: semantic endpoint HELD an "
                                                 "unfinished sentence open")
                        except Exception:
                            pass   # fail-open: the browser timer still ends the turn

                    elif type == "voice_call_reset":
                        # Mute toggled / utterance discarded on the client: the stream
                        # state no longer describes reality - drop it entirely.
                        _ep = (_VOICE_CALLS.get(_conn_key) or {}).get("endpointer")
                        if _ep is not None:
                            try:
                                _ep.reset()
                            except Exception:
                                pass

                    elif type == "voice_call_turn":
                        _call = _VOICE_CALLS.get(_conn_key)
                        if _call is None:
                            await websocket.send_json({"type": "voice_call_error", "error": "no_call", "code": "not_found"})
                            continue
                        # OWNERSHIP. The call itself is keyed on the CONNECTION, so it cannot be
                        # hijacked - but a `sessionId` from the payload is used twice deep in this
                        # turn, and both uses act on whatever it names: a speaker-confirmation
                        # request is routed into it, and a delegation is enqueued into it via
                        # TaskQueue().add(session_id=...) carrying THIS caller's scope in the
                        # metadata. That is an injection into another user's work queue, not
                        # merely a misrouted prompt, which is why this branch is gated even though
                        # it never loads a session.
                        if cmd.get("sessionId"):
                            _ok_vc, _ = _ws_session_owner_ok(websocket, cmd.get("sessionId"),
                                                             allow_missing=True)
                            if not _ok_vc:
                                await websocket.send_json({"type": "voice_call_error",
                                                           "error": "session_not_owned", "code": "access_denied"})
                                continue
                        import base64 as _b64v
                        _audio_b64 = cmd.get("audio") or ""
                        if cmd.get("format") != "wav" or not _audio_b64:
                            await websocket.send_json({"type": "voice_call_error", "error": "bad_format", "code": "invalid_command"})
                            continue
                        _wav = _b64v.b64decode(_audio_b64)
                        loop = asyncio.get_running_loop()

                        # The pipeline is the engine (vaf/core/voice_turn.py) - THIS branch is
                        # its consumer: one executor hop in, one wire message out. What stays
                        # here is the wire (decode above, send_json below), TTS with its
                        # per-variant timeouts, and the TaskQueue enqueue - the one external
                        # write, kept visible in the handler on purpose.
                        from vaf.core.voice_turn import timings_report
                        from vaf import VoiceTurnEngine
                        _eng = _call.get("engine")
                        if _eng is None:   # engine init failed at start: build it late
                            _eng = VoiceTurnEngine(_call, log=lambda msg: log("WebServer", msg))
                            _call["engine"] = _eng
                        _tm_browser = cmd.get("timings") or {}
                        _uname_t = manager.get_connection_username(websocket) or ""
                        _sid_t = cmd.get("sessionId") or ""
                        _main_busy_t = bool(cmd.get("main_busy"))
                        _cancel = _call.setdefault("cancel", threading.Event())
                        # The facade's type: a refusal from any speech queue of this call.
                        from vaf import QueueBusy as _CallBusy
                        # While the turn waits in the STT queue the socket is read ahead,
                        # so a hang-up takes the waiting turn out (_ReadAhead).
                        _armed_t, _wait_t = _call_wait_hooks(websocket, loop)
                        _outcome = await _rx.wait(loop.run_in_executor(
                            None,
                            lambda: _eng.turn(
                                _wav, session_id=_sid_t, main_busy=_main_busy_t,
                                pending_task=(cmd.get("pending_task") or ""),
                                username=_uname_t, on_wait=_wait_t,
                                cancelled=_cancel.is_set)), _armed_t, _cancel)

                        if _outcome.kind == "busy":
                            _b = _outcome.busy or {}
                            if _b.get("reason") == "cancelled":
                                continue   # the person hung up while it waited: nothing to say
                            # Honest busy, never silence: the vocabulary line, spoken if a
                            # TTS slot is free within 10 s, else the frontend's busy cue.
                            _busy_lang = _call.get("lang", "de")
                            _busy_text = _vt.busy_line(_call)
                            _busy_audio = None
                            try:
                                from vaf.core.speech import SpeechManager as _SMb
                                _b_sm = _SMb.get_instance()
                                _b_out = await asyncio.wait_for(
                                    loop.run_in_executor(
                                        None, functools.partial(_b_sm.synthesize_audio,
                                            _busy_text, _busy_lang, force_engine="docker",
                                            user_key=_scope, deadline_s=10.0,
                                            busy_raises=True)),
                                    timeout=30.0)
                                if _b_out:
                                    _busy_audio = _b64v.b64encode(_b_out).decode("utf-8")
                            except Exception:
                                _busy_audio = None
                            await websocket.send_json({
                                "type": "voice_call_error", "error": "busy", "code": "busy",
                                # A turn is only ever refused at its STT step; an embedder's
                                # recognizer may carry any resource name.
                                "resource": "stt",
                                "reason": _b.get("reason"),
                                "waited_ms": _b.get("waited_ms", 0),
                                "text": _busy_text, "audio": _busy_audio,
                            })
                            continue

                        if _outcome.error is not None:
                            # `busy_local`: the main chat or a sub-agent holds the local model;
                            # the same turn may go through later. `no_speech` and `llm_failed`
                            # are turns that ran and produced nothing.
                            await websocket.send_json({"type": "voice_call_error",
                                                       "error": _outcome.error,
                                                       "code": ("busy" if _outcome.error == "busy_local"
                                                                else "failed")})
                            continue

                        if _outcome.kind == "silent":
                            await websocket.send_json({
                                "type": "voice_call_reply", "user_text": _outcome.user_text,
                                "speaker_label": _outcome.speaker_label, "reply": "",
                                "audio": None, "delegated": None, "silent": True,
                            })
                            continue

                        if _outcome.kind in ("clarify", "reask", "chime_in"):
                            # Short spoken lines (30 s) and the chime-in (60 s, follows the
                            # remark's own language) - TTS failure degrades to audio=None,
                            # exactly as before; state was already written by the engine.
                            _v_audio = None
                            _v_busy = False
                            _v_gone = threading.Event()
                            try:
                                from vaf.core.speech import SpeechManager as _SMv
                                _v_sm = _SMv.get_instance()
                                _v_lang = (_tts_lang_for(_outcome.reply, _outcome.tts_lang, _v_sm)
                                           if _outcome.tts_follow else _outcome.tts_lang)
                                _armed_v, _wait_v = _call_wait_hooks(websocket, loop)
                                _va_out = await asyncio.wait_for(
                                    _rx.wait(loop.run_in_executor(
                                        None, functools.partial(_v_sm.synthesize_audio,
                                            _outcome.reply, _v_lang, force_engine="docker",
                                            user_key=_scope, deadline_s=_CALL_TTS_WAIT_S,
                                            cancelled=_call_tts_cancelled(_cancel, _v_gone),
                                            on_wait=_wait_v,
                                            busy_raises=True)), _armed_v, _cancel),
                                    timeout=_call_tts_budget(
                                        "chime" if _outcome.kind == "chime_in" else "short"))
                                if _va_out:
                                    _v_audio = _b64v.b64encode(_va_out).decode("utf-8")
                            except (_CallBusy, asyncio.TimeoutError):
                                # No slot, or no audio within the budget: the line goes
                                # out as text, never silently dropped.
                                _v_busy = True
                                _v_gone.set()
                            except Exception:
                                _v_audio = None
                            _v_payload = {
                                "type": "voice_call_reply", "user_text": _outcome.user_text,
                                "speaker_label": _outcome.speaker_label,
                                "reply": _outcome.reply, "audio": _v_audio,
                                "delegated": None, **_outcome.flags,
                            }
                            if _v_busy:
                                _v_payload["tts_busy"] = True
                            await websocket.send_json(_v_payload)
                            continue

                        # kind == "reply": forensic line first (pre-TTS marks, as always),
                        # then the delegation enqueue, then the reply TTS (130 s, follows
                        # the reply's language), then the payload with full timings.
                        log("WebServer",
                            f"voice_call turn: active={_outcome.active_s:.1f}s "
                            f"label={_outcome.speaker_label or '-'} "
                            f"speaker_ok={_outcome.speaker_ok} text={_outcome.user_text[:80]!r} -> "
                            f"reply_len={len(_outcome.reply)} "
                            f"delegate={'yes' if _outcome.delegate else 'no'} "
                            f"reply={_outcome.reply[:100]!r} "
                            f"timings={timings_report(_outcome.marks, _tm_browser)}")

                        # 4. Delegation -> normal main-agent task in this session. The engine
                        # DECIDED; the enqueue - the one external write - happens here.
                        _delegated = None
                        _delegated_turn = None
                        if _outcome.delegate:
                            try:
                                from vaf.core.task_queue import TaskQueue
                                _task_v = TaskQueue().add(
                                    session_id=_sid_t,
                                    input_text=_outcome.delegate,
                                    source="web",
                                    metadata={
                                        "user_scope_id": _call["scope"],
                                        "origin_channel": "voice_call",
                                    },
                                )
                                _delegated = _outcome.delegate
                                _delegated_turn = getattr(_task_v, "turn_id", None)
                            except Exception as _dele:
                                log("WebServer", f"voice_call delegation failed: {_dele}")

                        # 5. Speak the reply (provider lane first inside synthesize_audio).
                        # Speak it in ITS OWN language, not the input language: a model reply
                        # in another language (e.g. Turkish from a German turn) is voiced by
                        # that language's voice when the lane can speak it, else stays on the
                        # call language.
                        _reply_audio = None
                        _reply_busy = False
                        _reply_gone = threading.Event()
                        try:
                            from vaf.core.speech import SpeechManager
                            _sm = SpeechManager.get_instance()
                            _tts_lang = _tts_lang_for(_outcome.reply, _outcome.tts_lang, _sm)
                            if _tts_lang != _outcome.tts_lang:
                                log("WebServer",
                                    f"voice_call: TTS follows reply language "
                                    f"{_outcome.tts_lang}->{_tts_lang}")
                            _armed_r, _wait_r = _call_wait_hooks(websocket, loop)
                            _audio_out = await asyncio.wait_for(
                                _rx.wait(loop.run_in_executor(
                                    None,
                                    functools.partial(_sm.synthesize_audio,
                                        _outcome.reply, _tts_lang, force_engine="docker",
                                        user_key=_scope, deadline_s=_CALL_TTS_WAIT_S,
                                        cancelled=_call_tts_cancelled(_cancel, _reply_gone),
                                        on_wait=_wait_r,
                                        busy_raises=True),
                                ), _armed_r, _cancel),
                                timeout=_call_tts_budget("reply"),
                            )
                            if _audio_out:
                                _reply_audio = _b64v.b64encode(_audio_out).decode("utf-8")
                        except (_CallBusy, asyncio.TimeoutError):
                            # The reply was decided and goes out as text; only its voice got
                            # no TTS slot, or not within its budget (nothing already decided
                            # is withdrawn).
                            _reply_busy = True
                            _reply_gone.set()
                        except Exception:
                            _reply_audio = None
                        _outcome.marks["tts"] = __import__("time").perf_counter()

                        _reply_payload = {
                            "type": "voice_call_reply",
                            "user_text": _outcome.user_text,
                            "speaker_label": _outcome.speaker_label,
                            "reply": _outcome.reply,
                            "audio": _reply_audio,
                            "delegated": _delegated,
                            # Per-stage latency (ms): browser endpoint_wait/encode +
                            # server gate/stt/speaker/policy/llm/tts. Read by the
                            # VoiceCallLayer debug line; absent fields simply not shown.
                            "timings": timings_report(_outcome.marks, _tm_browser),
                        }
                        if _delegated_turn:
                            # The turn the task became, so the call tells its drop from that of
                            # another message of the chat.
                            _reply_payload["delegatedTurnId"] = _delegated_turn
                        if _reply_busy:
                            _reply_payload["tts_busy"] = True
                        await websocket.send_json(_reply_payload)

                elif type in ("speaker_enroll_start", "speaker_enroll_round",
                              "speaker_enroll_finalize", "speaker_enroll_abort",
                              "speaker_enroll_speak", "voice_call_speak",
                              "speaker_profile_get", "speaker_profile_delete"):
                    from vaf.core import speaker_id as _sid
                    from vaf.core.config import get_local_admin_scope_id
                    _scope = manager.get_connection_user(websocket) or get_local_admin_scope_id()
                    _scope = str(_scope)

                    if type == "speaker_enroll_start":
                        info = _sid.enroll_start(_scope, ui_lang=cmd.get("ui_lang", "en"))
                        await websocket.send_json({"type": "speaker_enroll_started", **info})

                    elif type == "speaker_enroll_round":
                        import base64 as _b64
                        _audio_b64 = cmd.get("audio") or ""
                        _fmt = cmd.get("format", "")
                        if _fmt != "wav" or not _audio_b64:
                            await websocket.send_json({
                                "type": "speaker_enroll_round_result",
                                "ok": False, "quality": "bad_format",
                            })
                        else:
                            _wav = _b64.b64decode(_audio_b64)
                            loop = asyncio.get_running_loop()
                            _res = await loop.run_in_executor(
                                None, lambda: _sid.enroll_round(_scope, _wav))
                            await websocket.send_json(
                                {"type": "speaker_enroll_round_result", **_res})

                    elif type == "speaker_enroll_finalize":
                        _name = (cmd.get("display_name") or "").strip() or "Ich"
                        loop = asyncio.get_running_loop()
                        _meta = await loop.run_in_executor(
                            None, lambda: _sid.enroll_finalize(_scope, _name))
                        await websocket.send_json({
                            "type": "speaker_profile",
                            "profile": _meta,
                            "saved": _meta is not None,
                        })

                    elif type == "speaker_enroll_abort":
                        _sid.enroll_abort(_scope)
                        await websocket.send_json({"type": "speaker_enroll_aborted"})

                    elif type in ("speaker_enroll_speak", "voice_call_speak"):
                        # The agent's voice during enrollment/live calls. Distinct
                        # reply type so the chat TTS handler in page.tsx never
                        # reacts to it. Falls back to captions-only (audio=null).
                        _text = (cmd.get("text") or "").strip()
                        if type == "voice_call_speak" and _text:
                            # Strip any reasoning the main model leaked into the result
                            # content (<think>...</think>, or an UNCLOSED block on a stuck/
                            # truncated stream): reasoning must NEVER reach TTS (VOICE_AGENT.md
                            # invariant 3) and must not pollute the call history either. This
                            # also guards the stuck-local-model case where the streamed
                            # content is thinking-only.
                            from vaf.core.voice_turn import strip_spoken_result as _srx
                            _text = _srx(_text)
                            # A delegated result is being announced: the voice
                            # agent's own call history must know it, or on the
                            # next turn it still believes the task is running
                            # (live incident: "the search is still running").
                            _vc = _VOICE_CALLS.get(id(websocket))
                            if _vc is not None:
                                _eng_s = _vc.get("engine")
                                if _eng_s is not None:
                                    _eng_s.note_spoken(_text)
                                else:
                                    _vc["history"].append(
                                        {"role": "assistant", "content": _text[:800]})
                                    _vc["history"] = _vc["history"][-16:]
                        _audio_b64 = None
                        if _text:
                            try:
                                from vaf.core.speech import SpeechManager
                                _sm = SpeechManager.get_instance()
                                _lang = _detect_language_simple(_text)
                                loop = asyncio.get_running_loop()
                                _s_gone = threading.Event()
                                # A refusal (QueueBusy) is captions-only, like a failure.
                                _audio = await asyncio.wait_for(
                                    loop.run_in_executor(
                                        None,
                                        functools.partial(_sm.synthesize_audio,
                                            _text, _lang, force_engine="docker",
                                            user_key=_scope, deadline_s=_CALL_TTS_WAIT_S,
                                            cancelled=_s_gone.is_set, busy_raises=True),
                                    ),
                                    timeout=_call_tts_budget("speak"),
                                )
                                if _audio:
                                    import base64 as _b64s
                                    _audio_b64 = _b64s.b64encode(_audio).decode("utf-8")
                            except asyncio.TimeoutError:
                                _s_gone.set()   # still queued: leave the line
                                _audio_b64 = None
                            except Exception:
                                _audio_b64 = None
                        await websocket.send_json({"type": "speaker_enroll_tts", "audio": _audio_b64})

                    elif type == "speaker_profile_get":
                        _prof = _sid.load_profile(_scope)
                        await websocket.send_json({
                            "type": "speaker_profile",
                            "profile": (_prof or {}).get("meta"),
                            "enabled": _sid.is_enabled(),
                        })

                    elif type == "speaker_profile_delete":
                        _sid.delete_profile(_scope)
                        _sid.enroll_abort(_scope)
                        await websocket.send_json({"type": "speaker_profile", "profile": None})

                elif type == "stop_generation":
                    # Stop the current generation by setting a flag
                    session_id = cmd.get("sessionId") or manager.get_session_for_connection(websocket)
                    # OWNERSHIP. The id comes straight from the payload, and below it stops the
                    # generation for that session and cancels its in-flight attachment indexing.
                    # Without the gate that is a denial of service against another user's work -
                    # no data is read or written, which is why this ranks below
                    # set_sidebar_documents, but "only" interrupting someone else's run is still
                    # acting on a session that is not yours.
                    if session_id:
                        _ok_stop, _ = _ws_session_owner_ok(websocket, session_id, allow_missing=True)
                        if not _ok_stop:
                            log("API", f"Access denied: stop_generation {session_id} not owned by caller")
                            await websocket.send_json(error_frame("access_denied", "Access denied", command=type))
                            continue
                    # Scope (chat-while-subagent-runs): a Stop press while a sub-agent is
                    # active stops ONLY the generation — cancelling a throwaway chat reply
                    # must not destroy a 20-minute coder run. Killing the sub-agent needs
                    # the EXPLICIT scope "all" (the UI's dedicated stop-sub-agent action).
                    # With no active sub-agent, behavior is unchanged.
                    stop_scope = str(cmd.get("scope") or "").strip().lower()
                    if session_id:
                        # The Stop button as a framework function (vaf.core.revocation): the
                        # generation, queued follow-ups, a waiting confirmation and - with the
                        # explicit scope "all" or no sub-agent running - the sub-agents.
                        from vaf import stop_session
                        stopped = stop_session(str(session_id), include_subagents=(stop_scope == "all"))
                        # Cancel any in-flight attachment indexing for this session — the kill
                        # switch must stop the background RAG indexing too, not just generation.
                        try:
                            for _idx_task in list(_active_index_tasks.get(str(session_id), set())):
                                _idx_task.cancel()
                        except Exception:
                            pass
                        dropped = stopped["dropped"]
                        killed = stopped["killed"]
                        subagents_kept = stopped["subagents_kept"]
                        log("WebServer", f"Stop requested for session {session_id}; scope={stop_scope or 'default'}; killed_subagents={killed}; subagents_kept={subagents_kept}; dropped_queued={dropped}")
                        await websocket.send_json({
                            "type": "generation_stopped",
                            "sessionId": session_id,
                            "subagentsKept": subagents_kept,
                        })

                elif type == "restore_context":
                    # The agent reads this chat again from the store, which keeps every message
                    # while the agent's own history is shortened. Nothing stored changes.
                    from vaf.core.session import note_transcript_changed
                    from vaf.core.task_queue import TaskQueue, enqueue_system_command
                    session_id = cmd.get("sessionId") or manager.get_session_for_connection(websocket)
                    if not session_id:
                        continue
                    # The strict gate: a chat that does not exist has nothing to restore.
                    _ok_restore, _stored = _ws_session_owner_ok(websocket, session_id)
                    if not _ok_restore:
                        log("API", f"Access denied: restore_context {session_id} not owned by caller")
                        await websocket.send_json(error_frame("access_denied", "Access denied", command=type))
                        continue
                    _refused = ""
                    if TaskQueue().is_busy_for_session(str(session_id)):
                        # A running turn holds an index into the history it started with.
                        _refused = "busy"
                    elif _stored is None:
                        # An administrator passes the gate without a look at the file. A chat that
                        # cannot be read would leave the agent with an empty one.
                        try:
                            session_mgr.load(str(session_id), restore_state=False, repoint=False)
                        except Exception as e:
                            append_domain_log("webui", f"restore_context {session_id} failed: {_why(e)}")
                            _refused = "error"
                    if _refused:
                        await websocket.send_json({"type": "context_restore", "sessionId": session_id,
                                                   "status": "refused", "reason": _refused})
                        continue
                    # The note is what restores: the next load of this chat rebuilds, a message
                    # that overtakes the command included. The command makes that load come now,
                    # with its figures. When it cannot be queued nothing comes, so the answer is
                    # a refusal. The note stays: one that a background append left is not told
                    # apart from this one, and the rebuild it causes is what was asked for.
                    note_transcript_changed(str(session_id))
                    try:
                        enqueue_system_command(f"LOAD_SESSION:{session_id}",
                                               user_scope_id=manager.get_connection_user(websocket))
                    except Exception as e:
                        append_domain_log("webui", f"LOAD_SESSION:{session_id} not queued: {_why(e)}")
                        await websocket.send_json({"type": "context_restore", "sessionId": session_id,
                                                   "status": "refused", "reason": "error"})
                        continue
                    await websocket.send_json({"type": "context_restore", "sessionId": session_id,
                                               "status": "queued"})

                elif type == "regenerate_last_reply":
                    # Ask the newest exchange again. The person judged the answer
                    # unwanted and said so with a click; the transcript rewinds to
                    # their message and it is asked once more.
                    #
                    # This is not the bounce the never-erase invariant forbids
                    # (vaf/core/agent.py, the team-await gate): that one fired on a
                    # heuristic, mid-turn, against an answer the person wanted. This
                    # fires on an explicit click, between turns, on a settled bubble.
                    # Which is why the gates below are absolute rather than advisory.
                    from vaf.core.task_queue import TaskQueue
                    from vaf.core.session import truncate_to_last_user_turn
                    session_id = cmd.get("sessionId") or manager.get_session_for_connection(websocket)
                    if not session_id:
                        continue
                    # OWNERSHIP. The id comes from the payload and this DELETES stored
                    # messages, so the gate is the strict one: there is nothing to
                    # regenerate in a session that does not exist.
                    _ok_regen, _ = _ws_session_owner_ok(websocket, session_id)
                    if not _ok_regen:
                        log("API", f"Access denied: regenerate_last_reply {session_id} not owned by caller")
                        await websocket.send_json(error_frame("access_denied", "Access denied", command=type))
                        continue
                    _tq_regen = TaskQueue()
                    # Never mid-run. The running turn holds an index into the live
                    # history it captured when it started, so cutting underneath it
                    # misaligns every later slice with no error at all, and the runner
                    # writes the whole session back when it finishes, which would undo
                    # the cut anyway.
                    if _tq_regen.is_busy_for_session(str(session_id)):
                        await websocket.send_json({
                            "type": "regenerate_refused", "sessionId": session_id, "reason": "busy",
                        })
                        continue
                    # Never while a specialist of this chat is still working. Its result
                    # is delivered later and would answer a question no longer in the
                    # transcript, and a sub-agent result is never dropped silently.
                    # PENDING counts as working: a task exists from the moment it is
                    # created, and it only becomes "active" once its process is up, so
                    # checking active alone lets a spawn still in flight slip through.
                    try:
                        from vaf.core.subagent_ipc import get_ipc as _get_ipc_regen
                        _ipc_regen = _get_ipc_regen()
                        if (_ipc_regen.get_active_tasks(session_id=str(session_id))
                                or _ipc_regen.get_pending_tasks(session_id=str(session_id))):
                            await websocket.send_json({
                                "type": "regenerate_refused", "sessionId": session_id, "reason": "subagent",
                            })
                            continue
                    except Exception:
                        pass
                    try:
                        _sm_regen = SessionManager()
                        # repoint=False: reading another session must not change what
                        # "current" means, and must not push its runtime state into the
                        # live registry.
                        _loaded_regen = _sm_regen.load(str(session_id), restore_state=False, repoint=False)
                        _removed_regen = truncate_to_last_user_turn(_loaded_regen)
                        _user_text = str(getattr(_removed_regen, "content", "") or "") if _removed_regen else ""
                        if not _user_text:
                            await websocket.send_json({
                                "type": "regenerate_refused", "sessionId": session_id, "reason": "nothing",
                            })
                            continue
                        _sm_regen.save(_loaded_regen)
                    except Exception as _regen_err:
                        log("WebServer", f"regenerate_last_reply failed for {session_id}: {_regen_err}")
                        await websocket.send_json({
                            "type": "regenerate_refused", "sessionId": session_id, "reason": "error",
                        })
                        continue
                    # The browser keeps its own copy of the transcript and re-injects
                    # anything the server no longer sends as an "orphan". Without this
                    # the discarded answer comes straight back.
                    await websocket.send_json({"type": "context_checkpoint", "session_id": str(session_id)})
                    # The question goes back on screen right away. It was just removed
                    # from the record and the runner only writes it again when the turn
                    # ends, so without this the new answer would appear under the
                    # previous one with nothing asking it, and a turn that uses a tool
                    # would group the two answers into one bubble.
                    from datetime import datetime as _dt_regen
                    _regen_imgs = ((getattr(_removed_regen, "metadata", None) or {}).get("images")) or []
                    _regen_ask = _prompt_entry(_user_text, _dt_regen.now().isoformat(), _regen_imgs)
                    # Every view of this chat, not only the tab that pressed: a second
                    # window on the same session would otherwise keep showing the reply
                    # that no longer exists.
                    await manager.broadcast_to_session(str(session_id), {
                        "type": "history_update",
                        "messages": _history_projection(_loaded_regen, str(session_id),
                                                        [_regen_ask]),
                        "sessionId": str(session_id),
                        "isActive": True,
                        "currentStatus": "thinking",
                    })
                    _regen_scope = manager.get_connection_user(websocket)
                    _regen_username = manager.get_connection_username(websocket)
                    _regen_role = manager.get_connection_user_role(websocket)
                    _regen_meta = {"origin_channel": "web", "task_class": "interactive",
                                   "enqueue_session_id": str(session_id),
                                   # The stored transcript changed under a live agent, whose
                                   # in-memory history is otherwise authoritative: without
                                   # this the worker answers from the reply just discarded.
                                   "force_reload": True}
                    if _regen_scope:
                        _regen_meta["user_scope_id"] = _regen_scope
                        _regen_meta["enqueue_user_scope_id"] = str(_regen_scope)
                    if _regen_username:
                        _regen_meta["username"] = _regen_username
                    if _regen_role:
                        _regen_meta["role"] = _regen_role
                    # The question travels whole, image included. Re-sending the text
                    # alone would re-ask about a picture the model can no longer see,
                    # and the record would lose the attachment with it.
                    if _regen_imgs:
                        _regen_meta["images"] = _regen_imgs
                    manager.subscribe_to_session(websocket, str(session_id))
                    _regen_task = _tq_regen.add(session_id=str(session_id), input_text=_user_text,
                                                source="web", metadata=_regen_meta,
                                                on_wait=_chat_wait_sender(asyncio.get_running_loop(),
                                                                          session_id))
                    # The question is not stored until the turn ends, like a typed one.
                    manager.live_view.set_prompt(str(session_id), getattr(_regen_task, "turn_id", None),
                                                 _regen_ask, owner=_chat_owner(_loaded_regen))
                    log("WebServer", f"Regenerate requested for session {session_id}")

                elif type == "browser_interactive_start":
                    # A person asks to drive the sandbox browser by hand. Identity
                    # comes from the CONNECTION, never the message; ownership of the
                    # chat session whose window will show the stream is the same gate
                    # every session command passes.
                    session_id = cmd.get("sessionId") or manager.get_session_for_connection(websocket)
                    if not session_id:
                        continue
                    _ok_bi, _ = _ws_session_owner_ok(websocket, session_id, allow_missing=True)
                    if not _ok_bi:
                        log("API", f"Access denied: browser_interactive_start {session_id} not owned by caller")
                        await websocket.send_json(error_frame("access_denied", "Access denied", command=type))
                        continue
                    _bi_scope = manager.get_connection_user(websocket)
                    _bi_role = manager.get_connection_user_role(websocket)
                    try:
                        from vaf.core.config import is_admin_identity as _is_admin
                        _bi_admin = _is_admin(_bi_role, _bi_scope)
                    except Exception:
                        _bi_admin = False
                    from vaf.core.browser_interactive import get_manager_for_scope, lease_state
                    from vaf.core.browser_pool import PoolExhausted

                    # Scope-resolved: with the per-user pool on this may START
                    # the caller's own browser instance, which is exactly why
                    # the whole call sits in the executor below.
                    # start() blocks (pool resolve + container probe + cookie
                    # handover): executor, so a slow browser start cannot
                    # starve every other websocket.
                    def _bi_start():
                        try:
                            return get_manager_for_scope(_bi_scope).start(
                                _bi_scope or "", str(session_id),
                                # Always the persistent mode: the person's browser asks about
                                # saving logins itself; a client-sent flag would be a second
                                # switch for the same question and is deliberately not read.
                                save=True,
                                session_name=str(cmd.get("session") or "default").strip() or "default",
                                is_admin=_bi_admin,
                            )
                        except PoolExhausted:
                            # Strict pool: no dedicated instance, and the shared
                            # browser is deliberately not offered. Busy is the
                            # honest answer, with its own reason for the UI.
                            return lease_state("busy", "pool_exhausted")

                    _bi_result = await asyncio.get_running_loop().run_in_executor(
                        None, _bi_start)
                    # Direct reply on top of the manager's broadcast: the opener needs
                    # the verdict even when it is a refusal that no session-scoped
                    # broadcast would reach (busy for a foreign user's lease).
                    await websocket.send_json({
                        "type": "browser_interactive_state",
                        "sessionId": session_id,
                        **_bi_result,
                    })

                elif type == "browser_interactive_stop":
                    # The ACTION is authorised inside stop() against the lease scope; the
                    # sessionId only addresses the direct reply. Gated anyway: a branch
                    # reading a client sessionId without _ws_session_owner_ok passed the
                    # ownership guard only through a string match in a comment far below,
                    # and an invariant held by accident is not held.
                    session_id = cmd.get("sessionId") or manager.get_session_for_connection(websocket)
                    if session_id:
                        _ok_bi, _ = _ws_session_owner_ok(websocket, session_id, allow_missing=True)
                        if not _ok_bi:
                            log("API", f"Access denied: browser_interactive_stop {session_id} not owned by caller")
                            await websocket.send_json(error_frame("access_denied", "Access denied", command=type))
                            continue
                    _bi_scope = manager.get_connection_user(websocket)
                    from vaf.core.browser_interactive import get_manager_for_stop
                    # The stop lands on whichever browser actually holds this
                    # session's (or scope's) lease - and deliberately never
                    # starts a container to have something to stop.
                    _bi_mgr = get_manager_for_stop(_bi_scope or "", str(session_id) if session_id else None)
                    # Owner check happens inside stop() against the lease scope; the
                    # cookie export in there blocks, so executor again.
                    _bi_result = await asyncio.get_running_loop().run_in_executor(
                        None,
                        lambda: _bi_mgr.stop("user", requester_scope=_bi_scope or ""),
                    )
                    if session_id:
                        await websocket.send_json({
                            "type": "browser_interactive_state",
                            "sessionId": session_id,
                            **_bi_result,
                        })

            except json.JSONDecodeError:
                # Not the frame (`read_command` parsed it): a handler's callee that decodes
                # JSON of its own and fails keeps the socket open, as it always did. A `chat`
                # is answered here too (above, "Every `chat` is answered").
                if cmd.get("type") == "chat":
                    await websocket.send_json(error_frame(
                        "failed", "The message could not be taken in; send it again",
                        command=type))
                
    except WebSocketDisconnect:
        manager.disconnect(websocket)
        # Drop any live-call state for this socket. voice_call_end is sent by exactly one
        # frontend site (inside endCall), so an abrupt teardown would leave an orphan behind -
        # and the idle watchdog reads this dict as "a call is live, keep the model loaded",
        # which would pin the local model for the life of the process.
        _VOICE_CALLS.pop(id(websocket), None)
        tray_context.set_websocket_count(len(manager.active_connections)) # Update active count
        log("API", f"WebSocket disconnected. Active: {tray_context.active_websockets}")
        
        # Unregister from connection tracker
        try:
            from vaf.network.connection_tracker import get_tracker
            tracker = get_tracker()
            tracker.unregister_connection(connection_id)
        except Exception:
            pass
        
        # VAF_WEBUI_ACTIVE is NOT popped here any more. It used to mean "a browser is
        # attached right now", and the sub-agent spawn decision read it - so a transient
        # socket drop silently changed process-wide spawn behaviour and a host terminal
        # window popped up for a web-launched sub-agent two minutes later (live incident
        # 2026-07-20). It now means "this process serves a web UI", which is a property of
        # the process and is set once at startup.
    except asyncio.CancelledError:
        # The server ends this connection while a command or the first frames are at work: left
        # in the list, it would be sent to and counted for the life of the process.
        manager.disconnect(websocket)
        _VOICE_CALLS.pop(id(websocket), None)
        tray_context.set_websocket_count(len(manager.active_connections))
        try:
            from vaf.network.connection_tracker import get_tracker
            get_tracker().unregister_connection(connection_id)
        except Exception:
            pass
        raise
    except Exception as e:
        print(f"WebSocket error: {e}")
        manager.disconnect(websocket)
        _VOICE_CALLS.pop(id(websocket), None)   # same reason as the disconnect path above
        tray_context.set_websocket_count(len(manager.active_connections)) # Update active count
        log("API", f"WebSocket error; active now {tray_context.active_websockets}")
        
        # Unregister from connection tracker
        try:
            from vaf.network.connection_tracker import get_tracker
            tracker = get_tracker()
            tracker.unregister_connection(connection_id)
        except Exception:
            pass
        
        # VAF_WEBUI_ACTIVE is NOT popped here any more. It used to mean "a browser is
        # attached right now", and the sub-agent spawn decision read it - so a transient
        # socket drop silently changed process-wide spawn behaviour and a host terminal
        # window popped up for a web-launched sub-agent two minutes later (live incident
        # 2026-07-20). It now means "this process serves a web UI", which is a property of
        # the process and is set once at startup.


# ── agent rooms over the wire ────────────────────────────────────────────────
#
# Deliberately NOT built on the WebUI socket's plumbing, and every omission below is a
# decision rather than an oversight:
#
#   manager.connect()        would accept the socket AND append it to active_connections
#                            (so every WebUI broadcast fans out to a room peer), send it
#                            an unasked-for state_full frame, and make the tray count an
#                            agent as a browser. The socket is accepted directly instead.
#   set_connection_user()    would file a room peer in the same identity table every
#                            ownership check reads, making it indistinguishable from a
#                            browser to _ws_session_owner_ok and everything like it.
#   the local-admin fallback would hand the machine owner's seat to anything that
#                            reaches the port with a token that decodes to nothing. The
#                            WebUI has that fallback so the desktop is not locked out of
#                            its own chats; a room has no such problem, so no credential
#                            means no connection.
#
# The identity work itself lives in vaf/core/a2a/wire.py, which is stricter than the
# WebUI handshake in the ways that matter (an access token only, never a refresh one;
# no scope means no connection; every connection lands in the remote participant lane).

# room_id -> Hub, and room_id -> {peer_id: asyncio.Queue}. Process-local by design: the
# files are the record, so a second process serving the same room is not a second truth,
# only a second accelerator.
_A2A_HUBS: dict = {}
_A2A_OUTBOXES: dict = {}


def _a2a_hub(room):
    """The one hub for a room in this process, created on first use."""
    from vaf.core.a2a.hub import Hub

    existing = _A2A_HUBS.get(room.room_id)
    if existing is not None:
        return existing

    boxes = _A2A_OUTBOXES.setdefault(room.room_id, {})

    def _sink(peer_id, message):
        # Never blocks and never raises: the hub treats delivery as best effort, and a
        # queue that is gone means a peer that disconnected between two frames.
        box = boxes.get(peer_id)
        if box is not None:
            box.put_nowait(message)

    hub = Hub(room, sink=_sink)
    _A2A_HUBS[room.room_id] = hub
    return hub


# ── the VAF-less lane: what a stranger's harness downloads before it can join ──
#
# Both endpoints are deliberately unauthenticated (listed in AUTH_EXEMPT_PATHS):
# a guest holds a join ticket, not an account, and the ticket only works on the
# room socket. Neither response carries user data - the CA certificate is public
# by design (the private key never leaves this machine), and the client file is
# public repository content. What makes the unverified fetches safe for the guest
# is the invitation itself: it carries the CA fingerprint and the file's sha256
# by another route, and the client checks both before anything is spoken.

@router.get("/api/a2a/client.py")
async def a2a_guest_client():
    """The single-file wire client named in every invitation's guest section."""
    from fastapi.responses import Response as _Response

    from vaf.core.a2a.invite import GUEST_CLIENT_REPO_URL, guest_client_path
    path = guest_client_path()
    if path is None:
        # A pip-installed host has no examples/ tree to serve; the repository
        # copy is byte-identical and reachable over publicly verifiable TLS.
        raise HTTPException(status_code=404, detail=(
            "this host cannot serve the client file; fetch the same file from "
            f"{GUEST_CLIENT_REPO_URL}"))
    return _Response(content=path.read_bytes(), media_type="text/x-python",
                     headers={"Content-Disposition": 'attachment; filename="a2a_client.py"'})


@router.get("/api/a2a/ca.pem")
def a2a_guest_ca():
    """The authority a guest pins, checked against the invitation's fingerprint: the last
    certificate of the chain this machine serves (the local CA, or the top of an own
    certificate's chain), the same one the invitation names (ssl_utils.served_authority).

    Open to every admitted device without an account, so it never reads the private key
    (served_chain reads the file the running listeners loaded), and it is a plain def:
    the file read runs in the thread pool, not on the event loop every request shares."""
    from fastapi.responses import Response as _Response

    from vaf.network.ssl_utils import served_authority
    authority = served_authority()
    if authority is None:
        raise HTTPException(status_code=404, detail=(
            "this host has no LAN authority; local network TLS is not enabled"))
    return _Response(content=authority[0], media_type="application/x-pem-file")


# ── the room workspace over the wire: list, fetch, push ─────────────────────
#
# The workspace is a folder on THIS machine; local members reach it through the
# browser's workspace lane. A remote seat holder had no way to it at all - a
# room collaborating on files could talk about them but never exchange them.
# These three endpoints are SEAT-authenticated: the seat travels as a query
# parameter for the same documented reason the socket's credential does (the
# integrated proxy strips Authorization headers), which means the same log
# exposure the ticket already has. Read and write only - DELETING over the
# wire does not exist on purpose: destruction of the shared folder stays with
# the members on the machine that owns it.

_A2A_WORKSPACE_LIST_CAP = 500
_A2A_WORKSPACE_UPLOAD_CAP = 25 * 1024 * 1024


def _a2a_workspace_for_seat(room_id: str, seat: str, request: Request):
    """(room, the real path of its shared folder) for a valid seat, or an HTTPException.

    Only a SEAT opens this door. A ticket is single-use and redeeming it here
    would burn the join a guest still needs; an account token has the whole
    authenticated API. Refusals mirror the socket door: one neutral message,
    no room-existence oracle, one security event.
    """
    from vaf import Room
    from vaf import StoreError, UnsafeName

    ip = connection_client_ip(request)

    def _refuse():
        _emit_sec_ws(f"a2a workspace room={room_id}: seat refused", ip=ip)
        return HTTPException(status_code=403,
                             detail="no seat for that room on this credential")

    seat = str(seat or "").strip()
    if not seat.startswith(Room.SEAT_PREFIX):
        raise _refuse()
    try:
        room = Room.open(room_id)
    except (StoreError, UnsafeName):
        raise _refuse() from None
    try:
        room.redeem_seat(seat)
    except Exception:
        raise _refuse() from None
    from vaf.core.session import folder_where_it_lies
    workspace = room.workspace_dir(create=True)
    workspace = workspace and folder_where_it_lies(workspace)
    if workspace is None:
        raise HTTPException(status_code=404, detail="this room has no workspace")
    return room, workspace


def _a2a_workspace_member_path(workspace, relative: str):
    """The absolute path a relative name may touch, or an HTTPException.

    Relative, no leading slash, no `..`, and the RESOLVED path must stay under
    the workspace's real path as it was judged (`_in_workspace`) - which also
    catches a symlink pointing out.
    """
    if not str(relative or "").strip():
        raise HTTPException(status_code=400, detail="path must be relative, without ..")
    try:
        return _in_workspace(workspace, relative)
    except PathEscape as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/api/a2a/rooms/{room_id}/files")
async def a2a_workspace_list(room_id: str, request: Request,
                             seat: str = Query("")):
    """Every file in the room's shared folder, for a remote seat holder."""
    def _list():
        _room, workspace = _a2a_workspace_for_seat(room_id, seat, request)
        rows = []
        # What the fetch refuses is not listed either.
        try:
            entries = _workspace_walk(workspace).tree(links=True)
        except PathEscape:
            raise HTTPException(status_code=404, detail="this room has no workspace")
        for rel, entry in entries:
            if not entry.is_file:
                continue
            # POSIX on the wire, whatever this host's OS: the listed path is
            # what a remote client hands back to fetch, and a Windows host
            # would otherwise list `sub\a.bin` for a file pushed as `sub/a.bin`.
            rows.append({"path": rel, "size": entry.stat().st_size,
                         "mtime": entry.stat().st_mtime})
            if len(rows) >= _A2A_WORKSPACE_LIST_CAP:
                break
        return {"room": room_id, "files": rows,
                "capped": len(rows) >= _A2A_WORKSPACE_LIST_CAP}

    return await asyncio.to_thread(_list)


@router.get("/api/a2a/rooms/{room_id}/file")
async def a2a_workspace_fetch(room_id: str, request: Request,
                              seat: str = Query(""), path: str = Query("")):
    """One file's bytes, for a remote seat holder."""
    from fastapi.responses import Response as _Response

    def _fetch():
        _room, workspace = _a2a_workspace_for_seat(room_id, seat, request)
        target = _a2a_workspace_member_path(workspace, path)
        # A path the OS cannot look at (a name too long for it) is no file in this workspace,
        # and its OSError would quote the host's absolute workspace path to a remote peer.
        try:
            with open_for_read(target, expect_folder=target.parent) as f:
                return f.read(), target.name
        except (OSError, PathEscape):
            raise HTTPException(status_code=404, detail="no such file in this workspace")

    content, name = await asyncio.to_thread(_fetch)
    return _Response(content=content, media_type="application/octet-stream",
                     headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.post("/api/a2a/rooms/{room_id}/file")
async def a2a_workspace_push(room_id: str, request: Request,
                             seat: str = Query(""), path: str = Query("")):
    """Put one file into the room's shared folder, for a remote seat holder."""
    body = await request.body()
    if len(body) > _A2A_WORKSPACE_UPLOAD_CAP:
        raise HTTPException(status_code=413, detail=(
            f"the upload cap is {_A2A_WORKSPACE_UPLOAD_CAP} bytes"))

    # A room's shared folder is the one place in this tree where bytes arrive from a
    # machine that is not ours, put there by an agent that may not be VAF. That makes
    # it the lane with the least standing trust, so it is gated like every other - and
    # the refusal travels back over the wire as a 403 the remote peer can read.
    _verdict = _inspect_attachment(body, path or "upload", "a2a_room",
                                   ip=connection_client_ip(request))
    if _verdict.blocked:
        raise HTTPException(status_code=403, detail=_verdict.message(path or "the file"))

    def _push():
        from vaf.core.session import chat_folder_for_write
        _room, workspace = _a2a_workspace_for_seat(room_id, seat, request)
        try:
            workspace = Path(chat_folder_for_write(workspace))
            target = _a2a_workspace_member_path(workspace, path)
            target.relative_to(workspace)           # a ValueError when it left the folder
            folder = chat_folder_for_write(target.parent)
            with open_for_write(target, "wb", expect_folder=folder) as f:
                f.write(body)
        except (WriteRefused, ValueError) as e:     # PathEscape is a ValueError
            log("WebServer", f"room file not stored: {e}")
            raise HTTPException(status_code=409, detail=(
                "not stored: the room's folder, or an entry with this name in it, is a link"))
        except OSError as e:
            # The peer chose the path, so a name this host cannot store is the peer's error;
            # any other failure is ours. Neither answer carries the host's workspace path.
            # ERROR_FILENAME_EXCED_RANGE (206) is Windows' word for the same thing.
            if e.errno == errno.ENAMETOOLONG or getattr(e, "winerror", None) == 206:
                raise HTTPException(status_code=400, detail="path is too long for this host")
            raise HTTPException(status_code=500,
                                detail=f"could not store the file: {describe_error(e)}")
        return {"room": room_id,
                "path": target.relative_to(workspace).as_posix(),
                "size": len(body)}

    return await asyncio.to_thread(_push)


@router.websocket("/ws/a2a/{room_id}")
async def a2a_room_endpoint(websocket: WebSocket, room_id: str,
                            token: Optional[str] = Query(None)):
    """One agent, one room, over a socket.

    The credential is either an access token (an account on this machine) or a join
    ticket (an invitation to exactly this room), and it arrives in the query string
    because that is the only carrier that survives the integrated proxy: Authorization
    headers and subprotocols are stripped on the relayed leg, silently and without an
    error anywhere.
    """
    import asyncio
    import json as _json

    from vaf.core.a2a.wire import HandshakeRefused, admit, open_room

    client_ip = _ws_client_ip(websocket)
    credential = token
    if not credential and getattr(websocket, "cookies", None):
        credential = websocket.cookies.get(VAF_TOKEN_COOKIE)

    # ACCEPTED BEFORE THE HANDSHAKE IS JUDGED, and the order is the whole point.
    # A socket that was never accepted cannot carry an application close code: the
    # server's `close(code=4003, reason=...)` reaches the peer as a plain 1000 with
    # an empty reason. Measured against this endpoint, which is how it was found.
    #
    # The cost was that every refusal looked identical from the outside. A wrong
    # ticket, a spent one, an unknown room and a held writer lease all arrived as
    # "the connection ended before the welcome", and the guest client's whole table
    # of close reasons (4001, 4003, 4004, 4009) was unreachable code. A guest agent
    # on another machine read that shrug and guessed at the cause, which is exactly
    # what a refusal is supposed to make unnecessary. This is the one door a stranger
    # knocks on from another machine, so it is the last place that can afford it.
    #
    # Accepting first costs an established socket for the moment it takes to refuse.
    # That is what application close codes are for; the alternative carries none.
    await websocket.accept()

    try:
        # In a thread, like every store touch on this route: the handshake reads
        # the room and may redeem a ticket (crypto plus store writes), and this
        # loop is the one every socket shares - a remote client's connect storm
        # must not stall the WebUI beside it.
        room = await asyncio.to_thread(open_room, room_id)
        identity, seat = await asyncio.to_thread(admit, room, credential or "", client_ip=client_ip)
    except HandshakeRefused as refusal:
        # Mirrored into the security log exactly like a refused WebUI handshake. A room
        # is the one door a stranger can knock on from another machine, so a refusal
        # here is MORE worth seeing on the dashboard than one on the browser socket,
        # not less.
        log("API", f"A2A rejected from {client_ip}: {refusal.reason}")
        _emit_sec_ws(f"a2a room={room_id}: {refusal.reason}", ip=client_ip)
        await websocket.close(code=refusal.code, reason=refusal.reason)
        return
    except Exception as e:                      # pragma: no cover - defensive
        log("API", f"A2A handshake failed from {client_ip}: {e}")
        _emit_sec_ws(f"a2a room={room_id}: handshake failed", ip=client_ip)
        await websocket.close(code=4001, reason="handshake failed")
        return

    hub = _a2a_hub(room)
    outbox: "asyncio.Queue" = asyncio.Queue()
    _A2A_OUTBOXES.setdefault(room.room_id, {})[identity.peer_id] = outbox

    try:
        # The attach scans the store for the backlog - in a thread, so a large
        # room cannot stall the shared event loop while a peer connects.
        lease = await asyncio.to_thread(hub.attach, identity)
    except Exception as e:
        _A2A_OUTBOXES.get(room.room_id, {}).pop(identity.peer_id, None)
        log("API", f"A2A refused {identity.peer_id} in {room.room_id}: {e}")
        await websocket.close(code=4009, reason=describe_error(e))
        return

    # From the moment the lease exists, EVERY exit runs the finally below. The
    # accept and the welcome used to sit outside this protection: a client that
    # vanished between attach and the welcome (a timed-out dialer hanging up)
    # skipped the detach, and its dead lease refused its own reconnects for the
    # full 90 second TTL - each half-successful retry re-arming another dead
    # lease. Measured live as a room gone permanently mute behind "another
    # connection is writing".
    pump = None
    try:
        log("API", f"A2A joined: {identity.peer_id} in {room.room_id} from {client_ip}")
        welcome = {
            "kind": "welcome", "room": room.room_id, "peer": identity.peer_id,
            "role": identity.role, "protocol": "vaf-a2a", "v": 1,
        }
        # The room's half of the handshake, for a peer that arrived over the wire -
        # the same packet a local join answers with. An ADDED key, which rule 1 makes
        # free: an older client keeps reading the four fields it knows and ignores
        # this one. Without it the remote lane would be the poorer implementation of
        # our own protocol, which is the drift this file has paid for elsewhere.
        try:
            welcome["welcome"] = await asyncio.to_thread(room.welcome, identity)
        except Exception:
            pass
        if seat:
            # Handed over exactly once, on the connection that redeemed the ticket. It
            # never appears again: the server keeps only the hash, so a client that
            # drops it has to be invited again - which is the honest outcome for a
            # bearer credential nobody wrote down.
            welcome["seat"] = seat
        await websocket.send_text(_json.dumps(welcome))

        async def _pump() -> None:
            while True:
                message = await outbox.get()
                await websocket.send_text(_json.dumps(message, ensure_ascii=False))

        pump = asyncio.create_task(_pump())
        while True:
            raw = await websocket.receive_text()
            try:
                payload = _json.loads(raw)
            except Exception:
                await websocket.send_text(_json.dumps(
                    {"kind": "ack", "status": "malformed", "reason": "not json"}))
                continue
            if not isinstance(payload, dict):
                await websocket.send_text(_json.dumps(
                    {"kind": "ack", "status": "malformed", "reason": "not an object"}))
                continue
            if str(payload.get("kind") or "") == "renew":
                # Transport, never a frame - it does not touch the store. This is
                # the server half of protocol contract C9 ("leases are renewed
                # while attached"): the hub renews only on successful submits, so
                # a held line that read and thought for longer than the lease TTL
                # lost its write right while connected and receiving - measured
                # by the first foreign agent to hold a session against this
                # endpoint. A LAPSED lease is not silently re-taken: the client
                # is told not_writer and reconnects, so its own cursor decides
                # the backlog and nothing is skipped in between.
                from vaf.core.a2a.hub import NotWriter as _NotWriter
                try:
                    await asyncio.to_thread(hub.renew, identity, lease)
                    ack = {"kind": "ack", "status": "renewed"}
                except _NotWriter as e:
                    ack = {"kind": "ack", "status": "not_writer", "reason": str(e)}
                await websocket.send_text(_json.dumps(ack, ensure_ascii=False))
                continue
            ack = await asyncio.to_thread(hub.submit, identity, lease, payload)
            await websocket.send_text(_json.dumps(ack, ensure_ascii=False))
    except WebSocketDisconnect:
        pass
    except Exception as e:
        log("API", f"A2A socket error for {identity.peer_id}: {e}")
    finally:
        if pump is not None:
            pump.cancel()
        _A2A_OUTBOXES.get(room.room_id, {}).pop(identity.peer_id, None)
        try:
            hub.detach(identity, lease)
        except Exception:
            pass


async def process_uploaded_files(files: list, *, user_scope_id) -> str:
    """
    Process uploaded files and return their text content.
    Mimics CLI @filename behavior by reading file contents and formatting them.
    
    Args:
        files: List of file objects with {name, data, mimeType}
        user_scope_id: the uploader's account, required and keyword-only: a workbook is
            read, calculated and cached as that person; None is the local admin's account,
            never a default a caller falls into by leaving the scope out.
        
    Returns:
        Formatted string with file contents
    """
    import base64
    import tempfile
    import os
    from pathlib import Path
    
    if not files:
        return ""
    
    results = []
    
    for file_obj in files:
        try:
            filename = file_obj.get("name", "unknown")
            file_data = file_obj.get("data", "")
            mime_type = file_obj.get("mimeType", "")
            
            print(f"[WebUI] Processing file: {filename} ({mime_type})")
            
            # Decode base64 data
            if file_data.startswith("data:"):
                # Remove data URL prefix (e.g., "data:application/pdf;base64,")
                file_data = file_data.split(",", 1)[1] if "," in file_data else file_data
            
            decoded_data = base64.b64decode(file_data)

            # Known-bad gate. Before the bytes reach the Librarian, the extractors or
            # the model's context, they are hashed and looked up. A hit is refused and
            # the refusal takes the file's place in the transcript, so the user and the
            # agent both see WHY there is no content here.
            _verdict = _inspect_attachment(decoded_data, filename, "web_chat")
            if _verdict.blocked:
                results.append(f"\n\n--- FILE: {filename} ---\n[BLOCKED] "
                               f"{_verdict.message(filename)}\n----------------\n")
                continue

            # Save to temporary file
            file_ext = Path(filename).suffix or ".txt"
            with tempfile.NamedTemporaryFile(prefix="vaf_", suffix=file_ext, delete=False) as temp_file:
                temp_file.write(decoded_data)
                temp_path = temp_file.name

            try:
                # Use Librarian to read file contents
                from vaf.tools.librarian import LibrarianTool
                librarian = LibrarianTool()
                
                # In a thread, as the sidebar lane below does: a read (a workbook's queue
                # wait and its worker, a PDF's parse) must not stall the event loop that
                # serves every other user's stream. The uploader's scope is the queue key:
                # a workbook's read waits, and is calculated and cached, as that person.
                content = await asyncio.to_thread(
                    lambda: librarian._read_file(Path(temp_path), True, queue_key=user_scope_id))
                
                # Format like CLI does: --- FILE: name ---\nCONTENTS\n----------------
                formatted = (f"\n\n--- FILE: {filename} ---\n{content}"
                             f"{_advisory_note(_verdict)}\n----------------\n")
                results.append(formatted)
                
                print(f"[WebUI] Successfully processed: {filename}")
                
            finally:
                # Clean up temp file
                try:
                    os.unlink(temp_path)
                except:
                    pass
                    
        except Exception as e:
            error_msg = f"\n\n--- FILE: {filename} ---\n[ERROR] Failed to process file: {describe_error(e)}\n----------------\n"
            results.append(error_msg)
            print(f"[WebUI] Error processing {filename}: {e}")
    
    return "".join(results)


def _is_temp_like_filename(name: str) -> bool:
    """True if name looks like our temp file (vaf_xxxxx.ext), so we should not expose it as document name."""
    if not name or not name.startswith("vaf_"):
        return False
    import re
    return bool(re.match(r"^vaf_[a-zA-Z0-9_]+\.[a-zA-Z0-9]+$", name))


def _persist_attached_images_to_files(attached_images: list, session_id, user_scope_id) -> list:
    """Write uploaded chat images to the user-siloed chat attachments folder and return entries
    that reference them by PATH instead of inline base64. Keeps session.json lean and gives the
    agent a real file location (analyze_image / read_file). Per image, on ANY failure the original
    base64 entry is kept so vision never breaks. Only image/* is written; oversized payloads are
    skipped (kept inline)."""
    import base64 as _b64
    import mimetypes as _mt
    from vaf.core.session import save_chat_attachment
    from vaf.core.vision_infer import IMAGE_FILE_MAX_BYTES as _MAX_BYTES
    out = []
    for idx, img in enumerate(attached_images):
        data_b64 = img.get("data") or ""
        mime = img.get("mime_type", "image/jpeg") or "image/jpeg"
        name = img.get("name", "image") or "image"
        if not data_b64 or not str(mime).startswith("image/"):
            out.append(img)
            continue
        try:
            raw_bytes = _b64.b64decode(data_b64)
            if not raw_bytes or len(raw_bytes) > _MAX_BYTES:
                out.append(img)
                continue
            # Known-bad gate. Unlike the two document lanes there is no text channel
            # here, so a blocked image is DROPPED from the list entirely rather than
            # replaced: keeping the inline base64 (this loop's usual fallback) would
            # hand the exact bytes to the vision model that were just refused.
            if _inspect_attachment(raw_bytes, name, "web_chat_image").blocked:
                continue
            # On-disk extension: from the VALIDATED image mime (never trust the uploaded name's
            # extension), so /api/file always serves an image Content-Type. The display name
            # keeps the original.
            ext = _mt.guess_extension(str(mime).split(";")[0].strip()) or ".img"
            saved = save_chat_attachment(raw_bytes, os.path.splitext(name)[0], ext, session_id,
                                         user_scope_id)
            out.append({"name": name, "mime_type": mime, "path": saved} if saved else img)
        except Exception as e:
            log("WebServer", f"attach image to file failed ({name}): {e}")
            out.append(img)  # fall back to inline base64
    return out


async def _notify_attachment_index(manager, session_id: str, kind: str, **extra) -> None:
    """Fail-safe WS broadcast for the attachment indexing-status indicator in the Web UI.
    kind: 'attachment_indexing' (start) | 'attachment_indexed' (done) | 'attachment_index_error'
        | 'attachment_index_cancelled' (stop button)."""
    try:
        await manager.broadcast_to_session(session_id, {"type": kind, "sessionId": session_id, **extra})
    except Exception:
        pass


def _spawn_attachment_index(manager, session_id: str, user_scope_id, contents: list) -> "asyncio.Task":
    """Run attachment RAG indexing as a cancellable background task.

    Indexing used to be awaited inline in the set_sidebar_documents handler, which blocked
    the per-connection WS receive loop for the whole index — so the stop button could not be
    processed mid-index. Running it as a tracked task lets stop_generation cancel it and lets
    the user keep interacting once indexing settles.
    The caller is responsible for sending the initial 'attachment_indexing' notify so the UI
    shows the banner immediately even before this task is scheduled."""
    sid = str(session_id)

    async def _runner():
        try:
            from vaf.memory.attachment_rag import index_session_attachments_async
            await index_session_attachments_async(
                session_id=sid,
                user_scope_id=user_scope_id,
                documents=contents,
            )
            await _notify_attachment_index(manager, sid, "attachment_indexed", count=len(contents))
        except asyncio.CancelledError:
            # Stop button: the frontend already cleared its local indexing state, but emit a
            # cancelled notify so any other connected client unblocks too. Best-effort.
            try:
                await _notify_attachment_index(manager, sid, "attachment_index_cancelled")
            except Exception:
                pass
            raise
        except Exception as e:
            log("WebServer", f"attachment index failed: {e}")
            await _notify_attachment_index(manager, sid, "attachment_index_error")

    task = asyncio.create_task(_runner())
    _active_index_tasks.setdefault(sid, set()).add(task)

    def _cleanup(t: "asyncio.Task") -> None:
        bucket = _active_index_tasks.get(sid)
        if bucket is not None:
            bucket.discard(t)
            if not bucket:
                _active_index_tasks.pop(sid, None)

    task.add_done_callback(_cleanup)
    return task


# Per-file upload ceiling for chat attachments, below the WebSocket frame
# (WS_MAX_SIZE_BYTES).
_MAX_ATTACH_BYTES = MAX_ATTACHMENT_BYTES


def _discard_sidebar_uploads(contents, session_id, user_scope_id) -> int:
    """Remove the files `process_files_to_sidebar_list` saved for a list that is then not
    stored, and return how many went.

    Only a file directly in the chat's attachments folder is removed. Each saved name is
    unique to its upload (time stamp and random part), so the attempt's own files are the
    only ones listed; an entry whose `path` is a sentence (not saved, blocked) names none.
    """
    from vaf.core.session import get_session_attachments_dir
    folder = get_session_attachments_dir(session_id, user_scope_id, create=False)
    if folder is None:
        return 0
    try:
        root = folder.resolve()
    except OSError:
        return 0
    removed = 0
    for entry in contents or []:
        raw = entry.get("path") if isinstance(entry, dict) else None
        if not isinstance(raw, str) or not raw:
            continue
        candidate = Path(raw)
        try:
            if (candidate.is_absolute() and candidate.parent.resolve() == root
                    and candidate.is_file() and not candidate.is_symlink()):
                candidate.unlink()
                removed += 1
        except OSError as err:
            log("WebServer", f"set_sidebar_documents: could not remove {candidate.name}: {err}")
    return removed


# The `path` of an attachment the server saved no file for: a sentence, never a fake path.
_NO_LOCAL_PATH = "Hochgeladen über Web-UI (kein lokaler Pfad)"


def _list_not_stored(contents, chat, session_id, user_scope_id) -> list:
    """The list `process_files_to_sidebar_list` made of `chat`'s documents and the sent ones,
    after it could not be stored: the files saved for it are removed, a document the chat had is
    again as the chat has it, and a new one says that it has no file.

    A file the chat's own list names stays: it is not this attempt's. Files were saved for the
    account that sent the list and, for bytes an older version kept in the chat, for the
    chat's owner."""
    before = {doc["id"]: doc for doc in _stored_sidebar_documents(chat)}
    named = {doc.get("path") for doc in before.values()}
    ours = [c for c in contents if c.get("path") not in named]
    for scope in {user_scope_id, _chat_owner(chat)}:
        _discard_sidebar_uploads(ours, session_id, scope)
    result = []
    for entry in contents:
        path = entry.get("path")
        if (path not in named and isinstance(path, str) and os.path.isabs(path)
                and not os.path.exists(path)):
            entry = ({**before[entry["id"]], "kept": True} if entry.get("id") in before
                     else {**entry, "path": _NO_LOCAL_PATH})
        result.append(entry)
    return result


def _stored_sidebar_documents(chat) -> list:
    """The attachments a chat has saved, each with its `id`, or none."""
    return with_ids((getattr(chat, "runtime_state", None) or {}).get("sidebar_documents"))


def _is_pdf_named_office(data: bytes, suffix: str) -> bool:
    """Whether a file with an Office name is a PDF and nothing else. A zip reader finds a zip
    behind any leading bytes, so one that is both goes through the package checks."""
    import zipfile
    return (suffix.lower() in _PREVIEW_KINDS and data.startswith(b"%PDF-")
            and not zipfile.is_zipfile(io.BytesIO(data)))


async def process_files_to_sidebar_list(files: list, session_id: str = None,
                                        *, user_scope_id, notify=None, chat=None) -> list:
    """
    Process uploaded files and return a list of {id, name, content, data?, mimeType?, path?} for sidebar_documents.
    Uses same Librarian extraction as process_uploaded_files.
    Passes through data (base64) and mimeType for PDF display.

    A client sends the whole list again when it changes. `chat` is the chat as saved, handed
    over by a caller that opened it for this account. An entry that names one of those documents (`attachment_list.match`: by `id`, or by
    name when it has neither an id nor `data`) is answered with the stored fields and `kept`,
    without `data`: nothing is read, converted or saved again, and whatever else the client
    says about it is ignored. Only the bytes an older version stored in the chat itself are
    saved as a file here, for the chat's owner (`attachments_on_disk`); when that fails the
    entry still has them. An entry that names a document the chat no longer has is left out.

    A client that knows no ids sends each document again as it was answered. An Office file
    shown as the PDF made of it so comes back as that PDF under its Office name: an entry of
    the same name whose `previewSha256` is the digest of these bytes is answered with its
    stored text and path. The digest, not the name, decides, so of two files of one name
    neither gets the other's text. A PDF under an Office name that matches no entry is taken
    for the PDF it is.

    An OpenDocument file has no reader here, so its text is read from the PDF made of it, and
    without one `content` says why there is none.

    An Office document's preview waits in the `gotenberg` queue under `user_scope_id`, and
    every document is read under it too. It is required and keyword-only: None is the local
    admin's account, never a default a caller falls into by leaving the scope out.
    `notify(payload)` returns an awaitable that delivers one event to whoever watches this
    upload: `document_preview_wait` (the place, after PREVIEW_WAIT_GRACE_S) and
    `document_preview_busy` (the queue refused, the document shows in the simpler layout).
    Without `notify` no event is sent. A payload carries `sessionId` when `session_id` is
    given; a caller without one adds it in its own `notify`.

    With a session, each document is PERSISTED to the user-siloed chat
    attachments folder (the image pattern) and `path` carries the REAL file
    location - which is what makes `learn_document(path=...)` and the learn
    button possible for chat attachments; the runner's own truncation advice
    used to point at a path that literally did not exist. Only when persisting
    fails (or no session is known) does the honest literal
    "Hochgeladen über Web-UI (kein lokaler Pfad)" remain - never a fake path.
    """
    import base64
    import tempfile
    import os
    from pathlib import Path

    if not files:
        return []

    from vaf.core.log_helper import log_attachment

    async def _text_of(path: str) -> str:
        """The file's text for the agent."""
        from vaf.tools.librarian import LibrarianTool
        librarian = LibrarianTool()
        # Run in a thread - PDF parsing (PyPDF2) is CPU-bound and blocks the
        # event loop, which delays WebSocket streaming for the entire duration.
        # Under the uploader's scope, as process_uploaded_files reads.
        text = await asyncio.to_thread(
            lambda: librarian._read_file(Path(path), True, queue_key=user_scope_id))
        # Strip lone Unicode surrogates (e.g. \u{DE16} from PDF emoji).
        # They survive json.dumps but crash UTF-8 encoding in WebSocket sends,
        # session file writes, and API request serialization.
        return (text or "").encode("utf-8", errors="replace").decode("utf-8")

    results = []
    stored = _stored_sidebar_documents(chat)
    matches = match(files, stored)
    kept_ids = {m.kept["id"] for m in matches if m.kept is not None}
    renderings = [doc for doc in stored
                  if doc.get("previewSha256") and doc["id"] not in kept_ids]
    # Bytes an older version left in the chat become files; `data` stays where that failed.
    have = [m.kept for m in matches if m.kept is not None]
    kept = iter((await asyncio.to_thread(attachments_on_disk, have, chat))[0] if have else ())
    for file_obj, meant in zip(files, matches):
        if meant.kept is not None:
            results.append({**next(kept), "kept": True})
            continue
        if not meant.new_id:
            log("WebServer", "sidebar_documents: left out an entry the chat no longer has")
            continue
        new_id = meant.new_id
        sent_name = str(file_obj.get("name") or "unknown")
        try:
            filename = sent_name
            file_data = file_obj["data"]
            mime_type = file_obj.get("mimeType", "")

            base64_part = file_data
            if base64_part.startswith("data:"):
                base64_part = base64_part.split(",", 1)[1] if "," in base64_part else base64_part

            decoded_data = base64.b64decode(base64_part)
            file_ext = Path(filename).suffix or ".txt"
            if _is_temp_like_filename(filename):
                filename = f"Dokument{file_ext}"

            log_attachment("FILE_RECEIVED",
                name=filename, mime=mime_type, ext=file_ext,
                base64_len=len(base64_part), decoded_bytes=len(decoded_data))

            # Server-side half of the size gate (the client checks before
            # encoding; a non-VAF client does not). Named limit instead of the
            # old behavior - nothing at all, until the 200 MB WS frame ceiling
            # dropped the whole connection with no message.
            if len(decoded_data) > _MAX_ATTACH_BYTES:
                results.append({
                    "id": new_id,
                    "name": filename,
                    "content": (f"[ERROR] {filename} exceeds the "
                                f"{_MAX_ATTACH_BYTES // (1024 * 1024)} MB upload limit "
                                f"({len(decoded_data) // (1024 * 1024)} MB). Save it to "
                                f"disk and learn or read it by path instead."),
                    "path": _NO_LOCAL_PATH,
                })
                continue

            # Known-bad gate, before extraction, before persisting, before the RAG
            # index. Placed AFTER the size check on purpose: hashing is O(size) and
            # runs inline here, so the cheap ceiling turns an oversized upload away
            # first rather than stalling the event loop to fingerprint it.
            #
            # A blocked file still appears in the sidebar as an entry - showing nothing
            # would read as an upload that silently failed - but it carries the refusal
            # instead of content, and no bytes are written anywhere.
            _verdict = _inspect_attachment(decoded_data, filename, "web_chat")
            if _verdict.blocked:
                results.append({
                    "id": new_id,
                    "name": filename,
                    "content": f"[BLOCKED] {_verdict.message(filename)}",
                    "path": "Blocked by the security scanner (not saved)",
                })
                continue

            if _is_pdf_named_office(decoded_data, file_ext):
                digest = hashlib.sha256(decoded_data).hexdigest()
                # Only for a client without ids: one that sends an id of its own waits for
                # the answer under that id.
                own = None if file_obj.get("id") == new_id else next(
                    (doc for doc in renderings if doc.get("name") == filename
                     and doc["previewSha256"] == digest), None)
                if own is not None:
                    renderings.remove(own)
                    results.append({**own, "data": base64_part, "mimeType": "application/pdf"})
                    continue
                file_ext, mime_type = ".pdf", "application/pdf"

            with tempfile.NamedTemporaryFile(prefix="vaf_", suffix=file_ext, delete=False) as temp_file:
                temp_file.write(decoded_data)
                temp_path = temp_file.name

            try:
                suf = file_ext.lower()
                opendocument = _PREVIEW_KINDS.get(suf) == "OpenDocument"
                content = "" if opendocument else await _text_of(temp_path)

                # Classify content type for diagnostics
                _ctype = "FROM_PREVIEW" if opendocument else "TEXT"
                if "[ERROR]" in (content or "")[:80]:
                    _ctype = "ERROR"
                elif ("[No text layer" in (content or "")[:400]
                      or "[No readable text" in (content or "")[:400]):
                    # format_pdf_read_result's empty markers (the old hand-rolled
                    # "[Scanned PDF" string is gone).
                    _ctype = "SCANNED_NO_TEXT"
                elif "[INFO]" in (content or "")[:80] and "Auto-Chunk" in (content or "")[:200]:
                    _ctype = "CHUNKED"
                log_attachment("EXTRACT_DONE",
                    name=filename, content_type=_ctype,
                    content_len=len(content or ""),
                    preview=repr((content or "")[:300]))

                # Persist to the session's attachments dir so the entry carries
                # a REAL path (image pattern). Failure keeps the honest literal.
                persisted_path = None
                if session_id:
                    try:
                        from vaf.core.session import save_chat_attachment
                        persisted_path = save_chat_attachment(
                            decoded_data, Path(filename).stem, file_ext, session_id, user_scope_id)
                    except Exception as _pe:
                        log("WebServer", f"attach document to file failed ({filename}): {_pe}")

                entry = {
                    "id": new_id,
                    "name": filename,
                    "content": (content or "") + _advisory_note(_verdict),
                    "path": persisted_path or _NO_LOCAL_PATH,
                }
                if base64_part:
                    entry["data"] = base64_part
                if mime_type:
                    entry["mimeType"] = mime_type
                # A workbook with a real path is drawn by the spreadsheet viewer from that
                # path (/api/file/xlsx-model): no preview is converted for it, which saves a
                # Gotenberg slot and seconds per upload for a picture nobody would see.
                # Without a path the preview chain below stays its only view.
                viewer_workbook = suf in (".xlsx", ".xlsm") and persisted_path is not None
                converted = suf in _PREVIEW_KINDS and not viewer_workbook
                refusal = (await asyncio.to_thread(_preview_refusal, temp_path, suf)
                           if converted else "")
                if refusal:
                    # Nothing here unpacks it, and the answer brings no `data` to draw.
                    entry.pop("data", None)
                    entry.pop("mimeType", None)
                    entry["htmlContent"] = _preview_html(
                        f"<p>{_escape_html(filename)}: {_escape_html(refusal)}</p>")
                    if opendocument:
                        entry["content"] = (f"[ERROR] {filename}: {refusal}"
                                            + _advisory_note(_verdict))
                elif converted:
                    # Prefer Gotenberg (LibreOffice in Docker): full design fidelity, DOCX/XLSX/PPTX → PDF.
                    # It waits its turn in the preview queue; the event fields are built
                    # here, per file, and handed over as arguments.
                    from vaf import QueueBusy
                    _event = {"name": filename}
                    if session_id:
                        _event["sessionId"] = session_id
                    # This file's own outcome, one dict per file: the held-back place
                    # (shown after the grace) asks it, and a timer of an earlier file must
                    # not read the next file's flag.
                    _preview = {"busy": False}
                    on_wait = None
                    if notify is not None:
                        on_wait = _queue_wait_sender(
                            None, asyncio.get_running_loop(),
                            functools.partial(_document_preview_wait_frame, filename,
                                              session_id),
                            send=notify, grace_s=PREVIEW_WAIT_GRACE_S,
                            still_waiting=functools.partial(_preview_still_waiting, _preview))
                    preview_busy = False
                    try:
                        pdf_bytes = await asyncio.to_thread(
                            functools.partial(_office_pdf, temp_path, filename, suf,
                                              user_key=user_scope_id, on_wait=on_wait))
                    except QueueBusy as busy:
                        # The simpler layout below is instant.
                        # A place still held back in its grace is never shown after this.
                        _preview["busy"] = True
                        pdf_bytes, preview_busy = None, True
                        log("WebServer", f"document preview busy ({busy.reason}) for {filename}")
                        if notify is not None:
                            try:
                                await notify({"type": "document_preview_busy", **_event,
                                              "reason": busy.reason})
                            except Exception:
                                pass
                    if pdf_bytes:
                        entry["data"] = base64.b64encode(pdf_bytes).decode("ascii")
                        entry["mimeType"] = "application/pdf"
                        entry["previewSha256"] = hashlib.sha256(pdf_bytes).hexdigest()
                    else:
                        try:
                            # Off the event loop: the load waits its turn in the reader's
                            # queue and runs in a worker process.
                            if suf in _DOCUMENT_KINDS:
                                html_body = await asyncio.to_thread(functools.partial(
                                    _document_html, temp_path, queue_key=user_scope_id))
                            elif suf == ".xlsx":
                                html_body = await asyncio.to_thread(functools.partial(
                                    _xlsx_to_html, temp_path, queue_key=user_scope_id))
                            elif preview_busy:
                                # No HTML converter of its own: the viewer shows the
                                # extracted text. "Not reachable" would not be true here.
                                html_body = None
                            else:
                                html_body = ("<p>No preview: the document converter gave none. "
                                             "Open Update and Repair, or run vaf repair, then attach "
                                             "the file again.</p>")
                            if html_body is not None:
                                entry["htmlContent"] = _preview_html(html_body)
                        except Exception as e:
                            log("WebServer", f"Office to HTML failed for {filename}: {e}")
                    if opendocument:
                        if pdf_bytes:
                            with tempfile.NamedTemporaryFile(prefix="vaf_", suffix=".pdf",
                                                             delete=False) as pdf_file:
                                pdf_file.write(pdf_bytes)
                            try:
                                text = await _text_of(pdf_file.name)
                            finally:
                                os.unlink(pdf_file.name)
                        elif preview_busy:
                            text = (f"[ERROR] {filename}: the document converter is busy. "
                                    "Attach the file again in a moment.")
                        else:
                            text = (f"[ERROR] {filename}: this OpenDocument file could not be "
                                    "read, the document converter gave no result. Open Update and "
                                    "Repair, or run vaf repair, then attach the file again.")
                        entry["content"] = text + _advisory_note(_verdict)
                results.append(entry)
            finally:
                try:
                    os.unlink(temp_path)
                except Exception:
                    pass
        except Exception as e:
            import traceback as _tb2
            err_name = sent_name
            if _is_temp_like_filename(err_name):
                err_name = "Dokument" + (Path(err_name).suffix or ".txt")
            log_attachment("FILE_ERROR", name=err_name, error=str(e), tb=_tb2.format_exc()[-300:])
            results.append({
                "id": new_id,
                "name": err_name,
                "content": f"[ERROR] Failed to process file: {describe_error(e)}",
                "path": _NO_LOCAL_PATH,
            })
    return results


def mark_webui_process() -> None:
    """Declare that THIS process serves the web UI, for as long as it lives.

    That is what VAF_WEBUI_ACTIVE means, and it is why sub-agents spawned from here run
    piped into the browser panel instead of opening a host terminal window.

    It used to be set on WebSocket connect and cleared when the last one dropped, i.e. it
    tracked "is a browser attached right now". A socket drop then silently changed
    process-wide spawn behaviour: on 2026-07-20 the browser connection died mid-run and two
    minutes later a sub-agent spawn saw the flag unset and opened a real terminal window on
    the host desktop.

    EVERY entry point that serves the web UI must call this: today vaf/tray.py's
    start_uvicorn, which serves the desktop app, the headless service and the systemd unit.
    tests/test_terminal_spawn_lifetime.py pins that every uvicorn entry point calls this.
    """
    os.environ["VAF_WEBUI_ACTIVE"] = "1"
