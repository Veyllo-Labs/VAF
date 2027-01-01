# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
WhatsApp Integration API Routes

Handles WhatsApp bridge start/stop, QR display for linking, status, and whitelist management.
"""
import asyncio
import json
import logging
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictBool

from vaf.core.config import Config
from vaf.core.security_events import log_security_event
from vaf.auth import caller
from vaf.auth.caller import caller_is_admin
from vaf.api.whatsapp_answers import (
    Answer, CodedRoute, WhatsAppRefused, account_lines, answer, coded, node_answer, refused,
)
from vaf.core.messaging_connections import (
    channel_enabled_for_scope, entry_belongs_to, whatsapp_inbound_to_agent, whatsapp_owner_entries, whatsapp_session_id,
)
from vaf import describe_error
from vaf.api.whatsapp_bridge import _scope_key

logger = logging.getLogger("vaf.api.whatsapp")

router = APIRouter(prefix="/api/whatsapp", tags=["whatsapp"], route_class=CodedRoute)

# The link flow is the account's, keyed by its scope (`whatsapp_bridge._scope_key`), never by
# its name: a name can be a deleted account's, given to a new one. Measured before, keyed by
# name: a new account under a deleted account's name polled that account's flow, and a revoked
# account's flow went on. All three are guarded by `_qr_lock`; lock order: an account's
# `_flow_lock`, then `_qr_lock`, then the bridge's `_spawn_lock` / `_spawned_nodes_lock`,
# never the other way.
# QR state per scope: { "qr_png": base64 PNG of the current code, "ts": time }. The code's own
# value is not kept: it is drawn once when the bridge emits it, see _run_qr_login.
_qr_state: Dict[str, Dict[str, Any]] = {}
# The link Node per scope. Kept until its exit is confirmed, also after its flow ended: a Node
# that did not end on a terminate and a kill is ended again by the next start or reset.
_qr_procs: Dict[str, subprocess.Popen] = {}
# The current flow per scope: a fresh token per `/qr/start`. A flow writes state and spawns its
# Node only while its token is the current one, so a flow replaced or ended while it waited
# (the dependency install can take minutes) spawns nothing and writes nothing afterwards.
_qr_flows: Dict[str, object] = {}
_qr_lock = threading.Lock()
# One lock per account for its whole start and reset transition: end the old flow, look at the
# login, install the new token (start) or stop and remove (reset). Without it two starts could
# both end the old flow before either installed a token, and the second, finding the first's
# Node on the login, replaced the first's token with an error while that Node ran on.
_flow_locks: Dict[str, threading.Lock] = {}
_flow_locks_lock = threading.Lock()

LOGIN_IN_USE = answer("login_in_use")
LINK_NODE_SURVIVED = answer("link_process_survived")
LINK_ACCOUNT_ENDED = answer("account_ended")
LOGIN_NAME_NOT_A_FOLDER = answer("login_name_unusable")
FLOW_BUSY = answer("flow_busy")
# How long a start or reset waits for the account's transition already running. Ending a
# link Node that resists can take TERMINATE_WAIT twice; the requests behind it answer
# FLOW_BUSY instead of each holding a worker thread of the shared executor that long.
FLOW_LOCK_WAIT = 2.0
LOGIN_NOT_REMOVED = answer("login_not_removed")


def _flow_lock(user_scope_id: Any) -> threading.Lock:
    key = _scope_key(user_scope_id)
    with _flow_locks_lock:
        return _flow_locks.setdefault(key, threading.Lock())


def _take_flow_lock(user_scope_id: Any) -> Optional[threading.Lock]:
    """The account's `_flow_lock`, taken within FLOW_LOCK_WAIT, or None (busy). The caller
    releases it."""
    lock = _flow_lock(user_scope_id)
    return lock if lock.acquire(timeout=FLOW_LOCK_WAIT) else None


def _jid_to_phone(jid: str) -> str:
    """"+<digits>" of a phone JID, "" for a JID that is no number (a LID, a bot, a group). Plain
    digits without "@" count as a number here: the chat list hands those in too."""
    from vaf.core.contacts_store import whatsapp_jid_digits
    if not jid or not isinstance(jid, str):
        return ""
    digits = whatsapp_jid_digits(jid if "@" in jid else f"{jid}@s.whatsapp.net")
    return f"+{digits}" if digits else ""


def _normalize_chat_id(chat_id: str) -> str:
    """The store key for a number (contacts_store.whatsapp_store_key: one leading +, canonical
    digits); a value that is not a phone number comes back as typed, so callers can keep
    matching raw ids such as a group jid."""
    if not chat_id or not isinstance(chat_id, str):
        return ""
    from vaf.core.contacts_store import whatsapp_store_key
    return whatsapp_store_key(chat_id) or chat_id.strip()


def request_account(request: Request) -> Dict[str, str]:
    """`caller.request_account`, whose refusal carries a code on these routes. The other
    channels share that rule and answer it without one, so the code is added here."""
    try:
        return caller.request_account(request)
    except HTTPException as e:
        raise refused(e.status_code, answer("sign_in_again", str(e.detail))) from None


class WhitelistAddRequest(BaseModel):
    phone_number: str
    vaf_username: Optional[str] = None
    user_scope_id: Optional[str] = None


class ConfigUpdateRequest(BaseModel):
    enabled: Optional[bool] = None
    whitelist: Optional[list] = None


class LidAssignRequest(BaseModel):
    """Assign a LID JID to an E.164 number (contact/whitelist). So the bridge accepts messages from that @lid."""
    lid_jid: str  # e.g. "491701234567@lid"
    phone_number: str  # E.164, e.g. "+491701234567"


@router.get("/dashboard/debug")
async def get_whatsapp_dashboard_debug(request: Request):
    """Debug: whether the caller's own process runs and how many chats it reports. Helps
    diagnose an empty chat list. Whether the bridge runs at all (for anybody) is an admin's
    to know: `bridge_running` is sent to an admin only."""
    from vaf.api.whatsapp_bridge import get_whatsapp_chats, has_process_for_user, is_bridge_running

    user_info = request_account(request)
    username = user_info["username"]
    user_scope_id = user_info.get("user_scope_id")
    raw_chats = get_whatsapp_chats(username, wait_timeout=3.0, user_scope_id=user_scope_id)
    out = {
        "running": has_process_for_user(username, user_scope_id),
        "raw_chats_count": len(raw_chats),
        "username": username,
    }
    if caller_is_admin(request):
        out["bridge_running"] = is_bridge_running()
    return out


def _composer_enabled() -> bool:
    from vaf.core import composer_lane
    return bool(composer_lane.settings()["enabled"])


def _visible_whitelist(request: Request, user_scope_id) -> list:
    """The registered main-user numbers this caller may see: every entry for the admin,
    the caller's own scope for everyone else. Entries without a number are dropped."""
    entries = whatsapp_owner_entries()
    if caller_is_admin(request):
        return entries
    return [e for e in entries if str(e.get("user_scope_id")) == str(user_scope_id)]


def _entry_username(entry: Dict[str, Any]) -> str:
    """Whose number a whitelist entry is; one without a name is its scope's account, and without a
    scope the machine owner's. "" when nobody can say now: the page goes on without
    that entry."""
    from vaf.core.config import resolve_caller_username
    try:
        return resolve_caller_username(entry.get("vaf_username"), entry.get("user_scope_id"), allow_lookup=True)
    except Exception as e:  # noqa: BLE001
        from vaf import describe_error
        logger.warning("whose number an entry of the whitelist is cannot be told now: %s", describe_error(e))
        return ""


def _learns_from_chat(request: Request, chat_id: str) -> bool:
    """Whether the pane shows the Memory Learning counter for this chat: the owner's own
    registered number, while inbound messages reach the agent. A contact chat the agent
    answers learns too, into its own namespace, but its visible surface is the chat node
    on the Memory page, not this counter (the learning banner reaches only subscribers of
    that session, and deciding "the agent answers here" for a contact needs the bridge's
    ingress evaluation). A read-only or manually written chat never advances any counter,
    so showing one there would promise learning that cannot happen."""
    if not whatsapp_inbound_to_agent():
        return False
    user_info = request_account(request)
    cid_norm = _normalize_chat_id(chat_id) or chat_id
    for e in _visible_whitelist(request, user_info.get("user_scope_id")):
        phone = (e.get("phone_number") or "").strip()
        wl_id = phone if phone.startswith("+") else f"+{phone}"
        if chat_id == wl_id or cid_norm == wl_id or cid_norm == (_normalize_chat_id(wl_id) or wl_id):
            return True
    return False


def _reply_window_hours() -> float:
    from vaf.core.messaging_connections import reply_window_hours
    return reply_window_hours()


_CHAT_STATE_KEYS = ("last_preview", "last_direction", "preview_from", "waits", "waits_reason",
                    "answered_by_agent", "done")


def _merge_chat_state(into: Dict[str, Any], other: Dict[str, Any]) -> None:
    """Two rows of one person (an E.164 and its @lid) become one: the newer row's last message
    and state, the unread counts added, the reply window that ends later."""
    newer = other if (other.get("last_ts") or 0) > (into.get("last_ts") or 0) else into
    for k in _CHAT_STATE_KEYS:
        if k in newer:
            into[k] = newer[k]
    into["unread"] = int(into.get("unread") or 0) + int(other.get("unread") or 0)
    until = max(float(into.get("reply_window_until") or 0.0), float(other.get("reply_window_until") or 0.0))
    into["reply_window_until"] = until or None
    # The store keeps both rows under their own keys; the seen mark has to reach each.
    into["store_chat_ids"] = sorted({*(into.get("store_chat_ids") or [into.get("chat_id")]),
                                     *(other.get("store_chat_ids") or [other.get("chat_id")])} - {None, ""})


def _require_own_process(user_info: Dict[str, Any]) -> None:
    """503 unless a process of this account runs, with the reason a send of it would get. Never
    the state of the bridge as a whole: whether somebody else's WhatsApp runs is not this
    account's to learn, and a sync without a process of its own reports work nobody did."""
    from vaf.api.whatsapp_bridge import _no_process_reason, has_process_for_user
    username, scope = user_info["username"], user_info.get("user_scope_id")
    if not has_process_for_user(username, scope):
        raise refused(503, _no_process_reason(scope))


def _owner_number_for(whitelist: list, username: str, user_scope_id: Optional[str]) -> Optional[str]:
    """The registered main-user number of this account (E.164) from the whitelist, or None."""
    for e in whitelist:
        if entry_belongs_to(e, username, user_scope_id):
            phone = e["phone_number"]
            return phone if phone.startswith("+") else "+" + phone
    return None


@router.get("/dashboard")
async def get_whatsapp_dashboard(request: Request):
    """Data for the WhatsApp dashboard: status, sessions, activity, stats, whitelist. No sensitive data. Non-admins see only their own whitelist and sessions."""
    import time as _time
    from typing import Any, Dict

    from vaf.api.whatsapp_bridge import get_connection_status, get_whatsapp_chats, has_process_for_user
    from vaf.core.whatsapp_auth import login_name, whatsapp_auth_exists

    user_info = request_account(request)
    username = user_info["username"]
    user_scope_id = user_info.get("user_scope_id")
    whatsapp_config = Config.get("whatsapp_config") or {}
    if not isinstance(whatsapp_config, dict):
        whatsapp_config = {}

    whitelist = _visible_whitelist(request, user_scope_id)

    # The caller's own login: another account named in a visible whitelist entry being linked
    # is not this account's WhatsApp (it used to make `linked` true here). Found by the
    # account's scope, because the sign-in may spell its name differently from the login's folder.
    login = await asyncio.to_thread(login_name, username, user_scope_id)
    linked = whatsapp_auth_exists(login)

    activity_raw = list(whatsapp_config.get("chat_activity") or [])[-100:]
    if caller_is_admin(request):
        activity = activity_raw
    else:
        my_phones = set()
        for e in whitelist:
            p = (e.get("phone_number") or "").strip()
            if p:
                my_phones.add(p)
                if not p.startswith("+"):
                    my_phones.add("+" + p)
        activity = [a for a in activity_raw if (a.get("chat_id") or "").strip() in my_phones or ("+" + (a.get("chat_id") or "").replace(" ", "")) in my_phones]

    whitelist_by_phone: Dict[str, Dict[str, Any]] = {}
    whose_number: Dict[str, str] = {}
    for e in whitelist:
        phone = (e.get("phone_number") or "").strip()
        if not phone:
            continue
        chat_id = phone if phone.startswith("+") else f"+{phone}"
        whitelist_by_phone[chat_id] = e
        whose_number[chat_id] = _entry_username(e) or whose_number.get(chat_id, "")

    def _canonical_chat_key(cid: str) -> str:
        """Single key per logical chat: E.164 for numbers, raw id for @lid/groups."""
        if not cid or not isinstance(cid, str):
            return (cid or "").strip()
        s = (cid or "").strip()
        if s.endswith("@lid") or "@g.us" in s:
            return s
        return _normalize_chat_id(s) or s

    sessions_by_chat: Dict[str, Dict[str, Any]] = {}
    from vaf.core.contacts_store import whatsapp_lid_key
    raw_chats = get_whatsapp_chats(username, wait_timeout=3.0, user_scope_id=user_scope_id)
    for c in raw_chats:
        jid = c.get("jid") or c.get("phone") or ""
        if not jid:
            continue
        is_group = c.get("is_group", False) or "@g.us" in str(jid)
        if is_group:
            chat_id = jid
            phone = jid
        else:
            phone = c.get("phone") or _jid_to_phone(jid)
            chat_id = phone if phone and phone.startswith("+") else _jid_to_phone(jid) if jid else ""
            if not chat_id and whatsapp_lid_key(jid):
                chat_id = whatsapp_lid_key(jid)
                phone = chat_id
        if not chat_id:
            continue
        key = _canonical_chat_key(chat_id)
        vaf_username = username
        wl_entry = whitelist_by_phone.get(key) or whitelist_by_phone.get(chat_id)
        if wl_entry:
            vaf_username = whose_number.get(key) or whose_number.get(chat_id) or ""
        stype = "owner" if key in whitelist_by_phone or chat_id in whitelist_by_phone else "contact"
        if key in sessions_by_chat:
            rec = sessions_by_chat[key]
            rec["last_ts"] = max(rec.get("last_ts") or 0, int(c.get("last_ts") or 0))
            if c.get("name") and not (rec.get("name") or "").strip():
                rec["name"] = c.get("name")
        else:
            sessions_by_chat[key] = {
                "chat_id": key,
                "phone_number": (phone or chat_id) if key == chat_id else (key if not key.endswith("@lid") else phone or key),
                "vaf_username": vaf_username,
                "session_id": whatsapp_session_id(vaf_username, phone or chat_id),
                "type": stype,
                "name": c.get("name"),
                "last_ts": int(c.get("last_ts") or 0),
                "message_count": 0,
            }
    for a in activity:
        cid_raw = str(a.get("chat_id") or "")
        if not cid_raw:
            continue
        cid = _canonical_chat_key(cid_raw)
        if not cid:
            cid = cid_raw
        if cid not in sessions_by_chat:
            sessions_by_chat[cid] = {
                "chat_id": cid,
                "phone_number": cid,
                "vaf_username": username,
                "session_id": whatsapp_session_id(username, cid),
                "type": "contact",
                "name": None,
                "last_ts": 0,
                "message_count": 0,
            }
        rec = sessions_by_chat[cid]
        ts = a.get("ts") or 0
        rec["last_ts"] = max(rec.get("last_ts") or 0, int(ts))
    for e in whitelist:
        phone = (e.get("phone_number") or "").strip()
        if not phone:
            continue
        chat_id = phone if phone.startswith("+") else f"+{phone}"
        if chat_id not in sessions_by_chat:
            vaf_username = whose_number[chat_id]
            sessions_by_chat[chat_id] = {
                "chat_id": chat_id,
                "phone_number": phone,
                "vaf_username": vaf_username,
                "session_id": whatsapp_session_id(vaf_username, phone),
                "type": "owner",
                "name": None,
                "last_ts": 0,
                "message_count": 0,
            }
    # Include the contacts the owner ALLOWED so their chats appear even before Baileys syncs
    try:
        from vaf.core.contacts_store import contact_endpoints, get_contacts_allowing_assistant
        for contact in get_contacts_allowing_assistant(username, user_scope_id=user_info.get("user_scope_id")):
            for chat_id in contact_endpoints(contact)["whatsapp"]:
                if chat_id not in sessions_by_chat:
                    sessions_by_chat[chat_id] = {
                        "chat_id": chat_id,
                        "phone_number": chat_id,
                        "vaf_username": username,
                        "session_id": whatsapp_session_id(username, chat_id),
                        "type": "contact",
                        "name": (contact.get("name") or "").strip() or None,
                        "last_ts": 0,
                        "message_count": 0,
                    }
    except Exception:
        pass
    # The message store is the persistent inbox: every chat it holds is a row, its count is
    # the count the row shows, and the person's own state (unread, waits, done) and the reply
    # window come from the one overview vaf/core/inbox.py reads: one statement, no bridge.
    try:
        from vaf.core.channel_message_store import chat_overview
        from vaf.core.inbox import chat_state, reply_window_until
        window = _reply_window_hours() * 3600.0
        # SQLite off the event loop, as the other dashboards and the inbox routes do.
        overview = await asyncio.to_thread(chat_overview, username, user_scope_id=user_info.get("user_scope_id"),
                                           channel="whatsapp", limit=500, reply_window_seconds=window)
        for row in overview:
            cid = (row.get("chat_id") or "").strip()
            if not cid:
                continue
            key = _canonical_chat_key(cid)
            state = chat_state(row)
            fields = {
                "message_count": int(row.get("message_count") or 0),
                "last_preview": row.get("last_body") or "",
                "last_direction": row.get("last_direction") or "",
                "preview_from": state["preview_from"],
                "unread": state["unread"],
                "waits": state["waits"],
                "waits_reason": state["waits_reason"],
                "answered_by_agent": state["answered_by_agent"],
                "done": state["done"],
                "reply_window_until": reply_window_until(row.get("last_agent_ts"), row.get("last_in_within_ts"), window),
            }
            last_ts = int(row.get("last_ts") or 0)
            if key in sessions_by_chat:
                rec = sessions_by_chat[key]
                rec["last_ts"] = max(rec.get("last_ts") or 0, last_ts)
                if not (rec.get("name") or "").strip() and (row.get("chat_name") or "").strip():
                    rec["name"] = (row.get("chat_name") or "").strip()
                rec.update(fields)
            else:
                sessions_by_chat[key] = {
                    "chat_id": key,
                    "phone_number": key if not key.endswith("@lid") else cid,
                    "vaf_username": username,
                    "session_id": whatsapp_session_id(username, key if not key.endswith("@lid") else cid),
                    "type": "contact",
                    "name": (row.get("chat_name") or "").strip() or None,
                    "last_ts": last_ts,
                    **fields,
                }
    except Exception:
        pass
    # When the bridge didn't send a name (e.g. activity-only session), use VAF contact name if stored
    user_scope_id = user_info.get("user_scope_id")
    try:
        from vaf.core.contacts_store import get_contact_name_by_phone
        # Strict isolation: only resolve names in the current user's scope.
        scope_candidates = [user_scope_id]
        for rec in sessions_by_chat.values():
            if not (rec.get("name") or "").strip():
                phone = rec.get("phone_number") or rec.get("chat_id") or ""
                for scope in scope_candidates:
                    contact_name = get_contact_name_by_phone(phone, username, scope)
                    if contact_name:
                        rec["name"] = contact_name
                        break
    except Exception:
        pass
    # Names WhatsApp shows (address book, business, push name) for the numbers still unnamed.
    try:
        from vaf.api.whatsapp_bridge import get_contact_names, _phone_digits_canonical as _canon
        wa_names = get_contact_names(username, wait_timeout=2.0, user_scope_id=user_scope_id)
        if wa_names:
            for rec in sessions_by_chat.values():
                if (rec.get("name") or "").strip():
                    continue
                for cand in (rec.get("resolved_e164"), rec.get("phone_number"), rec.get("chat_id")):
                    d = _canon(str(cand or "")) if cand and "@lid" not in str(cand) else ""
                    if d and d in wa_names:
                        rec["name"] = wa_names[d]["name"]
                        break
    except Exception:
        pass
    for rec in sessions_by_chat.values():
        rec.setdefault("last_ts", 0)
        rec.setdefault("message_count", 0)
        rec.setdefault("last_preview", "")
        rec.setdefault("last_direction", "")
        rec.setdefault("preview_from", "")
        rec.setdefault("unread", 0)
        rec.setdefault("waits", False)
        rec.setdefault("waits_reason", "")
        rec.setdefault("answered_by_agent", False)
        rec.setdefault("done", False)
        rec.setdefault("reply_window_until", None)
    # Resolve LID→E.164 from config + Node so we can merge duplicate rows (same person as +55... and 123@lid)
    node_by_lid: Dict[str, str] = {}
    try:
        from vaf.api.whatsapp_bridge import get_lid_mappings
        for m in get_lid_mappings(username, wait_timeout=2.0, user_scope_id=user_scope_id):
            lid_val = m.get("lid") or ""
            e164_val = (m.get("e164") or "").strip()
            if lid_val and e164_val:
                node_by_lid[str(lid_val)] = e164_val
    except Exception:
        pass
    # This account's lane: the shared map plus its own assignments (contacts_store.whatsapp_lid_map).
    from vaf.core.contacts_store import whatsapp_lid_map
    lid_to_e164 = whatsapp_lid_map(user_scope_id)
    for lid_jid, e164 in list(lid_to_e164.items()):
        if not lid_jid or not e164 or "@lid" not in str(lid_jid):
            continue
        lid_digits = "".join(c for c in str(lid_jid).split("@")[0] if c.isdigit())
        if not lid_digits:
            continue
        canonical = _normalize_chat_id(e164)
        if not canonical:
            continue
        sid_lid = whatsapp_session_id(username, lid_jid)
        if canonical in sessions_by_chat:
            sessions_by_chat[canonical]["session_id"] = sid_lid
    # Merge LID rows into E.164 so the same contact (Bob, Alice) appears only once
    for key in list(sessions_by_chat.keys()):
        if not str(key).endswith("@lid"):
            continue
        resolved = (lid_to_e164.get(key) or "").strip() or (node_by_lid.get(key) or "").strip()
        if not resolved:
            continue
        e164 = _normalize_chat_id(resolved)
        if not e164 or e164 == key:
            continue
        rec = sessions_by_chat[key]
        if e164 in sessions_by_chat:
            ex = sessions_by_chat[e164]
            _merge_chat_state(ex, rec)
            ex["last_ts"] = max(ex.get("last_ts") or 0, rec.get("last_ts") or 0)
            ex["name"] = (ex.get("name") or "").strip() or (rec.get("name") or "").strip() or None
            ex["message_count"] = max(ex.get("message_count") or 0, rec.get("message_count") or 0)
            ex["session_id"] = (rec.get("session_id") or "").strip() or ex.get("session_id")
        else:
            rec2 = dict(rec)
            rec2["chat_id"] = e164
            rec2["phone_number"] = e164
            rec2["session_id"] = rec.get("session_id") or whatsapp_session_id(username, e164)
            sessions_by_chat[e164] = rec2
        del sessions_by_chat[key]
    # A number nobody can place now gets no row: the lists above would show it as the caller's.
    for chat_id, name in whose_number.items():
        if not name:
            for key in (chat_id, _canonical_chat_key(chat_id)):
                sessions_by_chat.pop(key, None)
    now_ts = int(_time.time())
    # Clamp last_ts to now so UI never shows future dates (e.g. bad Baileys timestamp for a chat)
    for rec in sessions_by_chat.values():
        lt = rec.get("last_ts") or 0
        if lt > now_ts:
            rec["last_ts"] = now_ts
    sessions = sorted(sessions_by_chat.values(), key=lambda s: (s.get("last_ts") or 0), reverse=True)

    # The three inputs the lane itself uses, so the row's mode cannot disagree with it: the
    # people the owner allowed, the ones they switched off, and whether this channel answers
    # everybody else. Read once for every row, through the inbox's fail-closed reader: an
    # unreadable book keeps every row read-only rather than painting a blocked person as
    # answered under an open channel.
    from vaf.core.inbox import access_inputs
    fo_phones, denied_phones, channel_open = access_inputs("whatsapp", username, user_info.get("user_scope_id"))

    # LID resolution (config + node) for session enrichment and lid_chats_to_assign
    lid_to_e164_cfg = lid_to_e164
    lid_mappings_from_node: list = []
    node_by_lid: dict = {}
    try:
        from vaf.api.whatsapp_bridge import get_lid_mappings
        lid_mappings_from_node = get_lid_mappings(username, wait_timeout=2.0, user_scope_id=user_scope_id)
        node_by_lid = {m.get("lid", ""): (m.get("e164") or "").strip() for m in lid_mappings_from_node if m.get("lid")}
    except Exception:
        pass

    def _resolved_e164(rec: dict) -> str | None:
        cid = str(rec.get("chat_id") or "")
        if "@lid" not in cid:
            return None
        lid_jid = cid if cid.endswith("@lid") else f"{''.join(c for c in cid if c.isdigit())}@lid"
        return (lid_to_e164_cfg.get(lid_jid) or "").strip() or (node_by_lid.get(lid_jid) or "").strip() or None

    # The Inbound doors once for the whole listing, not once per chat: each ask rebuilds the
    # Telegram owner set, and the answer is the same for every row.
    _ingress_policy = Config.get("channel_ingress_policy")
    try:
        from vaf.core.messaging_connections import front_office_doors
        _doors = front_office_doors(_ingress_policy)
        from vaf.core.contacts_store import blocked_before
        _blocked = blocked_before(username, user_info.get("user_scope_id"))
    except Exception:
        _doors, _blocked = {}, {}

    for rec in sessions:
        cid = str(rec.get("chat_id") or "")
        is_lid = "@lid" in cid
        resolved = _resolved_e164(rec) if is_lid else None
        if is_lid and resolved:
            rec["resolved_e164"] = resolved
            rec["needs_assign"] = False
        elif is_lid:
            rec["resolved_e164"] = None
            rec["needs_assign"] = True
        else:
            # The lane's own answer, through the shared rule (vaf/core/inbox.chat_mode): the
            # registered main-user number gets the full chat, a person the owner allowed and
            # anybody else while Inbound is open is a contact, a person they switched off and
            # everyone under a closed channel is read-only. Hand-rolling it here is what let
            # the row say "conversation, Front Office" about a chat the bridge refuses: the
            # reply window decides nothing about ingress, and its timestamp stays on the row
            # only because the window shows how long an answer is still convenient.
            from vaf.core.inbox import chat_mode
            # One number, two spellings in the store (the raw key and its canonical form):
            # matching happens here, the RULE happens in chat_mode.
            keys = {cid, _normalize_chat_id(cid) or cid}
            mode = chat_mode("whatsapp", cid,
                             owners={cid} if keys & whitelist_by_phone.keys() else set(),
                             contacts={cid} if keys & fo_phones else set(),
                             relays=set(),
                             denied={cid} if keys & denied_phones else set(),
                             channel_open=channel_open)
            # The WhatsApp window's own word for "the agent does not answer here".
            rec["type"] = "unknown" if mode == "readonly" else mode
            rec["needs_assign"] = False
        # display_name: prefer name, then contact name for resolved/phone, then "Unknown chat" for LID, else phone
        disp = (rec.get("name") or "").strip() or None
        if not disp:
            phone = resolved or rec.get("phone_number") or cid
            if phone:
                try:
                    from vaf.core.contacts_store import get_contact_name_by_phone
                    for scope in [user_info.get("user_scope_id")]:
                        disp = get_contact_name_by_phone(phone, username, scope)
                        if disp:
                            break
                except Exception:
                    pass
        if not disp and is_lid:
            disp = "Unknown chat"
        if not disp:
            disp = (rec.get("phone_number") or cid or "").strip() or "Unknown chat"
        rec["display_name"] = disp
        # The contact-book record for this number, whatever the owner decided about the
        # person, so the dashboard offers "add as contact" only to a number the book does not
        # know yet (the WhatsApp sync creates records nobody has decided about; those must not
        # look new). `contact_access` carries the decision itself - allowed, denied, or null
        # when nobody decided; `assistant_answers` is what that decision MEANS on this channel
        # right now, folded with the Inbound switch by the one rule the bridge applies
        # (`contacts_store.assistant_reach`), so the window's switch shows the answer instead
        # of offering a position whose effect it cannot know.
        rec["contact_id"] = None
        rec["contact_name"] = None
        rec["contact_access"] = None
        rec["assistant_answers"] = False
        rec["assistant_reason"] = "not_paired"
        phone_for_book = resolved or (None if is_lid else (rec.get("phone_number") or cid))
        if phone_for_book and "@" not in str(phone_for_book):
            try:
                from vaf.core.contacts_store import assistant_reach, contact_access, find_contact_by_phone
                book = find_contact_by_phone(str(phone_for_book), username, user_info.get("user_scope_id"))
                if book:
                    rec["contact_id"] = book.get("id")
                    rec["contact_name"] = (book.get("name") or "").strip() or None
                    rec["contact_access"] = contact_access(book)
                    reach = assistant_reach(book, channels=["whatsapp"],
                                            raw_policy=_ingress_policy, doors=_doors, blocked=_blocked)
                    rec["assistant_answers"] = bool(reach["answers"])
                    rec["assistant_reason"] = str(reach["reason"])
            except Exception:
                pass

    bucket_seconds = 4 * 3600
    cutoff = now_ts - 7 * 24 * 3600
    buckets: Dict[int, int] = {}
    for t in range(int(cutoff // bucket_seconds) * bucket_seconds, now_ts + 1, bucket_seconds):
        buckets[t] = 0
    for a in activity:
        ts = a.get("ts") or 0
        bucket_ts = (int(ts) // bucket_seconds) * bucket_seconds
        if bucket_ts in buckets:
            buckets[bucket_ts] += 1
    stats_4h = [{"bucket_ts": ts, "count": c} for ts, c in sorted(buckets.items())]

    # The caller's own process, not the whole bridge: a bridge running for other accounts is
    # not this account's WhatsApp running.
    running = has_process_for_user(username, user_scope_id)
    enabled_effective = channel_enabled_for_scope("whatsapp", user_scope_id)
    connected = (get_connection_status(username, wait_timeout=5.0, user_scope_id=user_scope_id)
                 if (running and enabled_effective) else False)

    # An absolute path on the host, of a log every account's link and process writes into: an
    # admin's to see, nobody else's (the window hides the line when it is null).
    log_path = None
    if caller_is_admin(request):
        try:
            from vaf.core.log_helper import get_dated_log_path
            log_path = str(get_dated_log_path("whatsapp_qr", "log"))
        except Exception:
            log_path = "logs/whatsapp_qr_<date>.log"

    # Front Office contacts (Can reach your assistant) with WhatsApp number – for dashboard display
    front_office_contacts: list = []
    try:
        from vaf.core.contacts_store import contact_endpoints, get_contacts_allowing_assistant
        user_scope_id = user_info.get("user_scope_id")
        for contact in get_contacts_allowing_assistant(username, user_scope_id=user_scope_id):
            name = (contact.get("name") or "").strip() or None
            for chat_id in contact_endpoints(contact)["whatsapp"]:
                front_office_contacts.append({"name": name, "phone_number": chat_id})
    except Exception:
        pass

    # List of LID chats for "Assign to contact" (reuses lid_to_e164_cfg, node_by_lid, lid_mappings_from_node from above)
    lid_chats_to_assign: list = []
    try:
        for rec in sessions:
            sid = str(rec.get("session_id") or "")
            if not sid.startswith("whatsapp_"):
                continue
            parts = sid.split("_")
            if len(parts) < 3:
                continue
            digits = "".join(c for c in parts[-1] if c.isdigit())
            if len(digits) < 12:
                continue
            lid_jid = f"{digits}@lid"
            resolved_config = (lid_to_e164_cfg.get(lid_jid) or "").strip() or None
            resolved_node = (node_by_lid.get(lid_jid) or "").strip() or None
            lid_chats_to_assign.append({
                "lid_jid": lid_jid,
                "chat_id": rec.get("chat_id") or digits,
                "name": rec.get("name"),
                "session_id": sid,
                "resolved_e164_from_config": resolved_config,
                "resolved_e164_from_node": resolved_node,
            })
    except Exception:
        pass

    from vaf.core.whatsapp_auth import get_linked_phone
    # An admin's view of which switched-on, linked accounts run (the restart notice clears
    # itself once the accounts it named run again); it names accounts, so nobody else gets it.
    running_by_account = None
    if caller_is_admin(request):
        from vaf.api.whatsapp_bridge import running_by_account as _running_by_account
        running_by_account = await asyncio.to_thread(_running_by_account)
    return {
        "configured": linked,
        "linked": linked,
        "linked_phone": get_linked_phone(login) if linked else None,
        "owner_number": _owner_number_for(whitelist, username, user_info.get("user_scope_id")),
        "reply_window_hours": _reply_window_hours(),
        "inbound_to_agent": whatsapp_inbound_to_agent(),
        # The Composer panel is offered only when the lane is on (the same switch as the mail window).
        "composer_enabled": _composer_enabled(),
        "running": running,
        "running_by_account": running_by_account,
        "connected": connected,
        "enabled": enabled_effective,
        "username": username,
        "sessions": sessions,
        "stats_4h": stats_4h,
        "activity": activity,
        "log_path": log_path,
        "owner_numbers": [
            {"phone_number": e.get("phone_number", ""), "vaf_username": e.get("vaf_username")}
            for e in whitelist
        ],
        # Whether the "Your number" card offers a user name field: the same check
        # `POST /whitelist/add` applies before it accepts another account's name.
        "may_register_for_others": caller_is_admin(request),
        "front_office_contacts": front_office_contacts,
        "lid_mappings_from_node": lid_mappings_from_node,
        "lid_chats_to_assign": lid_chats_to_assign,
    }


@router.get("/status")
async def get_whatsapp_status(request: Request):
    """Get WhatsApp bridge status and per-user linked state."""
    from vaf.api.whatsapp_bridge import has_process_for_user
    from vaf.core.whatsapp_auth import get_linked_phone, login_name, whatsapp_auth_exists

    user_info = request_account(request)
    username = user_info["username"]
    user_scope_id = user_info.get("user_scope_id")
    whitelist = _visible_whitelist(request, user_scope_id)

    enabled_effective = channel_enabled_for_scope("whatsapp", user_scope_id)
    # The caller's own login and process (see the dashboard).
    login = await asyncio.to_thread(login_name, username, user_scope_id)
    linked = whatsapp_auth_exists(login)
    running = has_process_for_user(username, user_scope_id)

    # "configured" is "an account is linked": that account is the agent's own number and
    # a complete outbound setup. The registered main-user number is reported separately.
    return {
        "enabled": enabled_effective,
        "running": bool(running and enabled_effective),
        "linked": linked,
        "linked_phone": get_linked_phone(login) if linked else None,
        "owner_number": _owner_number_for(whitelist, username, user_scope_id),
        "configured": linked,
        "connected": bool(running and enabled_effective and linked),
        "whitelist_count": len(whitelist),
        "username": username,
    }


# What an account that is not an admin is told when Node could not be started: the
# installation is an admin's.
START_FAILED_FOR_ACCOUNT = answer("start_failed_ask_admin")
OWN_SWITCH_OFF = "WhatsApp switched off for this account."


def _account_start_answer(ok: bool, message: str, *, admin: bool = False, username: str = "",
                          user_scope_id: str = "") -> None:
    """Raise what a failed account start answers: 500 when Node could not be started or the
    old process did not end, 400 when the account cannot start (not linked, switched off,
    the bridge stopping, stopped again before it started). An admin is told the bridge's own
    reason for this account (`start_refusal`), anybody else to ask an admin."""
    from vaf.api.whatsapp_bridge import PREVIOUS_NOT_ENDED, START_FAILED, STOP_FAILED, start_refusal
    if ok:
        return
    if message == START_FAILED:
        raise refused(500, (start_refusal(username, user_scope_id) or START_FAILED) if admin else START_FAILED_FOR_ACCOUNT)
    raise refused(500 if message in (STOP_FAILED, PREVIOUS_NOT_ENDED) else 400, message)


def _nobody_or_failed(message: str) -> None:
    """An admin's start of the whole bridge that did not start it: 400 when no account is
    linked and switched on (nothing to run is no failure), else 500 with the reason the bridge
    knows, or `message`."""
    from vaf.api.whatsapp_bridge import NOBODY_TO_RUN, anyone_to_run, start_refusal
    if not anyone_to_run():
        raise refused(400, NOBODY_TO_RUN)
    raise refused(500, start_refusal() or message, "start_failed")


@router.post("/start")
async def start_whatsapp_bridge(request: Request):
    """Start WhatsApp. An admin starts the whole bridge, or, while it runs, every switched-on
    account that has no process yet. Anybody else starts their own account's process only, as
    their sign-in names it; no body or query parameter is read."""
    from vaf.api.whatsapp_bridge import (
        is_bridge_running, start_account, start_bridge, start_missing_accounts, start_report,
    )

    if caller_is_admin(request):
        if is_bridge_running():
            started = await asyncio.to_thread(start_missing_accounts)
            message = (f"WhatsApp started for {len(started)} more account(s)." if started
                       else "WhatsApp bridge already running.")
        elif await asyncio.to_thread(start_bridge):
            message = "WhatsApp bridge started."
        else:
            message = ""
        if message:
            runs, refusal = await asyncio.to_thread(start_report)
            if not runs:
                raise refused(500, refusal)
            # `refused_accounts`: the accounts the start left out, each with its coded reason.
            return {"status": "started", "message": f"{message}\n{refusal}".strip(),
                    "refused_accounts": coded(refusal)["params"].get("accounts", [])}
        await asyncio.to_thread(_nobody_or_failed, "Failed to start WhatsApp bridge. Ensure Node.js is installed "
                                                   "and npm ci --omit=dev was run in vaf/whatsapp_node.")

    account = request_account(request)
    ok, message = await asyncio.to_thread(start_account, account["username"], account["user_scope_id"])
    _account_start_answer(ok, message)
    return {"status": "started", "message": message}


@router.post("/stop")
async def stop_whatsapp_bridge(request: Request):
    """Stop WhatsApp. An admin stops the whole bridge; anybody else stops their own account's
    process and nobody else's."""
    from vaf.api.whatsapp_bridge import stop_account, stop_bridge

    if caller_is_admin(request):
        # Also when no run is up: after a failed run the Stop is what cancels its recovery
        # (`whatsapp_bridge._whole_stops`); on an ended run it only sets a stop already set.
        # Measured before, behind `if is_bridge_running()`: an admin's Stop after a crash was
        # never counted, and the next reconnect pass brought every member back.
        stop_bridge()
        return {"status": "stopped", "message": "WhatsApp bridge stopped."}

    account = request_account(request)
    # The scope too: an account whose name equals another account's (one named like the local
    # admin) must not stop that account's process.
    if await asyncio.to_thread(stop_account, account["username"], account["user_scope_id"]) is False:
        from vaf.api.whatsapp_bridge import STOP_FAILED
        raise refused(500, STOP_FAILED)
    return {"status": "stopped", "message": "WhatsApp stopped for this account."}


@router.post("/restart")
async def restart_whatsapp_bridge(request: Request):
    """Restart WhatsApp (stop, wait for shutdown, start). Use when 'Restart bridge' doesn't
    reconnect. An admin restarts the whole bridge; anybody else restarts their own account's
    process only."""
    from vaf.api.whatsapp_bridge import (
        NOBODY_TO_RUN, START_FAILED, refused_accounts, restart_account, restart_bridge_result, start_refusal,
    )

    if caller_is_admin(request):
        ok, message, not_started = await asyncio.to_thread(restart_bridge_result)
        if ok:
            # `not_started`: the accounts whose previous process has not ended, so the new run
            # skipped them; `refused`: those whose process could not be started, `message` has the
            # reasons, and `refused_accounts` each one's coded reason. The window names them
            # instead of a plain success.
            left_out = await asyncio.to_thread(refused_accounts)
            return {"status": "restarted",
                    "message": message or "WhatsApp bridge restarted. Wait 20-30 s, then refresh.",
                    "not_started": list(not_started),
                    "refused": sorted(left_out), "refused_accounts": account_lines(left_out)}
        if message == NOBODY_TO_RUN:
            raise refused(400, NOBODY_TO_RUN)
        # An overrun (the old process did not end) and an account's own refusal say so themselves.
        raise refused(500, message if message != START_FAILED else start_refusal() or
                      "Failed to restart bridge. Check Node.js and npm ci --omit=dev in vaf/whatsapp_node.",
                      "start_failed")

    account = request_account(request)
    ok, message = await asyncio.to_thread(restart_account, account["username"], account["user_scope_id"])
    _account_start_answer(ok, message)
    return {"status": "restarted", "message": "WhatsApp restarted for this account. Wait 20-30 s, then refresh."}


class SwitchRequest(BaseModel):
    # Strict: "yes", 1 or null would otherwise be coerced into a switch the caller never set.
    enabled: StrictBool


def _write_own_switch(user_scope_id: str, enabled: bool) -> None:
    with Config._locked():
        config = Config.load()
        if Config.set_own_channel_switch(config, user_scope_id, "whatsapp", enabled):
            Config.save(config)


@router.put("/switch")
async def switch_whatsapp(request: Request, body: SwitchRequest):
    """The caller's own WhatsApp switch, admins included: the switch first, then the caller's
    own process (on: `start_account`, off: `stop_account`), and nobody else's. The account is
    the sign-in's (`request_account`); no name or scope is read from the body or the query.

    The whole-bridge routes keep their meaning for an admin (`/start`, `/stop`, `/restart`);
    this is the toggle in Connections, the stopped banner's Start and Refresh. Measured before:
    the toggle saved the switch and then called `/stop`, which for any admin is the whole
    bridge, so the local admin turning their own WhatsApp off, and a second admin turning
    theirs off, both ended every account's. The switch is written before the stop: the spawn
    gate asks it under the lock the stop takes (`whatsapp_bridge._account_may_start`), so a
    start racing this switch-off leaves no process behind. A refused start keeps the switch on:
    it is the account's choice, and the answer (400/500 with `detail`, as `/start`) says why
    it does not run yet."""
    account = request_account(request)
    return await asyncio.to_thread(_switch_own_whatsapp, account["username"], account["user_scope_id"],
                                   body.enabled, caller_is_admin(request))


def _switch_own_whatsapp(username: str, user_scope_id: str, enabled: bool, admin: bool) -> Dict[str, Any]:
    """The switch route's work, off the event loop: the switch, then the account's own process."""
    from vaf.api.whatsapp_bridge import STOP_FAILED, start_account, stop_account

    _write_own_switch(user_scope_id, enabled)
    if not enabled:
        if stop_account(username, user_scope_id) is False:
            raise refused(500, STOP_FAILED)
        return {"enabled": False, "running": False, "message": OWN_SWITCH_OFF}
    ok, message = start_account(username, user_scope_id)
    _account_start_answer(ok, message, admin=admin, username=username, user_scope_id=user_scope_id)
    return {"enabled": True, "running": True, "message": message}


def _get_whatsapp_compaction_info(session_id: str) -> tuple:
    """Return (last_compaction_at_turn, compaction_interval) for a session."""
    from vaf.core.config import Config

    interval = int(Config.get("memory_compaction_interval", 15))
    try:
        from vaf.core.session import SessionManager
        _sm = SessionManager()
        _session = _sm.load(session_id)
        _runtime = getattr(_session, "runtime_state", None) or {}
        if "last_compaction_at_turn" in _runtime:
            last = int(_runtime["last_compaction_at_turn"])
            return (last, interval)
    except Exception:
        pass
    try:
        compaction_path = Config.APP_DIR / "compaction_state.json"
        if compaction_path.exists():
            with open(compaction_path, "r", encoding="utf-8") as f:
                state = json.load(f)
            v = state.get(session_id)
            if isinstance(v, dict) and "turn" in v:
                return (int(v.get("turn", 0)), interval)
            if isinstance(v, (int, float)):
                return (int(v), interval)
    except Exception:
        pass
    return (0, interval)


@router.get("/session/{session_id}/history")
async def get_whatsapp_session_history(session_id: str, request: Request):
    """Return message history and compaction stats for a WhatsApp session."""
    if not session_id.startswith("whatsapp_"):
        raise refused(400, "Invalid session id", "bad_request")
    if not caller_is_admin(request):
        # The one ownership rule, by the scope the chat's file records. Not by the id's
        # shape: "whatsapp_<username>_" is a prefix of another account's chats whenever
        # that account's name extends this one's ("anna" and "anna_m"). The scope is the
        # one the request was authenticated with; a missing chat is refused, there is no
        # history to show for it.
        from vaf.core.session import get_manager, session_access_allowed
        scope = request_account(request)["user_scope_id"]
        allowed, _ = session_access_allowed(get_manager(), session_id,
                                            user_scope_id=scope, is_admin=False)
        if not allowed:
            raise refused(403, "Access denied", "no_access")
    try:
        from vaf.core.session import SessionManager

        session_mgr = SessionManager()
        session = session_mgr.load(session_id)
        messages = [
            {"role": m.role, "content": (m.content or "")[:2000], "timestamp": getattr(m, "timestamp", None)}
            for m in (session.messages or [])
        ]
        runtime_state = getattr(session, "runtime_state", None) or {}
        user_turn_count = runtime_state.get("user_turn_count", 0)
        if user_turn_count == 0 and session.messages:
            user_turn_count = sum(1 for m in (session.messages or []) if getattr(m, "role", None) == "user")
        last_compaction_at_turn, compaction_interval = _get_whatsapp_compaction_info(session_id)
        return {
            "session_id": session_id,
            "messages": messages,
            "user_turn_count": user_turn_count,
            "compaction_interval": compaction_interval,
            "last_compaction_at_turn": last_compaction_at_turn,
        }
    except FileNotFoundError:
        last_compaction_at_turn, compaction_interval = _get_whatsapp_compaction_info(session_id)
        return {
            "session_id": session_id,
            "messages": [],
            "user_turn_count": 0,
            "compaction_interval": compaction_interval,
            "last_compaction_at_turn": last_compaction_at_turn,
        }
    except Exception as e:
        logger.exception("WhatsApp session history error: %s", e)
        raise refused(500, describe_error(e))


_QR_DRAW_FAILED = answer("qr_not_drawn")


def _flow_is_current(key: str, flow: object) -> bool:
    """Whether `flow` is still the account's current link flow. Caller holds `_qr_lock`."""
    return _qr_flows.get(key) is flow


def _set_flow_state(key: str, flow: object, state: Dict[str, Any]) -> bool:
    """Write the account's link state, but only while `flow` is its current flow. False when
    the flow was replaced or ended: the caller stops."""
    with _qr_lock:
        if not _flow_is_current(key, flow):
            return False
        _qr_state[key] = state
        return True


def _release_link_node(key: str, proc: Any) -> None:
    """Drop the handle of a link Node that has exited (and only then)."""
    with _qr_lock:
        if _qr_procs.get(key) is proc and proc.poll() is not None:
            _qr_procs.pop(key, None)


def _end_link_flow(user_scope_id: Any) -> bool:
    """End the account's link flow: its token and state go at once, so the flow's thread
    spawns nothing and writes nothing more, and its Node is terminated. The Node's handle stays
    until its exit is confirmed, so a Node that survived is ended again by the next start or
    reset. True when no link Node of this account runs afterwards."""
    key = _scope_key(user_scope_id)
    with _qr_lock:
        _qr_flows.pop(key, None)
        _qr_state.pop(key, None)
        proc = _qr_procs.get(key)
    if proc is None:
        return True
    from vaf.api.whatsapp_bridge import _terminate   # terminate, wait, kill, wait (TERMINATE_WAIT)
    ended = _terminate(proc)
    _release_link_node(key, proc)
    return ended


def _on_link_account_revoked(user_scope_id: str) -> None:
    """Revocation listener: a deactivated or deleted account's link flow ends; a narrowing of
    its rights or a demotion leaves it alone."""
    key = _scope_key(user_scope_id)
    with _qr_lock:
        if key not in _qr_flows and key not in _qr_procs:
            return      # nothing of this account: no directory query for every narrowing
    from vaf.core import revocation
    scope = str(user_scope_id or "").strip()
    if revocation.is_revoked(scope) or not revocation.account_stands(scope):
        _end_link_flow(scope)


def register_revocation_listener() -> None:
    from vaf import add_revocation_listener
    add_revocation_listener(_on_link_account_revoked)


register_revocation_listener()


def _run_qr_login(username: str, user_scope_id: str, flow: object) -> None:
    """The link flow of one account: spawn Node on the account's login folder, capture its QR
    code into `_qr_state[<scope>]`, and end when the phone linked. Acts only while `flow` is
    the account's current flow (`_qr_flows`); `/qr/start` and a revocation end it."""
    from vaf.core.log_helper import log_whatsapp_qr
    from vaf.core.whatsapp_auth import get_whatsapp_auth_dir
    import json

    key = _scope_key(user_scope_id)
    log_whatsapp_qr(f"[VAF] QR flow started for user={username}")
    auth_dir = get_whatsapp_auth_dir(username)
    # Owner-only before anything can return early: a missing Node or a failed dependency
    # install below ends this flow before Node is spawned, which is the other place the
    # directory is corrected, and an earlier link's key files would stay readable. A
    # directory this process cannot create or list is an answer for the setup screen, not
    # an exception: this runs in a thread, so an uncaught one would leave nothing in
    # _qr_state and the screen would wait for a QR code that never comes.
    from vaf.core.whatsapp_auth import LoginCopyFailed, harden_auth_dir, note_connected
    try:
        auth_dir.mkdir(parents=True, exist_ok=True)
        harden_auth_dir(auth_dir)
    except OSError as e:
        log_whatsapp_qr(f"[VAF] Session directory not usable: {e}")
        _set_flow_state(key, flow, {"error": answer("login_folder_failed", reason=describe_error(e)), "ts": 0})
        return
    from vaf.api.whatsapp_bridge import _node_path, node_problem
    node = _node_path()
    wa_js = Path(__file__).resolve().parents[1] / "whatsapp_node" / "wa-bridge.js"
    if not node or not wa_js.exists():
        problem = node_problem() if not node else answer("bridge_files_missing")
        log_whatsapp_qr(f"[VAF] {problem}")
        _set_flow_state(key, flow, {"error": problem, "ts": 0})
        return
    # The bridge's node_modules are installed here, not by hand: first link on a fresh
    # install, or a lockfile bump after `vaf update`, both land on this path.
    from vaf.api.whatsapp_bridge import LoginInUse, _terminate, ensure_bridge_deps, spawn_node_bridge
    if not _set_flow_state(key, flow, {"message": answer("preparing"), "ts": 0}):
        return
    deps_ok, deps_msg = ensure_bridge_deps()
    if not deps_ok:
        log_whatsapp_qr(f"[VAF] {deps_msg}")
        _set_flow_state(key, flow, {"error": deps_msg, "ts": 0})
        return
    proc = None
    try:
        # Spawned and registered under the lock, and only while this flow is current: a flow
        # replaced during the install (minutes) must not start a Node next to its successor's,
        # and one whose account was deactivated or deleted meanwhile starts none at all (the
        # revocation listener ends what is registered; this ends what was not yet). Whether
        # the account still stands is a store read, asked BEFORE the lock: `/qr` takes
        # `_qr_lock` on the event loop, and a store that hangs would hold every account's poll.
        # Under the lock only the in-memory mark is asked, which is set before the listeners
        # run, so a revocation in this process cannot slip between the two.
        from vaf.core import revocation
        scope = str(user_scope_id or "").strip()
        stands = revocation.account_stands(scope)
        with _qr_lock:
            if not _flow_is_current(key, flow):
                log_whatsapp_qr("[VAF] QR flow replaced before its Node started; nothing spawned")
                return
            if not stands or revocation.is_revoked(scope):
                _qr_flows.pop(key, None)
                _qr_state[key] = {"error": LINK_ACCOUNT_ENDED, "ts": time.time()}
                log_whatsapp_qr("[VAF] QR flow of a deactivated or deleted account; nothing spawned")
                return
            try:
                proc = spawn_node_bridge(node, wa_js, auth_dir)
            except LoginInUse:
                _qr_state[key] = {"error": LOGIN_IN_USE, "ts": time.time()}
                log_whatsapp_qr("[VAF] QR flow refused: a WhatsApp process runs on this login")
                return
            except LoginCopyFailed as e:
                _qr_state[key] = {"error": answer("login_copy_failed", str(e), reason=e.reason), "ts": time.time()}
                log_whatsapp_qr(f"[VAF] {e}")
                return
            _qr_procs[key] = proc
        log_whatsapp_qr(f"[VAF] Node process spawned pid={proc.pid}")

        def _log_stderr():
            try:
                from vaf.core.log_helper import log_whatsapp_qr
                for line in (proc.stderr or []):
                    s = (line or "").strip()
                    if s:
                        log_whatsapp_qr(f"[stderr] {s}")
                        logger.warning("[wa-bridge] %s", s)
            except Exception:
                pass

        _stderr_thread = threading.Thread(target=_log_stderr, daemon=True)
        _stderr_thread.start()

        try:
            for line in proc.stdout:
                line = (line or "").strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                typ = obj.get("type")
                if typ == "qr":
                    qr_data = str(obj.get("qr") or "")
                    log_whatsapp_qr(f"[VAF] Received: qr (len={len(qr_data)})")
                    if not qr_data:
                        continue
                    # Drawn here, on this machine, once per code: the value is the link's
                    # pairing reference and keys, so it never goes to a renderer elsewhere,
                    # and the route answers the PNG without drawing on every poll. Looked up
                    # at call time, as the Veyllo App pairing does, so there is one renderer.
                    from vaf.api.auth_routes import qr_png_base64
                    try:
                        qr_png = qr_png_base64(qr_data)
                    except Exception as e:
                        # Only the exception's type: its text may quote the value.
                        log_whatsapp_qr(f"[VAF] QR code could not be drawn ({type(e).__name__})")
                        _set_flow_state(key, flow, {"error": _QR_DRAW_FAILED, "ts": time.time()})
                        proc.terminate()
                        return
                    if not _set_flow_state(key, flow, {"qr_png": qr_png, "ts": time.time()}):
                        return
                elif typ == "connected":
                    self_jid = obj.get("selfJid") or ""
                    phone = _jid_to_phone(self_jid)
                    log_whatsapp_qr(f"[VAF] Received: connected selfJid={self_jid} phone={phone}")
                    note_connected(auth_dir)
                    # Ended BEFORE the state says connected: the wizard's next step starts the
                    # account's process on this login, which must not find the link Node still
                    # on it (two sockets on one login evict each other). One that does not end
                    # is reported, and its handle stays for the next start or reset.
                    if not _terminate(proc):
                        log_whatsapp_qr("[VAF] The link process did not end after the link")
                        _set_flow_state(key, flow, {"error": LINK_NODE_SURVIVED, "ts": time.time()})
                        return
                    _set_flow_state(key, flow, {"connected": True, "phone": phone, "ts": time.time()})
                    return
                elif typ == "error":
                    log_whatsapp_qr(f"[VAF] Received: error msg={obj.get('message', '')}")
                    if not _set_flow_state(key, flow, {"error": node_answer(obj), "ts": time.time()}):
                        return
            if proc.poll() is not None:
                with _qr_lock:
                    s = _qr_state.get(key, {})
                    if _flow_is_current(key, flow) and not s.get("connected") and not s.get("error"):
                        code = proc.returncode or -1
                        log_whatsapp_qr(f"[VAF] Process exited without connected/error code={code}")
                        _qr_state[key] = {"error": answer("link_process_ended", status=code), "ts": time.time()}
        finally:
            _release_link_node(key, proc)
    except Exception as e:
        why = describe_error(e)
        _set_flow_state(key, flow, {"error": answer("internal_error", why, reason=why), "ts": 0})
        if proc is not None:
            _release_link_node(key, proc)


@router.get("/chat-messages")
async def get_whatsapp_chat_messages(request: Request, chat_id: str, limit: int = 200):
    """The WhatsApp messages of one chat, oldest first, in the shape the dashboard's
    conversation pane reads (role/content/timestamp).

    Source is the per-user message store, not the agent session: the store holds every
    message that passed through the bridge (history sync, inbound, the agent's sends),
    while the session transcript only exists once the agent itself answered in that chat.
    A chat listed from a history sync therefore has a full conversation here and an
    empty session, which is what the pane used to show. Direction maps to the pane's
    roles: "in" is the other side (user bubble), "out" is what left our number
    (assistant bubble), whether the agent or a person on the agent's phone sent it."""
    from datetime import datetime
    from vaf.core.channel_message_store import get_chat_messages

    cid = (chat_id or "").strip()
    if not cid:
        raise refused(400, "chat_id required", "bad_request")
    user_info = request_account(request)
    username = user_info["username"]
    user_scope_id = user_info.get("user_scope_id")
    rows = get_chat_messages(username, cid, limit=min(max(int(limit or 200), 1), 200), user_scope_id=user_scope_id)
    messages = []
    for r in sorted(rows, key=lambda r: float(r.get("ts") or 0)):
        ts = float(r.get("ts") or 0)
        messages.append({
            "role": "assistant" if (r.get("direction") or "in") == "out" else "user",
            "content": (r.get("body") or "")[:2000],
            "timestamp": datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else None,
            "content_type": r.get("content_type") or "text",
        })
    session_id = whatsapp_session_id(username, cid, fallback="")
    out = {"chat_id": cid, "session_id": session_id, "messages": messages}
    # The Memory Learning counter travels only for a chat that can learn (see
    # _learns_from_chat); the pane shows no counter when the fields are absent.
    if session_id and _learns_from_chat(request, cid):
        user_turns = 0
        try:
            from vaf.core.session import SessionManager
            _session = SessionManager().load(session_id)
            user_turns = sum(1 for m in (_session.messages or []) if getattr(m, "role", "") == "user")
        except Exception:
            user_turns = 0
        last_turn, interval = _get_whatsapp_compaction_info(session_id)
        out.update({"user_turn_count": user_turns, "compaction_interval": interval, "last_compaction_at_turn": last_turn})
    return out


@router.get("/avatar")
async def get_whatsapp_avatar(request: Request, chat_id: str):
    """The profile picture of a chat, as WhatsApp Web shows it. 404 when the person shows
    none (privacy setting) or the bridge is down; the bridge caches both answers for a day."""
    import asyncio
    from fastapi.responses import Response
    from vaf.api.whatsapp_bridge import get_avatar, has_process_for_user
    from vaf.core.contacts_store import whatsapp_send_jid

    cid = (chat_id or "").strip()
    if not cid:
        raise refused(400, "chat_id required", "bad_request")
    user_info = request_account(request)
    username = user_info["username"]
    chat_jid = cid if "@" in cid else whatsapp_send_jid(cid, user_info.get("user_scope_id"))
    if not chat_jid:
        raise refused(404, "no picture", "not_found")
    # A cached answer needs no process; only a first lookup does.
    runs = has_process_for_user(username, user_info.get("user_scope_id"))
    result = await asyncio.to_thread(get_avatar, username, chat_jid, 8.0 if runs else 0.1,
                                     user_scope_id=user_info.get("user_scope_id"))
    if not result:
        raise refused(404, "no picture", "not_found")
    data, mime = result
    # The CDN chose this type. A picture is a raster image; anything else (SVG, several
    # types joined) is not served as one (vaf/core/safe_media.py). Nothing recorded: jpeg.
    from vaf.core.safe_media import raster_image_type
    media_type = raster_image_type(mime or "image/jpeg")
    if not media_type:
        raise refused(404, "no picture", "not_found")
    return Response(content=data, media_type=media_type,
                    headers={"Cache-Control": "private, max-age=3600",
                             "X-Content-Type-Options": "nosniff"})


@router.post("/contacts/resync")
async def resync_whatsapp_contacts(request: Request):
    """Fetch the phone's contact names again (full app-state contact snapshot), for a
    bridge that missed the first sync. Names then reach the chat list and the contact
    book through the ordinary events."""
    import asyncio
    from vaf.api.whatsapp_bridge import resync_contacts
    user_info = request_account(request)
    _require_own_process(user_info)
    ok, error = await asyncio.to_thread(resync_contacts, user_info["username"], 60.0, user_info.get("user_scope_id"))
    if not ok:
        raise refused(502, error or "Contact sync failed.", "names_not_fetched")
    return {"status": "ok"}


class OlderMessagesRequest(BaseModel):
    chat_id: str
    count: int = 50


@router.post("/chat-messages/older")
async def load_older_whatsapp_messages(request: Request, body: OlderMessagesRequest):
    """Ask WhatsApp for older messages of one chat (on-demand history sync) and report how
    many the store holds before and after. The pane reloads from the store afterwards."""
    import asyncio
    from vaf.api.whatsapp_bridge import fetch_older_messages
    from vaf.core.contacts_store import whatsapp_send_jid

    cid = (body.chat_id or "").strip()
    if not cid:
        raise refused(400, "chat_id required", "bad_request")
    user_info = request_account(request)
    chat_jid = cid if "@" in cid else whatsapp_send_jid(cid, user_info.get("user_scope_id"))
    if not chat_jid:
        raise refused(400, "chat_id is not a phone number or chat address", "bad_request")
    _require_own_process(user_info)
    result = await asyncio.to_thread(
        fetch_older_messages,
        user_info["username"], chat_jid, cid, user_info.get("user_scope_id"),
        min(max(int(body.count or 50), 1), 200),
    )
    if not result.get("ok"):
        raise refused(502, result.get("error") or "History request failed.", "older_not_fetched")
    return {"chat_id": cid, "stored_before": result["stored_before"], "stored_after": result["stored_after"],
            "loaded": max(0, int(result["stored_after"]) - int(result["stored_before"])),
            "no_cursor": bool(result.get("no_cursor"))}


def _qr_answer(content: Dict[str, Any]) -> JSONResponse:
    """Every answer of the QR poll is `no-store`: one of them carries the code that links a
    device, and no cache between here and the browser may keep it."""
    return JSONResponse(content=content, headers={"Cache-Control": "no-store"})


@router.get("/qr")
async def get_qr_code(request: Request):
    """Get current QR code for linking (or status). Poll until connected. The code comes as
    `qr_png`, a PNG drawn on this machine; its value is not part of the answer. An error and a
    waiting answer carry `code` and `params` (`whatsapp_answers`) next to the English text. The
    state is the calling account's own flow, read by its scope."""
    try:
        user_info = request_account(request)
        key = _scope_key(user_info.get("user_scope_id"))

        with _qr_lock:
            state = dict(_qr_state.get(key, {})) if key else {}

        if state.get("connected"):
            phone = state.get("phone") or ""
            return _qr_answer({"status": "connected", "message": "WhatsApp linked successfully.", "phone": phone})
        if state.get("error"):
            return _qr_answer({"status": "error", "error": state["error"], **coded(state["error"])})
        if state.get("qr_png"):
            return _qr_answer({"status": "qr", "qr_png": state["qr_png"]})
        message = state.get("message") or answer("waiting")
        return _qr_answer({"status": "waiting", "message": message, **coded(message)})
    except WhatsAppRefused as e:
        # The poll answers every state with 200, and an interface that reads `status` relies on it:
        # a sign-in without an account is an error in the answer, under its own code.
        return _qr_answer({"status": "error", "error": e.detail, "code": e.code, "params": e.params})
    except Exception as e:
        logger.exception("WhatsApp QR endpoint error: %s", e)
        error = answer("internal_error", reason=describe_error(e))
        return _qr_answer({"status": "error", "error": error, **coded(error)})


@router.post("/qr/reset")
async def reset_whatsapp_auth(request: Request):
    """Remove the caller's WhatsApp login, so the next QR flow links afresh (Re-link, or a
    session that was logged out). The caller's own link flow and own process end first, held
    to the caller's scope; nothing is removed while a process still runs on the login (500
    when the caller's own did not end, 409 when another one runs on it), nor for a name that
    is not one folder name or is another account's (500, LOGIN_NAME_NOT_A_FOLDER). The login is
    the one the account runs on (`whatsapp_auth.login_name`); a second one under the account's
    other spelling is left, and is the account's login from then on. Nobody else's process is
    stopped. The whole transition runs under the account's `_flow_lock`, so a start cannot spawn a link
    Node on the login while it is removed; 409 FLOW_BUSY when the lock stays taken."""
    import asyncio

    from vaf.api.whatsapp_bridge import PREVIOUS_NOT_ENDED, STOP_FAILED, login_in_use, stop_account
    from vaf.core.whatsapp_auth import get_whatsapp_auth_dir, is_one_folder_name, login_name, remove_login

    user_info = request_account(request)
    username = user_info["username"]
    user_scope_id = user_info.get("user_scope_id")

    def _reset() -> Optional[WhatsAppRefused]:
        lock = _take_flow_lock(user_scope_id)
        if lock is None:
            return refused(409, FLOW_BUSY)
        try:
            _end_link_flow(user_scope_id)
            if stop_account(username, user_scope_id) is False:
                return refused(500, STOP_FAILED)
            login = login_name(username, user_scope_id)
            if not login:
                return refused(500, LOGIN_NAME_NOT_A_FOLDER)
            if login_in_use(get_whatsapp_auth_dir(login)):
                return refused(409, PREVIOUS_NOT_ENDED)
            if not is_one_folder_name(login):
                return refused(500, LOGIN_NAME_NOT_A_FOLDER)
            if not remove_login(login):
                return refused(500, LOGIN_NOT_REMOVED)
        finally:
            lock.release()
        return None
    refusal = await asyncio.to_thread(_reset)
    if refusal is not None:
        raise refusal
    return {"status": "reset", "message": "Auth cleared. You can start a new QR flow."}


@router.post("/qr/start")
async def start_qr_flow(request: Request):
    """Start the caller's QR link flow; the code appears in the `/qr` poll. The caller's
    previous link flow ends first. While a WhatsApp process runs on the caller's login (its
    own connection, or a link Node that did not end) nothing starts: 409, and `/qr` shows
    LOGIN_IN_USE too, for an interface that reads only the poll."""
    import asyncio

    user_info = request_account(request)
    username = user_info["username"]
    user_scope_id = user_info.get("user_scope_id")
    began = await asyncio.to_thread(_begin_link_flow, username, user_scope_id)
    if began == "unusable":
        raise refused(500, LOGIN_NAME_NOT_A_FOLDER)
    if began != "started":
        raise refused(409, LOGIN_IN_USE if began == "in_use" else FLOW_BUSY)
    return {"status": "started", "message": "Scan the QR code in WhatsApp (Linked Devices). Poll GET /api/whatsapp/qr for the QR."}


def _begin_link_flow(username: str, user_scope_id: Any) -> str:
    """`/qr/start`'s transition, whole under the account's `_flow_lock`: end the old flow, look
    at the login, install the new token and start its thread. "started"; "in_use" (and
    `LOGIN_IN_USE` in the poll) while a WhatsApp process runs on the login; "busy" when the
    account's lock stays taken for FLOW_LOCK_WAIT (another start or reset still ending a Node);
    "unusable" (in the poll too) when the name is another account's. The login is the folder the
    account runs on (`whatsapp_auth.login_name`), so a link never begins a second one."""
    from vaf.api.whatsapp_bridge import login_in_use
    from vaf.core.whatsapp_auth import get_whatsapp_auth_dir, login_name

    key = _scope_key(user_scope_id)
    lock = _take_flow_lock(user_scope_id)
    if lock is None:
        return "busy"
    try:
        _end_link_flow(user_scope_id)
        flow = object()
        login = login_name(username, user_scope_id)
        if not login or login_in_use(get_whatsapp_auth_dir(login)):
            with _qr_lock:
                _qr_flows[key] = flow
                _qr_state[key] = {"error": LOGIN_IN_USE if login else LOGIN_NAME_NOT_A_FOLDER, "ts": time.time()}
            return "in_use" if login else "unusable"
        with _qr_lock:
            _qr_flows[key] = flow
        threading.Thread(target=_run_qr_login, args=(login, user_scope_id, flow), daemon=True).start()
        return "started"
    finally:
        lock.release()


@router.post("/whitelist/remove")
async def remove_whitelist_entry(request: Request, body: WhitelistAddRequest):
    """Remove the owner entries that carry this number: every one for an admin, the caller's own
    for everybody else. For a number the caller did not register the answer is the same whether
    another account registered it or nobody did, so nobody learns here which numbers are
    registered; `whitelist_count` counts the entries the caller may see."""
    phone = (body.phone_number or "").strip()
    if not phone:
        raise refused(400, "phone_number required", "bad_request")
    is_admin = caller_is_admin(request)
    user_info = request_account(request)
    user_scope_id = user_info.get("user_scope_id")

    def removes(e) -> bool:
        # A non-admin removes their OWN entries for the number and nothing else. Two accounts
        # may register the same number; the check used to authorise by the first entry that
        # carried it and then remove every one, so an account removed the admin's owner entry.
        return (isinstance(e, dict) and str(e.get("phone_number", "")).strip() == phone
                and (is_admin or str(e.get("user_scope_id")) == str(user_scope_id)))

    from vaf.core.channel_pairing import _whatsapp_whitelist
    with Config._locked():  # from load to save, so no other write in between is lost
        config = Config.load()
        wc, whitelist = _whatsapp_whitelist(config)
        kept = [e for e in whitelist if not removes(e)]
        removed = len(kept) < len(whitelist)
        if removed:
            config["whatsapp_config"] = {**wc, "whitelist": kept}
            Config.save(config)
    if removed:
        log_security_event("channel_unpaired", channel="whatsapp", username=str(user_info.get("username") or ""),
                           path=phone, detail=f"owner {phone}")
    return {"status": "removed", "message": "Whitelist entry removed.",
            "whitelist_count": len(_visible_whitelist(request, user_scope_id))}


@router.post("/whitelist/add")
async def add_whitelist_entry(request: Request, body: WhitelistAddRequest):
    """Register the number an account chats with its agent from (`phone_number -> account`).

    Whose number it is: the caller's own account, unless an admin names another one by its
    user name. That name is looked up in the account directory (`config.account_for_username`,
    off the event loop: the directory is a database query; the exact name decides, a
    casefolded match only when one account has it) and the entry is filed under THAT
    account's scope; an unknown, inactive or ambiguous name is refused (404), and a
    `user_scope_id` that is not the named account's is refused (400). An account that is not an admin may name
    nobody else, by name or by scope (403); it used to get its own entry silently. The entry
    is written by `channel_pairing.pair_whatsapp_number`, which changes only the target
    account's entry, found by scope: an older version filed a number an admin registered for
    another account under the admin's own scope, and matched an existing entry by name too, so
    an ordinary account named "admin" could overwrite the admin's entry. Entries filed that
    way are moved when the bridge starts (`channel_pairing.refile_whatsapp_owner_numbers`)."""
    user_info = request_account(request)
    phone = (body.phone_number or "").strip()
    if not phone:
        raise refused(400, "phone_number required", "bad_request")
    own_scope = str(user_info["user_scope_id"]).strip()
    own_name = str(user_info["username"]).strip()
    name = (body.vaf_username or "").strip()
    scope_in = (body.user_scope_id or "").strip()
    if not caller_is_admin(request):
        # Casefolded: any spelling of the caller's own name only ever selects the caller's own
        # scope, so no directory lookup is needed (and none tells a non-admin who exists).
        if (name and name.casefold() != own_name.casefold()) or (scope_in and scope_in != own_scope):
            raise refused(403, answer("own_number_only"))
        target_scope, target_name = own_scope, own_name
    elif not name or name == own_name:
        target_scope, target_name = own_scope, own_name
    else:
        # Every other spelling is looked up, the caller's own in another case too: an admin
        # named "Straße" next to an account named "strasse" registers for that account, not
        # for herself.
        from vaf.core.config import account_for_username
        account = await asyncio.to_thread(account_for_username, name)
        if account is None:
            raise refused(404, answer("unknown_account", name=name))
        target_scope, target_name = account
    if scope_in and scope_in != target_scope:
        raise refused(400, f"user_scope_id does not belong to {target_name}.", "bad_request")

    # The linked account is the agent's own number. Registering it as the main-user
    # number would recreate the "chat with yourself" model this bridge no longer supports.
    from vaf.core.whatsapp_auth import get_linked_phone, login_name
    linked_phone = get_linked_phone(await asyncio.to_thread(login_name, target_name, target_scope))
    from vaf.core.contacts_store import phone_digits_canonical
    phone_key = phone_digits_canonical(phone)
    if linked_phone and phone_key and phone_key == phone_digits_canonical(linked_phone):
        raise refused(400, answer("agents_own_number"))

    from vaf.core.channel_pairing import pair_whatsapp_number
    status = pair_whatsapp_number(phone, user_scope_id=target_scope, username=target_name,
                                  changed_by=str(user_info.get("username") or ""))
    # The owner number is the one sender that gets the agent's full tool set: recorded in the
    # security log by the writer whoever registered it, so the log answers "who may talk to
    # the agent, and since when" rather than only "who was turned away".
    if status == "added":
        return {"status": "added", "message": "Whitelist entry added.", "vaf_username": target_name}
    return {"status": "updated", "message": "Whitelist entry updated.", "vaf_username": target_name}


# A LID is WhatsApp's opaque per-person id: ASCII digits and "@lid", nothing else (no
# ":device" suffix, no other server). 24 digits is far above the 15 a LID carries today.
_LID_JID = re.compile(r"[0-9]{1,24}@lid")
# How many LIDs one non-admin account may bind in its own lane. A person's contact book
# rarely holds more LID-addressed chats; the cap keeps one account from growing the shared
# config file without bound.
LID_BINDINGS_PER_ACCOUNT = 1000


@router.post("/lid-assign")
async def assign_lid_to_number(request: Request, body: LidAssignRequest):
    """Bind a WhatsApp LID chat (``123456789012345@lid``) to the number it stands for, so the
    bridge reads that chat as that number (and a send to the number may go to the LID).

    An admin's binding goes into the shared map (`whatsapp_config.lid_to_e164`), which every
    account's bridge reads. Anybody else's goes into their own map
    (`lid_to_e164_by_scope[<their scope>]`), which only their own lane reads
    (`contacts_store.whatsapp_lid_map`). Measured on the single map: a non-admin bound a LID to
    the admin's own number, the admin's bridge then answered that sender as the admin, and
    every send to the admin's number went to that sender. The number is the caller's word,
    whitelist and contact book included (both are self-asserted), so "own" is safe only where
    the binding acts on nobody else's lane.

    The LID must be digits and ``@lid``, the number 7 to 15 digits in the form every send
    uses (`whatsapp_store_key`), and the two must differ: a LID whose digits are the number's
    is not a LID (the bridge refuses to learn one too)."""
    from vaf.core.contacts_store import (bind_whatsapp_lid, share_whatsapp_lid, whatsapp_lid_map,
                                         whatsapp_store_key)
    from vaf.core.shown_text import phone_digits

    lid_jid = (body.lid_jid or "").strip()
    if not _LID_JID.fullmatch(lid_jid):
        raise refused(400, answer("lid_not_valid"))
    plain = phone_digits(body.phone_number or "")
    phone = whatsapp_store_key(plain) if plain else None
    if not phone:
        raise refused(400, answer("phone_not_valid"))
    if lid_jid.split("@", 1)[0] == phone[1:]:
        raise refused(400, answer("lid_is_the_number"))
    if caller_is_admin(request):
        who = request_account(request)
        scope = None
    else:
        who = request_account(request)
        scope = who["user_scope_id"]
    with Config._locked():  # from load to save, so no other write in between is lost
        config = Config.load()
        wc = config.get("whatsapp_config") or {}
        wc = dict(wc) if isinstance(wc, dict) else {}
        if scope is None:
            shared = wc.get("lid_to_e164") if isinstance(wc.get("lid_to_e164"), dict) else {}
            previous = str(shared.get(lid_jid) or "").strip()
            own_scope = who.get("user_scope_id")
            own_before = str(whatsapp_lid_map(own_scope, whatsapp_config=wc).get(lid_jid) or "").strip()
            # With the admin's own scope: a map of its own from before it became an admin outranks
            # the shared one on its lane, and would keep the old answer there.
            wc = share_whatsapp_lid(wc, lid_jid, phone, own_scope, assigned=True)
            if previous == phone:
                # The shared pair stands already; what this changed is the admin's own lane.
                previous = own_before
        else:
            by_scope = dict(wc.get("lid_to_e164_by_scope") or {}) if isinstance(wc.get("lid_to_e164_by_scope"), dict) else {}
            own = dict(by_scope.get(scope) or {}) if isinstance(by_scope.get(scope), dict) else {}
            if lid_jid not in own and len(own) >= LID_BINDINGS_PER_ACCOUNT:
                raise refused(409, answer("too_many_assigned", limit=LID_BINDINGS_PER_ACCOUNT))
            previous = str(own.get(lid_jid) or "").strip()
            by_scope[scope] = bind_whatsapp_lid(own, lid_jid, phone)
            wc["lid_to_e164_by_scope"] = by_scope
        config["whatsapp_config"] = wc
        Config.save(config)
    # Binding a LID chat to an allowed number gives that chat the number's access; the
    # same binding written again changes nothing and records nothing. `path` is the LID, so
    # the log names who made each binding.
    if previous != phone:
        log_security_event("channel_paired", channel="whatsapp",
                           username=str(who.get("username") or ""),
                           path=lid_jid, detail=f"lid {lid_jid} as {phone}" + (f" (was {previous})" if previous else "")
                           + ("" if scope is None else " (this account only)"))
    if scope is None:
        message = f"LID {lid_jid} assigned to {phone} for every account. The bridge will accept messages from this chat."
    else:
        message = (f"Chat {lid_jid} is assigned to {phone} for your account only. "
                   "Your agent now treats its messages as coming from that number.")
    return {"status": "assigned", "message": message, "lid_jid": lid_jid, "phone_number": phone}


@router.post("/sync-chats")
async def sync_whatsapp_chats_route(request: Request):
    """Request full chat list sync from WhatsApp (Baileys fetchMessageHistory). Use when the left chat list is incomplete. Returns updated chats count."""
    import asyncio
    from vaf.api.whatsapp_bridge import sync_whatsapp_chats

    user_info = request_account(request)
    username = user_info["username"]
    _require_own_process(user_info)
    chats = await asyncio.to_thread(sync_whatsapp_chats, username, 25.0,
                                    user_scope_id=user_info.get("user_scope_id"))
    return {"status": "ok", "chats_count": len(chats), "message": "Chat list synced from WhatsApp. Refresh the dashboard to see all chats."}


@router.get("/config")
async def get_whatsapp_config(request: Request):
    """Get WhatsApp config (for UI)."""
    user_info = request_account(request)
    user_scope_id = user_info.get("user_scope_id")
    return {
        "enabled": channel_enabled_for_scope("whatsapp", user_scope_id),
        "whitelist": _visible_whitelist(request, user_scope_id),
    }


# ── Composer and the person's own send, from the dashboard ─────────────────────
#
# Both exist for the chats the AGENT does not answer in (read-only senders, or the
# whole channel with inbound_to_agent off): the person reads the chat in VAF and
# answers it themselves, from the agent's number, optionally with a draft the
# Composer wrote. The Composer is the shared one (vaf/core/composer.py, its IO in
# vaf/core/composer_lane.py): ONE model call, NO tools, text into the compose box;
# the person presses Send. The send lane is the bridge's own, so the stored row and
# the activity come from the sender loop as for every other outbound message.

class ComposerRequest(BaseModel):
    chat_id: str
    mode: str = "draft"
    instruction: str = ""
    draft: str = ""
    turns: Optional[list] = None
    #: The name the dashboard shows for the chat: the memory fallback query when nothing
    #: was typed, and the label of rows the store has no name for. Untrusted text; it only
    #: ever lands inside the fence or in a memory query, never in an instruction.
    chat_label: str = ""


#: The longest message the window sends at once.
MESSAGE_LIMIT = 20000


class SendRequest(BaseModel):
    chat_id: str
    text: str


@router.post("/composer")
async def whatsapp_composer(request: Request, body: ComposerRequest):
    """Draft a reply to one WhatsApp chat, or rewrite the person's own text; SSE frames
    exactly as `POST /api/mail/composer` sends them. It NEVER sends: the text goes into
    the compose box under the chat, and the person presses Send."""
    import asyncio

    from fastapi.responses import StreamingResponse

    from vaf.core import composer, composer_lane
    from vaf.core.channel_message_store import get_chat_messages

    cfg = composer_lane.settings()
    if not cfg["enabled"]:
        raise refused(403, answer("composer_off"))
    mode = (body.mode or "draft").strip().lower()
    if mode not in ("draft", "rewrite"):
        raise refused(422, "mode must be draft or rewrite", "bad_request")
    if mode == "rewrite" and not (body.draft or "").strip():
        raise refused(422, "nothing to rewrite", "bad_request")
    cid = (body.chat_id or "").strip()
    if not cid:
        raise refused(400, "chat_id required", "bad_request")

    user_info = request_account(request)
    username = user_info["username"]
    user_scope_id = user_info.get("user_scope_id")
    label = (body.chat_label or "").strip()[:200]

    def _assemble():
        # rewrite works on the person's own text and deliberately reads no chat at all:
        # smallest context, smallest injection surface (the mail route does the same).
        rows = [] if mode == "rewrite" else get_chat_messages(
            username, cid, limit=200, user_scope_id=user_scope_id)
        return composer.build_chat_context(rows, budget_chars=cfg["budget"], chat_label=label)

    ctx = await asyncio.to_thread(_assemble)
    instruction = (body.instruction or "")
    knowledge = ""
    if cfg["memory"]:
        # The chat's own memory namespace is keyed by the session id the bridge builds for
        # this number (one builder, so the key cannot drift); it holds what the agent
        # learned here when it answered before, and is empty for a chat it never answered.
        chat_key = whatsapp_session_id(username, cid, fallback="") or None
        knowledge = await asyncio.to_thread(
            composer_lane.knowledge, user_scope_id, instruction, label,
            caller="whatsapp_composer", chat_key=chat_key)
    turns = [t for t in (body.turns or []) if isinstance(t, dict)]
    messages = composer.build_prompt(
        ctx, mode=mode, instruction=instruction, draft=(body.draft or ""),
        knowledge=knowledge, turns=turns, profile=composer.CHAT)
    temperature = 0.2 if mode == "rewrite" else 0.3
    meta = {"included": ctx.included, "total": ctx.total, "truncated": ctx.truncated,
            "hidden_suspicious": ctx.hidden_suspicious, "dropped": ctx.dropped,
            "own_included": ctx.own_included}

    def _stream(msgs, max_tokens, temp):
        return composer_lane.stream_completion(msgs, max_tokens, temp, lane="whatsapp")

    events = composer_lane.sse_events(messages, meta=meta, max_tokens=cfg["max_tokens"],
                                      temperature=temperature, stream=_stream,
                                      log_name="whatsapp composer")
    return StreamingResponse(events, media_type="text/event-stream", headers={
        "Cache-Control": "no-store", "X-Accel-Buffering": "no"})


def _send_answer(result: str) -> Answer:
    """The coded answer for a send that did not go through. The sentences stay whatsapp_send's
    own, which the agent reads and the outward hold tells apart by their words."""
    from vaf.core.whatsapp_send import NOT_TAKEN, SEND_UNCONFIRMED, failure_text
    if result == SEND_UNCONFIRMED:
        return answer("send_unconfirmed", result)
    if result == failure_text(NOT_TAKEN):
        return answer("send_not_taken", result)
    return answer("send_failed", result, reason=result.removeprefix(failure_text("")))


@router.post("/send")
async def send_whatsapp_message(request: Request, body: SendRequest):
    """Send the person's own message to one chat from their agent's number.

    The person may write to anyone from their own number, as `send_whatsapp(to_phone=...)`
    may; the ingress rules decide who the AGENT answers, not who the owner may write to.
    The message is stored under OWNER_SENDER (`origin="owner"`), so the reply window does
    not open: the contact's answer stays a read-only message for the person, and no agent
    starts talking to someone nobody allowed."""
    import asyncio

    from vaf.core.contacts_store import whatsapp_send_jid
    from vaf.core.whatsapp_send import send_with_confirmation

    cid = (body.chat_id or "").strip()
    text = (body.text or "").strip()
    if not cid:
        raise refused(400, "chat_id required", "bad_request")
    if not text:
        raise refused(400, "text required", "bad_request")
    if len(text) > MESSAGE_LIMIT:
        raise refused(413, answer("message_too_long", "message too long", limit=MESSAGE_LIMIT))
    user_info = request_account(request)
    chat_jid = cid if "@" in cid else whatsapp_send_jid(cid, user_info.get("user_scope_id"))
    if not chat_jid:
        raise refused(400, "chat_id is not a phone number or chat address", "bad_request")
    _require_own_process(user_info)
    result = await asyncio.to_thread(
        send_with_confirmation, user_info["username"], chat_jid, text,
        allow_contact_send=True, origin="owner", user_scope_id=user_info["user_scope_id"])
    if not str(result).startswith("Message sent"):
        raise refused(502, _send_answer(str(result)))
    return {"ok": True, "chat_id": cid}
