# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Resolve which messaging channels (the ones declared in vaf/core/channels.py) are available for
the current user and their preferred channel for proactive messages (main_messenger from
user_identity.json).

Used by the system prompt to inform the agent and by the per-channel send tools.

Also persists and resolves user -> telegram_chat_id for proactive Telegram sends
(messaging_endpoints.json under Platform.data_dir()). The stored Telegram chat of an account
is only ever one of that account's own paired Telegram ids (`telegram_paired_ids`): the
writer refuses anything else and the reader drops anything else it finds. The bridge saves
the chat of every sender it admits, and three of the four kinds it admits are not the owner
(an allowed contact, a relay contact, a stranger the open Front Office answers) while their
entries carry the owner's scope and name; the store is where that is decided, so no bridge
call site has to remember it. The stored WhatsApp chat of an account is only ever one of that
account's own registered numbers: its reader drops anything else (`get_whatsapp_chat_jid`).
"""
import json
import os
import threading
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from vaf.core.config import Config, is_admin_account, is_local_admin_lane  # noqa: F401 (is_local_admin_lane re-exported)
from vaf.core.config import is_local_admin_name, messenger_lane_identity
from vaf.core.outgoing_file import ArrivalUnknown, OutgoingFile, PartlySent
from vaf.core.path_jail import PathEscape, describe_error
from vaf.core.platform import Platform
from vaf.core.channel_secrets import channel_secret, has_channel_secret
from vaf.core.contacts_store import phone_digits_canonical, whatsapp_lid_key, whatsapp_lid_map
# A line of its own: tests/test_whatsapp_send_jid.py pins this exact import.
from vaf.core.contacts_store import whatsapp_send_jid

# ── Channel registry ─────────────────────────────────────────────────────────
# Declared once in vaf/core/channels.py; these names stay importable from here for the
# callers that always read them here. ROUTABLE_CHANNELS are the channels
# send_to_main_messenger dispatches to: exactly the ones with a bridge.
from vaf.core.channels import CHANNEL_SEND_TOOLS, KNOWN_CHANNELS, MAIN_MESSENGERS  # noqa: F401 (re-exported)
from vaf.core.channels import channel_label
from vaf.core.channels import CHAT_CHANNELS as ROUTABLE_CHANNELS  # noqa: F401 (re-exported)


# Reply window: a number the agent wrote to may answer for this long without being a
# contact. `whatsapp_config.reply_window_hours` overrides; 0 switches the window off.
WA_REPLY_WINDOW_HOURS_DEFAULT = 72.0


def reply_window_hours() -> float:
    """Configured reply window in hours (never negative; 0 = off)."""
    wc = Config.get("whatsapp_config") or {}
    raw = wc.get("reply_window_hours", WA_REPLY_WINDOW_HOURS_DEFAULT) if isinstance(wc, dict) else WA_REPLY_WINDOW_HOURS_DEFAULT
    try:
        hours = float(raw)
    except (TypeError, ValueError):
        hours = WA_REPLY_WINDOW_HOURS_DEFAULT
    return max(0.0, hours)


def append_channel_activity(channel: str, entry: Dict[str, Any], keep: int) -> None:
    """Append one entry to a channel's dashboard timeline (`<channel>_config.chat_activity`,
    newest `keep` kept). Never raises: a timeline entry must not cost a message.

    The three bridges each carried this read-modify-write by hand, with two faults between
    them. It ran without the config lock, so an entry written around a disconnect could
    load the block before the disconnect removed it and save it back after, and it turned a
    missing block into an empty dict, so an entry arriving after the disconnect created a
    fresh `{"chat_activity": [...]}` block for a channel that is gone. Held under the lock
    from load to save, and a channel without a block gets no entry.
    """
    key = f"{channel}_config"
    try:
        with Config._locked():
            config = Config.load()
            block = config.get(key)
            if not isinstance(block, dict):
                return
            activity = list(block.get("chat_activity") or [])
            activity.append(entry)
            config[key] = {**block, "chat_activity": activity[-keep:]}
            Config.save(config)
    except Exception:
        pass


def whatsapp_inbound_to_agent() -> bool:
    """Does an accepted WhatsApp message reach the agent at all? `whatsapp_config.inbound_to_agent`,
    on unless it says False: the bridge stops EVERY sender before the policy when it is off, the
    owner included, and the account stays a place the agent can send to. Measured before this
    existed: five readers spelled the same isinstance-and-default line by hand (the bridge gate,
    two dashboard payloads, the inbox compose rule, the learning counter), and the Front Office
    switch read none of them."""
    wc = Config.get("whatsapp_config") or {}
    return not (isinstance(wc, dict) and wc.get("inbound_to_agent", True) is False)


def single_telegram_owner() -> Optional[Tuple[Optional[str], str]]:
    """(scope, username) when exactly ONE account is paired on Telegram, else None.

    The Telegram bot is shared by every account on the install, so a sender who is nobody's
    paired endpoint cannot be attributed to an owner when there are several: whose contact
    would they be, whose memory would the turn read? A WhatsApp number belongs to one account
    and the Discord lane is the local admin's, so neither needs this.
    """
    tc = Config.get("telegram_config") or {}
    # Both lists: a relay entry belongs to an account too (it says whose relay the person
    # is), so a whitelist owner plus another account's relay is two accounts on one bot, and
    # a stranger cannot be attributed. The same account on both lists is still one owner.
    entries = ((tc.get("whitelist") or []) + (tc.get("relay_whitelist") or [])) if isinstance(tc, dict) else []
    # An entry without a Telegram id is a half-filled row, not a pairing (the security check
    # counts paired users the same way): it must neither stand in as the one owner nor make a
    # single-owner bot look like two.
    owners = {(str(e.get("user_scope_id") or ""), str(e.get("vaf_username") or "admin").strip())
              for e in entries
              if isinstance(e, dict) and str(e.get("telegram_user_id") or "").strip()}
    if len(owners) != 1:
        return None
    scope, uname = next(iter(owners))
    return (scope or None, uname)


def front_office_open(channel: str, raw_policy: Any = None) -> bool:
    """Does this channel's Inbound really answer somebody nobody has decided about?

    The policy flag is the switch; this is the switch AND whatever else that channel needs to
    act on it. Today that is Telegram's single owner (above) and WhatsApp's forwarding switch
    (`whatsapp_inbound_to_agent`): with it off the bridge enqueues nothing for anybody, so an
    open policy answers nobody there. The distinction matters because two different answers to
    one question is how a row ends up claiming the agent answers in a chat the bridge refuses:
    the bridges, the inbox rows and the channel windows all ask here.
    """
    from vaf.core.channel_ingress_policy import resolve_channel_policy
    name = str(channel or "").strip().lower()
    try:
        if not resolve_channel_policy(name, raw_policy if raw_policy is not None
                                      else Config.get("channel_ingress_policy"))["open_to_new_senders"]:
            return False
    except Exception:
        return False
    if name == "telegram":
        return single_telegram_owner() is not None
    if name == "whatsapp":
        return whatsapp_inbound_to_agent()
    return True


def front_office_doors(raw_policy: Any = None) -> Dict[str, bool]:
    """Every Front Office channel's real answer to "does Inbound answer a stranger here", in
    one dict. A surface that asks per contact would otherwise ask per contact AND per channel,
    and each ask rebuilds the Telegram owner set; the answer is the same for the whole listing.
    """
    from vaf.core.channel_ingress_policy import FRONT_OFFICE_CHANNELS
    return {ch: front_office_open(ch, raw_policy) for ch in FRONT_OFFICE_CHANNELS}


def _channel_entries(channel: str, *keys: str) -> List[Dict[str, Any]]:
    """The object entries of these lists of a channel's config block, in order. A block or a
    list of another shape (a config edited by hand) counts as empty: one such value used to
    raise in every reader, so no message was answered and no settings page opened."""
    block = Config.get(f"{channel}_config") or {}
    out: List[Dict[str, Any]] = []
    if isinstance(block, dict):
        for key in keys:
            entries = block.get(key)
            if isinstance(entries, list):
                out.extend(e for e in entries if isinstance(e, dict))
    return out


def whatsapp_owner_entries() -> List[Dict[str, Any]]:
    """The registered main-user numbers (`whatsapp_config.whitelist`) that carry a number, in
    order, with number and name as text. The one reader of that list for everybody who only
    reads it: the bridge, the routes, the security page, the thinking lane and this module.
    The writers keep the list as it is (`channel_pairing._whatsapp_whitelist`), and
    `config.config_for_user` has a safe read of its own, because config.py cannot import this
    module. tests/test_whatsapp_owner_entries.py refuses another reader."""
    out: List[Dict[str, Any]] = []
    for entry in _channel_entries("whatsapp", "whitelist"):
        phone, name = entry.get("phone_number"), entry.get("vaf_username")
        if isinstance(phone, bool) or not isinstance(phone, (str, int)) or not str(phone).strip():
            continue
        entry = {**entry, "phone_number": str(phone).strip()}
        if name is not None:
            entry["vaf_username"] = str(name)
        out.append(entry)
    return out


def entry_belongs_to(entry: Dict[str, Any], username: Optional[str], user_scope_id: Optional[Any]) -> bool:
    """Whether a whitelist entry is this account's. An entry with a scope is that scope's and
    nobody else's; the name decides only for an entry without one. A name is given again after
    its account was deleted, and an entry matched by its name made the number of the deleted
    account the owner of the new one."""
    scope = str(entry.get("user_scope_id") or "").strip()
    if scope:
        return scope == str(user_scope_id or "").strip()
    name = str(username or "").strip()
    return bool(name) and str(entry.get("vaf_username") or "").strip() == name


def _entry_is_mine(entry: Dict[str, Any], username: Optional[str], user_scope_id: Optional[str]) -> bool:
    """Whether a whitelist entry counts as this identity's in the inbox: the local admin sees
    every entry, everybody else their own (`entry_belongs_to`)."""
    from vaf.core.contacts_store import is_local_admin_caller
    return is_local_admin_caller(username, user_scope_id) or entry_belongs_to(entry, username, user_scope_id)


def owner_endpoints(channel: str, username: Optional[str], user_scope_id: Optional[str], *,
                    relay: bool = False) -> set:
    """The store keys of the endpoints that are THIS person's own on a channel: their
    registered WhatsApp numbers (E.164 with one leading plus), their Telegram user ids (the
    relay whitelist with `relay=True`), the Discord admin id. What the inbox calls the
    `owner` lane, read from the same whitelists the bridges pair against."""
    out: set = set()
    channel = (channel or "").strip().lower()
    if channel == "whatsapp":
        for e in whatsapp_owner_entries():
            if not _entry_is_mine(e, username, user_scope_id):
                continue
            phone = e["phone_number"]
            # The key the store files the chat under (canonical digits behind one plus),
            # so a formatted, 00-prefixed or trunk-zero whitelist number still matches.
            from vaf.core.contacts_store import whatsapp_store_key
            key = whatsapp_store_key(phone)
            out.add(key or (phone if phone.startswith("+") else f"+{phone}"))
    elif channel == "telegram":
        for e in _channel_entries("telegram", "relay_whitelist" if relay else "whitelist"):
            if not _entry_is_mine(e, username, user_scope_id):
                continue
            tid = str(e.get("telegram_user_id") or "").strip()
            if tid:
                out.add(tid)
    elif channel == "discord":
        dc = Config.get("discord_config") or {}
        admin_id = str((dc.get("admin_user_id") if isinstance(dc, dict) else "") or "").strip()
        if admin_id:
            out.add(admin_id)
    elif channel == "veyllo_app" and user_scope_id:
        # The account's one app chat, filed under its chat key, once a device is paired.
        try:
            from vaf.core.app_link import devices as app_devices
            if app_devices.for_scope(user_scope_id):
                out.add(app_devices.chat_key(user_scope_id))
        except Exception:
            pass
    return out


def whatsapp_session_id(username: Optional[str], endpoint: str, *, fallback: str = "self") -> str:
    """The session, and therefore the memory namespace, of one WhatsApp chat:
    `whatsapp_<user>_<digits>`. The recipe was hand-rolled at eight sites, and a drifted
    copy means the Composer or the thinking lane looks for a chat under a name the bridge
    never wrote, with no error. `endpoint` is anything that names the other side: an E.164
    display (+49 170...), a JID (49170...:7@s.whatsapp.net), an unresolved @lid, or bare
    digits; the digits before "@" and ":" are the key. `fallback` stands in when there are
    none ("self" for the owner's own chat, "unknown" for an unresolved sender); with an
    empty fallback the result is "" instead, for callers that must not name a session.

    The machine owner's chats from under an earlier name go on under the id they have."""
    local = (endpoint or "").split("@", 1)[0].split(":", 1)[0]
    digits = "".join(c for c in local if c.isdigit())
    key = digits or (fallback or "")
    if not key:
        return ""
    uname = (username or "admin").strip() or "admin"
    from vaf.core.config import former_owner_names, get_local_admin_username

    def spelled(uname: str) -> str:
        return f"whatsapp_{uname}_{key}"
    if uname != get_local_admin_username():
        return spelled(uname)
    from vaf.core.session import chat_goes_on_in
    return chat_goes_on_in(spelled(uname), [spelled(name) for name in former_owner_names()])


_ENDPOINTS_LOCK = threading.Lock()
_ENDPOINTS_FILE = None


def _endpoints_path() -> Path:
    global _ENDPOINTS_FILE
    if _ENDPOINTS_FILE is None:
        _ENDPOINTS_FILE = Platform.data_dir() / "messaging_endpoints.json"
    return _ENDPOINTS_FILE


def _load_endpoints() -> Dict[str, Any]:
    path = _endpoints_path()
    if not path.exists():
        return {"by_scope": {}, "by_username": {}, "whatsapp_by_scope": {}, "whatsapp_by_username": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {
            "by_scope": data.get("by_scope") or {},
            "by_username": data.get("by_username") or {},
            "whatsapp_by_scope": data.get("whatsapp_by_scope") or {},
            "whatsapp_by_username": data.get("whatsapp_by_username") or {},
        }
    except Exception:
        return {"by_scope": {}, "by_username": {}, "whatsapp_by_scope": {}, "whatsapp_by_username": {}}


def _save_endpoints(data: Dict[str, Any]) -> None:
    path = _endpoints_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def forget_endpoints(scope_ends: Callable[[str], bool], name_ends: Callable[[str], bool]) -> None:
    """Drop the stored chats of an account that ends (`vaf.core.account_end`): every entry
    whose scope or name the two functions answer True for. Reads the file strictly:
    `_load_endpoints` answers a file it cannot read with an empty one, and saving that would
    drop everybody's."""
    with _ENDPOINTS_LOCK:
        path = _endpoints_path()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        if not isinstance(data, dict):
            raise ValueError("the stored chat addresses are not readable")
        changed = False
        for block, ends in (("by_scope", scope_ends), ("whatsapp_by_scope", scope_ends),
                            ("by_username", name_ends), ("whatsapp_by_username", name_ends)):
            rows = data.get(block)
            if isinstance(rows, dict) and any(ends(k) for k in rows):
                data[block] = {k: v for k, v in rows.items() if not ends(k)}
                changed = True
        if changed:
            _save_endpoints(data)


def save_telegram_chat_id(
    user_scope_id: Optional[Any],
    username: Optional[str],
    chat_id: str,
) -> bool:
    """Remember the chat this account last wrote from on Telegram, when it is one of the
    account's own paired Telegram ids (`telegram_paired_ids`); anything else is not written,
    and the answer is False.

    In a private chat the chat id is the sender's user id, so the owner's own chat is always
    one of their paired ids. An allowed contact, a relay contact, a sender the open Front
    Office answers, a group chat (a negative id) or another account's pairing never is. The
    Telegram bridge calls this for every sender it admits, and every one of those entries
    carries the OWNER's scope and name: written unchecked, one message from a contact made
    the contact the place VAF reaches the owner (the owner's reminders, automation results,
    background questions and the Front Office notes about other contacts). With two paired
    ids, the one the account last wrote from is kept.

    The name key written is the one the account is paired under, never the caller's: a
    background lane that has the scope but no username passes "admin" or the local admin's
    name, and writing under it would file this account's chat under somebody else's name.
    """
    cid = str(chat_id or "").strip()
    if not cid:
        return False
    name = next((n for tid, n in _telegram_paired_entries(user_scope_id, username) if tid == cid), None)
    if name is None:
        return False
    with _ENDPOINTS_LOCK:
        data = _load_endpoints()
        if user_scope_id is not None:
            data["by_scope"][str(user_scope_id)] = cid
        # One key per name: a variant in other letter case would otherwise keep an older chat
        # that a lookup under that spelling finds first.
        for key in [k for k in data["by_username"] if k != name and str(k).strip().lower() == name.lower()]:
            del data["by_username"][key]
        data["by_username"][name] = cid
        _save_endpoints(data)
    return True


def _telegram_entry_name(entry: Dict[str, Any]) -> str:
    """The VAF username a Telegram whitelist or relay entry is filed under ("admin" when empty)."""
    return (entry.get("vaf_username") or "").strip() or "admin"


def _local_admin_scope() -> str:
    # Imported per call: tests stand in for the local admin by patching the config module.
    from vaf.core.config import get_local_admin_scope_id
    return get_local_admin_scope_id()


def _lane_owner_scope(value: Any, admin_scope: str) -> str:
    """Whose a whitelist entry or a lane is: its scope, and the local admin's when it
    carries none. That is how the bot's own lane switch reads a missing scope
    (`config.is_local_admin_lane`): the Discord bridge queues the local admin's turns with
    no scope and the name "admin", and the Telegram bridge admits an entry without a scope
    on the local admin's lane. The name never decides: a lane without a username passes
    "admin" or the local admin's name, an ordinary account may be named "admin" when the
    owner registered as somebody else, and deciding by name handed one account's pairing
    to another. WhatsApp reads the lane of an endpoint lookup the same way; its whitelist
    entries carry a name rule of their own (`_whatsapp_registered_entries`)."""
    scope = str(value).strip() if value is not None else ""
    return scope or admin_scope


def _telegram_paired_entries(
    user_scope_id: Optional[Any],
    username: Optional[str],
) -> List[Tuple[str, str]]:
    """(Telegram id, the name the entry is filed under) of every whitelist entry that belongs
    to this account by scope (`_lane_owner_scope`), in whitelist order, each id once. An
    entry without an id is skipped, not the end of the search. `username` does not decide."""
    admin_scope = _local_admin_scope()
    scope = _lane_owner_scope(user_scope_id, admin_scope)
    out: List[Tuple[str, str]] = []
    for entry in _channel_entries("telegram", "whitelist"):
        if _lane_owner_scope(entry.get("user_scope_id"), admin_scope) != scope:
            continue
        tid = str(entry.get("telegram_user_id") or "").strip()
        if tid and all(tid != seen for seen, _ in out):
            out.append((tid, _telegram_entry_name(entry)))
    return out


def telegram_paired_ids(
    user_scope_id: Optional[Any],
    username: Optional[str],
) -> List[str]:
    """Every Telegram user id this account paired as its own (`telegram_config.whitelist`),
    in whitelist order. Never a relay contact and never a contact: those are other people
    the account lets in, not where it is reached. Belonging is decided by scope alone, a
    missing one on the entry or the lane read as the local admin's (`_lane_owner_scope`);
    the username is accepted for the callers' convenience and never decides.

    Deliberately not `owner_endpoints`: that one gives the local admin every entry on the
    bot (the inbox's owner lane), and another account's pairing is not the admin's chat."""
    return [tid for tid, _ in _telegram_paired_entries(user_scope_id, username)]


def get_telegram_chat_id_from_whitelist(
    user_scope_id: Optional[Any],
    username: Optional[str],
) -> Optional[str]:
    """The first Telegram id this account paired (`telegram_paired_ids`), or None. In a
    private chat the chat id equals the user id, so this is the account's own chat."""
    ids = telegram_paired_ids(user_scope_id, username)
    return ids[0] if ids else None


def _telegram_account_names(
    user_scope_id: Optional[Any],
    username: Optional[str],
) -> Tuple[str, set]:
    """(the account's name, every `by_username` key that is this account's, lowercased).

    The account is the lane's scope, a missing one read as the local admin's
    (`_lane_owner_scope`, the same rule as its pairing). Its names are the ones its
    whitelist and relay entries are filed under, plus the name asked with unless somebody
    else holds it: an entry of another scope (an entry without one is the local admin's),
    and for any account but the local admin the local admin's name and "admin" (what a lane
    without a name is read as), which are the admin's keys even after the admin's own
    pairing was removed. A background lane of account B that has no username passes exactly
    those names, and the store keeps the admin's chat under them: reading one as B's would
    discard the admin's chat and record it under B's name. The reverse holds too: the local
    admin's lane leaves alone the key of an ordinary account named "admin"."""
    uname = (username or "").strip() or "admin"
    admin_scope = _local_admin_scope()
    scope = _lane_owner_scope(user_scope_id, admin_scope)
    entries = _channel_entries("telegram", "whitelist", "relay_whitelist")
    own = [_telegram_entry_name(e) for e in entries
           if _lane_owner_scope(e.get("user_scope_id"), admin_scope) == scope]
    taken = {_telegram_entry_name(e).lower() for e in entries
             if _lane_owner_scope(e.get("user_scope_id"), admin_scope) != scope}
    if scope != admin_scope:
        from vaf.core.config import get_local_admin_username  # per call, as above
        taken |= {get_local_admin_username().lower(), "admin"}
    names = {n.lower() for n in own}
    if uname.lower() not in taken:
        names.add(uname.lower())
    return (own[0] if own else uname), names


def _report_owner_endpoint_reset(channel: str, account: str, discarded: str, detail: str) -> None:
    """One `owner_endpoint_reset` security event for a stored chat on `channel` that was not
    the account's own; `detail` says whose it was and what the account is reached on now.
    The one writer of the event for every messenger store that repairs on read. Never raises."""
    try:
        from vaf.core.security_events import log_security_event
        log_security_event("owner_endpoint_reset", channel=channel, username=account,
                           path=discarded, detail=detail)
    except Exception:
        pass


def _contact_named(channel: str, endpoint: str, account: str, user_scope_id: Optional[Any]) -> str:
    """"contact <name>" when a discarded chat is one of the account's contacts, else "": what a
    reset's `detail` calls it. Never raises."""
    try:
        from vaf.core.contacts_store import find_contact_by_channel
        rec = find_contact_by_channel(channel, endpoint, account,
                                      str(user_scope_id) if user_scope_id is not None else None)
        name = str((rec or {}).get("name") or "").strip()
        return f"contact {name}" if name else ""
    except Exception:
        return ""


def _telegram_reset_detail(user_scope_id: Optional[Any], account: str, discarded: str,
                           has_paired: bool) -> str:
    """The `detail` of a Telegram reset: whose the discarded chat is, and whether the account
    still has a paired chat. Never raises."""
    what = _contact_named("telegram", discarded, account, user_scope_id) or "not a paired Telegram of this account"
    outcome = "reset to the paired chat" if has_paired else "no paired chat"
    return f"{what}; {outcome}"


def get_telegram_chat_id(
    user_scope_id: Optional[Any],
    username: Optional[str],
) -> Optional[str]:
    """Where VAF may reach this user on Telegram: their chat, while their Telegram lane is on
    (`channel_enabled_for_scope`). The delivery lanes ask here - `send_telegram`,
    `send_to_user` - so an account that switched Telegram off is not written to there, where
    the bot would not answer its reply. `telegram_chat_id_of` is the same chat without the
    switch, for the readers ("which chat is theirs")."""
    if not channel_enabled_for_scope("telegram", user_scope_id):
        return None
    return telegram_chat_id_of(user_scope_id, username)


def telegram_chat_id_of(
    user_scope_id: Optional[Any],
    username: Optional[str],
) -> Optional[str]:
    """The Telegram chat this account is reached on, switched on or not: the stored chat (the
    one it last wrote from) while that is one of its own paired ids, else the first paired id,
    else None.

    A stored chat that is not a paired id of the account is never returned. It is removed from
    the account's keys before anything is sent and recorded once as the security event
    `owner_endpoint_reset`. Until the writer checked, the bridge stored the chat of every
    sender it admitted under the owner's scope and name, so an install that ran a released
    version can hold a contact's chat here; every delivery lane asks here first, which makes
    this the repair as well, with no migration step to forget.
    """
    uname = (username or "").strip() or "admin"
    scope_key = str(user_scope_id) if user_scope_id is not None else None
    paired = telegram_paired_ids(user_scope_id, username)
    account, names = _telegram_account_names(user_scope_id, username)
    found: Optional[str] = None
    discarded: List[str] = []
    with _ENDPOINTS_LOCK:
        data = _load_endpoints()
        by_scope, by_username = data["by_scope"], data["by_username"]
        # The name asked with first, then its other spellings: the order the lookup always had.
        keys = sorted((k for k in by_username if str(k).strip().lower() in names), key=lambda k: k != uname)
        stored = ([by_scope.get(scope_key)] if scope_key is not None else []) + [by_username.get(k) for k in keys]
        for value in stored:
            cid = str(value or "").strip()
            if not cid:
                continue
            if cid in paired:
                found = found or cid
            elif cid not in discarded:
                discarded.append(cid)
        if discarded:
            if scope_key is not None and str(by_scope.get(scope_key) or "").strip() in discarded:
                del by_scope[scope_key]
            for key in keys:
                if str(by_username.get(key) or "").strip() in discarded:
                    del by_username[key]
            _save_endpoints(data)
    for cid in discarded:
        _report_owner_endpoint_reset("telegram", account, cid,
                                     _telegram_reset_detail(user_scope_id, account, cid, bool(paired)))
    if found:
        return found
    if paired:
        save_telegram_chat_id(user_scope_id, username, paired[0])
        return paired[0]
    return None


def save_whatsapp_chat_jid(
    user_scope_id: Optional[Any],
    username: Optional[str],
    chat_jid: str,
) -> None:
    """Persist WhatsApp chat JID for this user. Called from WhatsApp bridge when a message is received.

    Named boundary: unlike `save_telegram_chat_id`, this writer does not check the JID
    against the account's registered numbers; the reader does (`get_whatsapp_chat_jid`). Its
    one caller saves only for `explicit_allow`, the owner's registered number
    (whatsapp_bridge.py, guarded by tests/test_whatsapp_outbound_model.py), and stores the
    LID-to-number pair before it calls here, so the reader recognises an owner who writes from
    an @lid JID from the first message on. Re-measure if a second writer appears.
    """
    if not chat_jid:
        return
    with _ENDPOINTS_LOCK:
        data = _load_endpoints()
        if user_scope_id is not None:
            data["whatsapp_by_scope"][str(user_scope_id)] = chat_jid
        # The same rule as the reader: the name defaults to "admin" only for a caller without
        # any scope. A scoped caller without a name wrote the "admin" key (measured: a
        # non-admin's own number landed under the admin's name, which the legacy lookup then
        # returned for the admin).
        uname = (username or "").strip() or ("admin" if user_scope_id is None else "")
        if uname:
            data["whatsapp_by_username"][uname] = chat_jid
        _save_endpoints(data)


def get_whatsapp_chat_jid_from_whitelist(
    user_scope_id: Optional[Any],
    username: Optional[str],
) -> Optional[str]:
    """
    Resolve WhatsApp JID from the whitelist (phone_number in E.164 maps to user).
    For proactive sends we need the user's WhatsApp JID - typically obtained when they first message us.
    Returns JID string if whitelist has phone_number for this user (we construct JID from it), or None.
    Note: We prefer persisted endpoints from actual message; this is fallback when user hasn't messaged yet.

    With a scope, ONLY an entry of that scope counts. The name was a second key here, read in
    the same pass, and a nameless caller's name defaulted to "admin": measured, a non-admin's
    nameless notification resolved the admin's registered number (the admin's entry came
    first), which `get_whatsapp_chat_jid` then saved as the non-admin's own endpoint. The name
    is the key only for a caller without a scope (the legacy single-user lane).

    Named boundary: an entry without a scope is never the fallback of a scoped lane, the local
    admin's included, although `_whatsapp_registered_entries` counts one filed under an admin
    name as the admin's own (never foreign to the admin). The lane without a scope is read
    under the admin's scope (`messenger_lane_identity`), so such an entry is found by no lane.
    It is written by hand, or by a settings save of a version that stored the Connections
    page's copy of a number it had just added (`{phone_number, vaf_username: null}`), and the
    lookups before this one did not find that copy either. Matched as the admin's, first in
    whitelist order, it took the place of the admin's own scoped entry, whatever number it
    held. The repair depends on the number: if it is the admin's own, edit the entry so it
    carries the admin's scope; otherwise remove it, since under the admin's scope the
    fallback by scope would pick it, first in whitelist order, and send the admin's notes to
    that number. Registering the number again on the Connections page is not enough: it
    writes or updates only the registering account's own entry by scope and leaves the old
    one in place.
    """
    scope_str = str(user_scope_id).strip() if user_scope_id is not None else ""
    vaf_username = (username or "").strip() or "admin"
    for entry in whatsapp_owner_entries():
        if scope_str:
            matches = str(entry.get("user_scope_id") or "").strip() == scope_str
        else:
            matches = entry.get("vaf_username") == vaf_username
        if matches:
            return whatsapp_send_jid(entry["phone_number"], scope_str or None) or None
    return None


def _whatsapp_registered_entries() -> List[Tuple[str, Optional[str], str]]:
    """(canonical number, owning scope or None, name) of every `whatsapp_config.whitelist`
    entry, in whitelist order; the number is "" for an entry without a usable one.

    The owning scope is the entry's scope. An entry without one is the local admin's when its
    name is one `is_local_admin_name` holds (empty, "admin" or the local admin's name; the
    reading `is_local_admin_lane` gives a missing scope), and nobody's otherwise
    ("unattributed", None): it belongs to its name (`entry_belongs_to`), which the reader below
    compares with the lane's name. The admin's name is read once per call: the predicate per
    entry would load the config file once per entry.

    Deliberately not `owner_endpoints`: that one gives the local admin every entry (the
    inbox's owner lane), so another account's number would never be foreign to the admin."""
    entries = _channel_entries("whatsapp", "whitelist")
    if not entries:
        return []
    admin_scope = _local_admin_scope()
    from vaf.core.config import get_local_admin_username  # per call, as `_local_admin_scope`
    admin_name = get_local_admin_username()
    out: List[Tuple[str, Optional[str], str]] = []
    for entry in entries:
        name = str(entry.get("vaf_username") or "").strip()
        scope = str(entry.get("user_scope_id") or "").strip()
        if not scope and is_local_admin_name(name, admin_name):
            scope = admin_scope
        out.append((phone_digits_canonical(str(entry.get("phone_number") or "")), scope or None, name))
    return out


def _whatsapp_name_is_lanes(name: str, lane: str, entries: List[Tuple[str, Optional[str], str]],
                            admin_scope: str) -> bool:
    """Whether the `whatsapp_by_username` key `name` is this lane's own to read: an entry of
    the lane is filed under it, or nobody else holds it (an entry of another scope filed under
    it, and for every lane but the local admin's the local admin's name and "admin"). The same
    rule as Telegram's `_telegram_account_names`: a background lane passes the local admin's
    name when it has none of its own (`thinking_mode` reads `_current_username or` the local
    admin's), and the store keeps the admin's chat under it, which that lane must neither take
    nor clear.

    The local admin's lanes read the admin's own name here, never the literal "admin" unless
    the admin is named so: a lane without a scope arrives converted (`messenger_lane_identity`).
    When they read "admin" as an alias, the admin's entry filed under "admin" (or without a
    name) made that key the admin's while an ordinary account named "admin" owned it too, and
    the two lanes reset each other's saved chat on every read (measured: 12 security events in
    10 alternations before, 0 after).

    Named boundary, what remains: two accounts filed under ONE name. That is an ordinary
    account literally named "admin" (possible only while the local admin has another name), or
    two entries of different scopes given the same name by an admin's hand. That account's
    lane reads its own name key, as Telegram's `_telegram_account_names` does, and older
    versions also wrote the local admin's scopeless chats under "admin": that lane drops such a
    value, since it is no number of its own. The store cannot tell two accounts under one name
    apart, so the fix belongs with the name rules of the whitelist, not with this reader."""
    low = name.strip().lower()
    filed = [(scope, (n or "admin").lower()) for _, scope, n in entries]
    if any(scope == lane and n == low for scope, n in filed):
        return True
    if any(scope is not None and scope != lane and n == low for scope, n in filed):
        return False
    if lane != admin_scope:
        return not is_local_admin_name(low)
    return True


def _whatsapp_jid_number(jid: Any, lid_map: Optional[Dict[str, Any]]) -> str:
    """The canonical number a stored JID is: its own digits, or for a LID in any spelling
    (`whatsapp_lid_key`) the number `lid_map` binds it to; "" for a group, an unmapped LID or
    garbage."""
    value = str(jid or "").strip()
    lid = whatsapp_lid_key(value)
    if not lid:
        return phone_digits_canonical(value)
    bound = (lid_map or {}).get(value)
    if bound is None:
        bound = (lid_map or {}).get(lid)
    # A number is a string (an int from a hand edit reads the same), as `_lid_keys_for_digits`.
    if isinstance(bound, bool) or not isinstance(bound, (str, int)):
        return ""
    return phone_digits_canonical(str(bound))


def get_whatsapp_chat_jid(
    user_scope_id: Optional[Any],
    username: Optional[str],
) -> Optional[str]:
    """The WhatsApp chat this account is reached on: the stored chat (the one it last wrote
    from) while that is one of its own registered numbers, else its registered number, else
    None.

    A stored chat that is anything else is never returned: another account's number, a contact,
    a number nobody registered, a group, or a LID the lane's map does not bind to one of its
    numbers. It is removed from the keys this lookup reads (the scope key and the lane's own
    name key, both on every read) before anything is sent, and recorded once as the security
    event `owner_endpoint_reset`: the same rule and the same repair as `telegram_chat_id_of`,
    with no migration step to forget, because every delivery lane asks here first. Until
    v0.1.0a28 the bridge stored every accepted sender here, so an install that ran it can hold
    a contact's chat.

    The lane's own numbers are the entries filed under its scope (`_whatsapp_registered_entries`;
    one without a scope is the local admin's under the admin's name) and the entries without a
    scope filed under its name (`entry_belongs_to`), the ones the bridge answers as the owner.
    A LID's number comes from the lane's own map (`contacts_store.whatsapp_lid_map`). A name key
    another account holds (`_whatsapp_name_is_lanes`) is not read, never deleted, and the
    fallback is then saved under the scope only. The fallback is found by scope only.

    Whose lane the lookup is comes first (`config.messenger_lane_identity`): a caller without a
    scope under an admin name is the local admin's lane under the admin's own scope and name, so
    it reads `whatsapp_by_scope[<admin scope>]` and the admin's own name key, and never shares
    the key of an ordinary account named "admin". A caller without a scope that names anybody
    else gets None and the store is not touched. Pinned by
    tests/test_whatsapp_owner_endpoint_repair.py and tests/test_whatsapp_scopeless_lane.py.

    Named boundaries:
    - An account without a registered number has no endpoint here, so its notes go to the web
      UI. That includes the self-chat of the linked phone, which an earlier model used as the
      owner's chat: the linked number is the agent's and cannot be registered, so whoever read
      notes there registers the number they chat from once.
    - An entry filed under a lane's scope is that lane's number. A number an admin registers
      for another account is filed under that account's scope (the route resolves the name,
      `channel_pairing.pair_whatsapp_number` changes only that scope's entry). Older versions
      filed it under the admin's own scope, where every lane of the local admin delivered to
      it; those entries are moved to the account they were registered for each time the
      bridge starts (`channel_pairing.refile_whatsapp_owner_numbers`), after which the
      admin's saved chat holding that number is reset here once. Not moved, and
      still read by scope: an entry under a non-admin's scope with another account's name,
      one under the scope of an account that is no longer an admin, and one under the
      ambiguous name "admin" (see the refile's boundaries).
    - The registered-number helpers stay private: this is the one reader of "whose number is
      this"; a second reader is the measurement that would earn a public primitive.
    - Cost: one canonicalisation per whitelist entry, plus one LID-map copy when any number is
      registered. Linear: measured about 1.8 ms per read at 1,000 entries and
      LIDs, 19 ms at 10,000 and 200 ms at 100,000. Only an admin adds whitelist entries beyond
      an account's own one, so no account can grow it for another. One read of the account
      directory more only where an entry without a scope exists and the caller gave no name of
      its own.
    """
    # Whose lane this is, decided once (`messenger_lane_identity`): a lane without a scope is
    # the local admin's under the admin's own scope and name, and one naming anybody else is
    # refused before the store is touched. Every lane read below therefore has a scope.
    ident = messenger_lane_identity(user_scope_id, username)
    if ident is None:
        return None
    user_scope_id, username = ident
    from vaf.core.config import resolve_caller_username
    scope_key = str(user_scope_id)
    uname = (username or "").strip()
    # Config is read before the store lock is taken, never under it.
    admin_scope = _local_admin_scope()
    lane = _lane_owner_scope(user_scope_id, admin_scope)
    entries = _whatsapp_registered_entries()
    name_is_lanes = bool(uname) and _whatsapp_name_is_lanes(uname, lane, entries, admin_scope)
    lane_name = uname if name_is_lanes else ""
    if not lane_name and any(scope is None for _, scope, _ in entries):
        # A background lane without a name of its own must still know the numbers filed under
        # its account's name, or its read would drop the chat the bridge just stored.
        lane_name = resolve_caller_username(None, scope_key, allow_lookup=True)
    own = {num for num, scope, name in entries
           if num and (scope == lane or (scope is None and name == lane_name))}
    foreign: Dict[str, str] = {}
    for num, scope, name in entries:
        if num and scope is not None and scope != lane:
            foreign.setdefault(num, name)
    lid_map = whatsapp_lid_map(lane) if entries else None
    found: Optional[str] = None
    dropped: List[Tuple[str, str]] = []
    with _ENDPOINTS_LOCK:
        data = _load_endpoints()
        consulted = [("whatsapp_by_scope", scope_key)] \
            + ([("whatsapp_by_username", uname)] if name_is_lanes else [])
        changed = False
        for block, key in consulted:
            jid = data[block].get(key)
            if not jid:
                continue
            number = _whatsapp_jid_number(jid, lid_map)
            if number in own:
                found = found or jid
                continue
            del data[block][key]
            changed = True
            if all(jid != seen for seen, _ in dropped):
                dropped.append((jid, number))
        if changed:
            _save_endpoints(data)
    # By scope only: an entry of the lane's own scope, whose number is in `own`.
    own_jid = None if found else get_whatsapp_chat_jid_from_whitelist(user_scope_id, username)
    if dropped:
        account = resolve_caller_username(username, scope_key)
        # What the account is reached on now: the other stored chat this read kept, else the
        # registered number it falls back to.
        outcome = ("kept its other saved chat" if found
                   else "reset to the registered number" if own_jid else "no registered number")
        for jid, number in dropped:
            if number in foreign:
                whose = foreign[number]
                what = f"registered number of account {whose}" if whose else "registered number of another account"
            else:
                what = (_contact_named("whatsapp", f"+{number}", account, scope_key) if number else "") \
                    or "not a registered number of this account"
            _report_owner_endpoint_reset("whatsapp", account, str(jid), f"{what}; {outcome}")
    if found:
        return found
    if own_jid:
        # Never under a name another account holds: a lane that passed the local admin's
        # name would otherwise overwrite the admin's key with its own number.
        save_whatsapp_chat_jid(user_scope_id, username if name_is_lanes else None, own_jid)
    return own_jid


def get_discord_user_id(
    user_scope_id: Optional[Any],
    username: Optional[str],
) -> Optional[str]:
    """
    The Discord user id this identity is reached on, or None. The Discord lane is the local
    admin's: the bot answers the one Discord account that verified it, and that account is
    the machine owner's. Every other identity gets None, and every Discord lane asks here:
    `send_to_user` with Discord as main messenger, `send_discord`, `read_discord_chat`'s
    default chat and the availability list. It used to return the admin's id for anybody,
    so another account's agent sent its messages to the admin's Discord and read the
    admin's Discord conversation. A caller without a scope is the admin only under one of the
    admin's names (`messenger_lane_identity`).
    """
    if messenger_lane_identity(user_scope_id, username) is None:
        return None
    if not channel_enabled_for_scope("discord", user_scope_id):
        return None
    discord_config = Config.get("discord_config") or {}
    if not isinstance(discord_config, dict) or not discord_config.get("verified"):
        return None
    return (discord_config.get("admin_user_id") or "").strip() or None


def channel_enabled_for_scope(channel: str, user_scope_id: Optional[Any], *,
                              admin: Optional[bool] = None) -> bool:
    """Whether one account's lane on a messenger is switched on: the one rule every place
    that acts on the switch asks (the bridges, the delivery lanes, the availability check
    below, the API routes and the Front Office). What the switch is depends on whose lane
    the channel is (`channels.Channel.accounts`):

    - the local admin (`config.is_local_admin_lane`) owns the global `<channel>_config.enabled`;
    - "each" (WhatsApp): everybody else has a switch of their own under
      `connection_enabled_by_scope[<scope>][<channel>]`, off until they turn it on;
    - "shared" (Telegram): nobody's lane is on while the BOT is off; an admin account rides
      the bot, and every other account needs its own switch on as well. It used to be the
      switch shown and stored while the bot answered every paired account regardless, and
      a check by scope alone would have cut a second admin off, whose saves write the bot's
      switch and never one of their own;
    - "owner" (Discord): nobody but the local admin has a lane.

    `admin` is the caller's admin answer when the caller already has it (a request, whose
    role was authenticated); without it the account directory is asked
    (`config.is_admin_account`), and only when nothing cheaper decided.
    """
    from vaf.core.channels import CHANNEL_ACCOUNTS
    name = str(channel or "").strip().lower()
    block = Config.get(f"{name}_config") or {}
    bot_on = bool(isinstance(block, dict) and block.get("enabled", False))
    if is_local_admin_lane(user_scope_id):
        return bot_on
    kind = CHANNEL_ACCOUNTS.get(name, "each")
    if kind == "owner":
        return False
    by_scope = Config.get("connection_enabled_by_scope") or {}
    toggles = by_scope.get(str(user_scope_id).strip(), {}) if isinstance(by_scope, dict) else {}
    own = bool(isinstance(toggles, dict) and toggles.get(name, False))
    if kind == "each":
        return own
    return bot_on and (own or (admin if admin is not None else is_admin_account(user_scope_id)))


def get_messaging_connections(
    username: Optional[str] = None,
    user_scope_id: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Return available messaging channels and the user's preferred channel for proactive messages.

    Args:
        username: Current user's username (for user_identity.main_messenger and Telegram whitelist match).
        user_scope_id: Current user's scope ID (for Telegram whitelist match).

    Returns:
        {
            "available": ["telegram", "discord"],  # channels on which the OWNER is reachable
            "outbound": ["whatsapp"],              # channels on which the agent reaches THIRD PARTIES
            "main_messenger": "telegram" | None     # from user_identity.main_messenger if valid
        }

    "available" feeds main_messenger / send_to_user: the user has an endpoint of their own
    there. "outbound" is wider: WhatsApp counts as soon as the user linked an account (that
    account is the agent's own number), whether or not they registered a number to be
    reached on; the per-channel send tool is offered for both, the owner lane only for
    "available".
    """
    available: List[str] = []
    outbound: List[str] = []
    main_messenger: Optional[str] = None

    # Telegram: this account's lane is on (the bot too) + verified + a whitelist entry
    telegram_config = Config.get("telegram_config") or {}
    if isinstance(telegram_config, dict):
        if (telegram_config.get("verified") and has_channel_secret("telegram")
                and channel_enabled_for_scope("telegram", user_scope_id)):
            scope_str = str(user_scope_id) if user_scope_id is not None else None
            vaf_username = (username or "").strip() or "admin"
            for entry in _channel_entries("telegram", "whitelist"):
                if scope_str and str(entry.get("user_scope_id")) == scope_str:
                    available.append("telegram")
                    break
                if entry.get("vaf_username") == vaf_username:
                    available.append("telegram")
                    break

    # Discord: only where it can deliver, which is the local admin's lane
    if get_discord_user_id(user_scope_id, username):
        available.append("discord")

    # WhatsApp: switched on + the user linked an account (the agent's number) -> outbound;
    # additionally a registered main-user number (whitelist entry) -> the owner is reachable.
    whatsapp_config = Config.get("whatsapp_config") or {}
    if isinstance(whatsapp_config, dict) and channel_enabled_for_scope("whatsapp", user_scope_id):
        try:
            from vaf.core.whatsapp_auth import login_name, whatsapp_auth_exists
            vaf_username = (username or "").strip() or "admin"
            if whatsapp_auth_exists(login_name(vaf_username, user_scope_id)):
                outbound.append("whatsapp")
                # A caller without a scope is the local admin under the admin's own scope, as
                # for the delivery itself (`messenger_lane_identity`).
                ident = messenger_lane_identity(user_scope_id, username)
                if ident and any(entry_belongs_to(e, ident[1] or vaf_username, ident[0])
                                 for e in whatsapp_owner_entries()):
                    available.append("whatsapp")
        except Exception:
            pass

    # Veyllo App: this account's lane is on and it has a paired device. A device that is not
    # connected right now still counts: it gets the message after its next connection.
    if user_scope_id and channel_enabled_for_scope("veyllo_app", user_scope_id):
        try:
            from vaf.core.app_link import devices as app_devices
            if app_devices.for_scope(user_scope_id):
                available.append("veyllo_app")
        except Exception:
            pass

    # Slack: not yet configured in config; placeholder for future
    # if Config.get("slack_config", {}).get("enabled"): available.append("slack")

    # Deduplicate and keep order
    seen = set()
    ordered: List[str] = []
    for ch in available:
        if ch not in seen:
            seen.add(ch)
            ordered.append(ch)
    available = ordered

    # main_messenger from user_identity
    if username:
        try:
            from vaf.auth.user_workspace import get_user_workspace
            ws = get_user_workspace(username)
            ui = ws.get_user_identity()
            val = (ui.get("main_messenger") or "").strip().lower()
            if val in MAIN_MESSENGERS:
                main_messenger = val
        except Exception:
            pass

    return {"available": available, "outbound": outbound, "main_messenger": main_messenger}


def _record_outbound(
    channel: str,
    endpoint: str,
    text: str,
    username: Optional[str],
    user_scope_id: Optional[Any],
    file_path: "str | OutgoingFile | None" = None,
    kind: Optional[str] = None,
) -> None:
    """Mirror a router-delivered outbound message into the channel session history
    (and, where the bridge does not do it itself, the channel message store).

    The per-platform send TOOLS record their own sends; the router path
    (automation result push, send_to_user, ...) previously delivered without any
    trace, so the channel main agent lacked its own last message when the user
    replied to it (live 2026-07-14: the agent could not know which "Timer" the
    user meant and confabulated). Best-effort: never raises, never blocks a send.

    `kind` is the proactive-bubble tag persisted on the message ("thinking",
    "nudge", ...), see `Session.append_background_message`. The append goes
    through that primitive so the agent holding this session in memory learns
    that its file grew - a message it cannot see in its own context is the
    incident above in a second form.
    """
    uname = (username or "admin").strip() or "admin"
    if channel == "whatsapp":
        session_id = whatsapp_session_id(uname, endpoint)
    else:
        session_id = f"{channel}_{endpoint}"
    try:
        from vaf.core.session import SessionManager
        # create=True: an outbound-FIRST session (automation message before the
        # user ever wrote inbound) is built here and stamped with its owner scope,
        # like the inbound lane (headless_runner) does. A scopeless session is
        # admin-only under the ownership gates - without the stamp its real owner
        # could see it in the sidebar but never open its workspace.
        SessionManager().append_background_message(
            session_id, text, kind=kind, create=True,
            name=f"{channel.capitalize()} {endpoint}", user_scope_id=user_scope_id,
        )
    except Exception:
        pass
    # Channel store: the WhatsApp bridge and the Veyllo App link manager already record
    # every outbound send themselves (whatsapp_bridge sender loop, app_link.bridge, whose
    # row id is the one the devices acknowledge) - recording here again would duplicate
    # entries for read_/find_ tools.
    if channel != "whatsapp" and channel != "veyllo_app":
        try:
            from vaf.core.channel_message_store import append_message
            append_message(
                username=uname, chat_id=str(endpoint), body=text, direction="out",
                content_type=("document" if file_path else "text"),
                channel=channel, user_scope_id=user_scope_id,
            )
        except Exception:
            pass


@dataclass(frozen=True)
class Delivery:
    """What became of one delivery to the main messenger."""
    sent: bool
    channel: Optional[str]
    """Where it went; None when it was not sent."""
    file_error: str = ""
    """Why the file did not go out although a send was tried, in one plain sentence; "" when there
    was no file, when it arrived, and when no messenger could be tried at all."""
    text_cut: str = ""
    """The last words that arrived when a long text broke off after its first parts; "" when all
    of it arrived. `sent` is true then: send only the rest."""
    text_unclear: bool = False
    """With `text_cut`: the part after those words was sent and nobody confirmed it, so it may
    have arrived. With `sent` False: that is so for the whole text. Do not send it again
    unasked."""

    @property
    def file_unconfirmed(self) -> bool:
        """The file was uploaded and nobody confirmed it. It may have arrived, so do not send it
        again unasked."""
        return self.file_error == UNCONFIRMED


#: `Delivery.file_error` of a file that may have arrived, of a path without a file, and of a file
#: that could not be opened.
UNCONFIRMED = "Nobody confirmed that it arrived."
NO_FILE = "There is no such file."
NOT_OPENED = "It could not be opened."
#: `Delivery.file_error` of a file whose text, sent before it, was refused or not confirmed.
TEXT_REFUSED = "The message it belongs to did not go out."
TEXT_UNCONFIRMED = "Nobody confirmed the message it belongs to."


def person_step(reason: str) -> str:
    """What the person can do about a file that did not reach them for this ``file_error``."""
    if reason in (NO_FILE, NOT_OPENED):
        return "Ask me what became of it."
    return "Ask me for a link to it."


def _log_file(name: str, channel: str, reason: str) -> None:
    """The technical reason, which neither the person nor the caller is told."""
    from vaf.core.log_helper import append_domain_log
    append_domain_log("backend", f"[MESSENGER] {name!r} did not go out over "
                                 f"{channel or 'the main messenger'}: {reason}")


def send_to_main_messenger(
    user_scope_id: Optional[Any],
    username: Optional[str],
    text: str,
    file_path: "str | OutgoingFile | None" = None,
    record: bool = True,
    kind: Optional[str] = None,
) -> "tuple[bool, Optional[str]]":
    """`deliver_to_main_messenger` for a caller that needs only ``(sent, channel)``:
      * ``(True, "telegram"|"whatsapp"|"discord"|"veyllo_app")`` on success,
      * ``(False, None)`` when no main_messenger is configured, the channel id is missing, or the
        send fails.
    """
    done = deliver_to_main_messenger(user_scope_id, username, text, file_path=file_path,
                                     record=record, kind=kind)
    return done.sent, done.channel


def deliver_to_main_messenger(
    user_scope_id: Optional[Any],
    username: Optional[str],
    text: str,
    file_path: "str | OutgoingFile | None" = None,
    record: bool = True,
    kind: Optional[str] = None,
) -> Delivery:
    """Send ``text`` to the user's configured ``main_messenger`` (a chat channel of `vaf.core.channels`).

    Single source of truth for "reach the user on their main channel", reused by the thinking-mode
    nudge, the proactive-question delivery AND proactive automation results. Returns a `Delivery`.
    Never raises. (E-mail is intentionally NOT a valid main_messenger here.)

    ``file_path`` (optional, a path or an `OutgoingFile`): when given and the file exists, it is
    opened before anything is sent, the text goes out as a normal message and the file is
    delivered as a *separate* attachment with a short caption. Sending the file
    separately (rather than as the text's caption) avoids the per-channel caption length limit
    (Telegram 1024 chars) so the full text AND the file always arrive. The attachment is
    best-effort: overall success is decided by the text send, so a too-large/failed attachment
    never reports the whole delivery as failed. `Delivery.file_error` says why the file did not
    go out in one plain sentence, the technical reason goes to the log, and the person reads it
    on the same channel ("report.pdf could not be sent: ..."), which is recorded like the
    message. A long Telegram text that breaks off after its first parts is told the same way, with
    the last words that arrived (`Delivery.text_cut`), and the history holds what arrived; when
    that note does not go out either, it becomes a notification in the web UI. Only a document
    that may have arrived (`Delivery.file_unconfirmed`: uploaded, and no answer came) is reported
    to the caller alone.

    ``text`` may be EMPTY when ``file_path`` names an existing file: the delivery is then
    attachment-only - the document goes out as the only message (filename caption) and its
    send decides success. Used by the automation result lane to hand over a produced file
    when an in-run send already delivered the text.

    ``record`` (default True): mirror the delivered text into the channel session history
    so the channel main agent has context when the user replies to it. ``kind`` tags that
    mirrored message (`Message.kind`: "thinking" for a background question, "nudge" for
    its reminder) so the chat renders it as the proactive bubble it was. Thinking mode
    used to pass ``record=False`` on the theory that its waiting latch would reconstruct
    the question at reply time and a session append would show it twice; the latch is
    one scope-keyed slot that any turn on the scope can consume, and when it went the
    question was nowhere (live 2026-09-02: the user answered a background question on
    Telegram and the agent had no record of ever asking). The transcript is the record;
    the latch adds the proposal and the findings on top of it.

    VAF's own file link in ``text`` (an automation result or a workflow answer naming its
    folder) is sent as the path it opens (``own_links_as_labels``): a messenger cannot open a
    host path, and the recorded copy holds the same text that was sent.
    """
    from vaf.core.terminal_text import own_links_as_labels
    text = own_links_as_labels(text).strip()
    lost = ""
    try:
        file = OutgoingFile.of(file_path)
    except (PathEscape, OSError) as e:
        file, lost = None, NOT_OPENED
        _log_file(os.path.basename(str(file_path)), "", describe_error(e))
    if file_path and not file and not lost:
        lost = NO_FILE
        if not text:
            return Delivery(False, None, lost)
    name = file.name if file else os.path.basename(str(file_path or ""))
    with file or nullcontext():
        return _to_main_messenger(user_scope_id, username, text, file, name, lost, record, kind)


def _via_telegram(chat_id: str, with_file: bool) -> "tuple[Callable, Callable]":
    from vaf.core.telegram_reply import has_telegram_reply_callback, send_telegram_reply
    from vaf.core.telegram_send import TEXT_BEFORE_FILE_S, send_telegram_message

    def send_text(text: str) -> bool:
        if not with_file:
            return bool(send_telegram_reply(chat_id, text))
        # With a file everything goes directly and in order, never through the bridge's queue:
        # no open file waits there, and its text cannot arrive after the document. A bridge
        # that is switched off (no callback) sends nothing, as for a text alone.
        return has_telegram_reply_callback() and send_telegram_message(
            chat_id, text, raise_unclear=True, stop_after_s=TEXT_BEFORE_FILE_S)[0]

    def send_file(caption: str, file: OutgoingFile) -> str:
        if not has_telegram_reply_callback():
            return "The Telegram connection is not running."
        ok, error = send_telegram_message(chat_id, caption, file_path=file, raise_unclear=True)
        if ok:
            return ""
        _log_file(file.name, "Telegram", error)
        return "Telegram did not accept it."

    return send_text, send_file


def _via_whatsapp(uname: str, jid: str, user_scope_id: Any) -> "tuple[Callable, Callable]":
    from vaf.core import whatsapp_send

    def send_text(text: str) -> bool:
        # True only when the Node confirmed it. A queued text is not a sent one: without a
        # running process, or while WhatsApp is not connected, it was dropped later and the
        # caller, told "sent", skipped its fallback, so a reminder was lost. No confirmation
        # counts as not sent: the person may then read the message twice, never not at all.
        # NAMED BOUNDARY: the Node confirms the last part of a text longer than one message.
        result = whatsapp_send.send_with_confirmation(uname, jid, text, user_scope_id=user_scope_id)
        if result == whatsapp_send.SEND_UNCONFIRMED:
            raise ArrivalUnknown()
        return result in whatsapp_send.SENT_TEXTS

    def send_file(caption: str, file: OutgoingFile) -> str:
        # The outcome is a sentence; only the three "... sent via WhatsApp." ones are success.
        result = str(whatsapp_send.send_with_confirmation(
            uname, jid, caption, document_path=file, user_scope_id=user_scope_id) or "")
        if result in whatsapp_send.SENT_TEXTS:
            return ""
        if result == whatsapp_send.SEND_UNCONFIRMED:
            raise ArrivalUnknown()
        _log_file(file.name, "WhatsApp", result)
        return whatsapp_send.plain_reason(result)

    return send_text, send_file


def _via_discord(bot_token: str, user_id: str) -> "tuple[Callable, Callable]":
    from vaf.core.discord_send import send_discord_dm

    def send_text(text: str) -> bool:
        # NAMED BOUNDARY: a long text of which a later part fails counts as not sent, although
        # its beginning arrived. Discord's sender has no `PartlySent`.
        return bool(send_discord_dm(bot_token, user_id, text, chunk=True))

    def send_file(caption: str, file: OutgoingFile) -> str:
        return "" if send_discord_dm(bot_token, user_id, caption, file_path=file, raise_unclear=True) else \
            "Discord did not accept it."

    return send_text, send_file


def _to_main_messenger(user_scope_id: Optional[Any], username: Optional[str], text: str,
                       attach: "OutgoingFile | None", name: str, lost: str, record: bool,
                       kind: Optional[str]) -> Delivery:
    """`deliver_to_main_messenger` with its file open. ``name`` is the file's, and ``lost`` says
    why it could not be opened ("" when it could, or when there is none)."""
    caption = f"\U0001F4CE {name}"
    if not text and not attach and not lost:
        return Delivery(False, None)
    # Whose delivery this is, before any lane reads a name: a request without a scope (the
    # Discord bridge's turn, a reminder saved by an older version) is the local admin's and
    # goes out under the admin's own scope and name, so the connections, the endpoint, the
    # bridge's process and the mirrored session are all the admin's; one naming anybody else
    # is refused (`messenger_lane_identity`), and the caller falls back to the web UI. Read
    # by its name instead, the literal "admin" reached an ordinary account named "admin".
    ident = messenger_lane_identity(user_scope_id, username)
    if ident is None:
        return Delivery(False, None)
    user_scope_id, username = ident
    # One name for the whole delivery, resolved from the scope when none was given: a nameless
    # caller is not the local admin (`resolve_caller_username`). Every lane below used to read
    # `username or "admin"`, and a non-admin's nameless notification went out through the
    # admin's WhatsApp process, to the admin's own number.
    from vaf.core.config import resolve_caller_username
    uname = resolve_caller_username(username, None if user_scope_id is None else str(user_scope_id),
                                    allow_lookup=True)

    try:
        conn = get_messaging_connections(username=uname, user_scope_id=user_scope_id)
        main = (conn.get("main_messenger") or "").strip().lower()
        endpoint = lane = None
        if main == "telegram":
            endpoint = get_telegram_chat_id(user_scope_id, username)
            if endpoint:
                lane = _via_telegram(endpoint, bool(attach))
        elif main == "whatsapp":
            endpoint = get_whatsapp_chat_jid(user_scope_id, uname)
            if endpoint:
                lane = _via_whatsapp(uname, endpoint, user_scope_id)
        elif main == "discord":
            endpoint = get_discord_user_id(user_scope_id, username)
            bot_token = channel_secret("discord") if endpoint else ""
            if bot_token:
                lane = _via_discord(bot_token, endpoint)
        elif main == "veyllo_app":
            # Stored once with an outbox entry per device and sent to the connected ones; a
            # device that is away gets it after its next connection (app_link.bridge).
            from vaf.core.app_link import bridge as app_bridge
            from vaf.core.app_link import devices as app_devices
            endpoint = app_devices.chat_key(user_scope_id)
            lane = (lambda words: app_bridge.deliver(user_scope_id, username, words),
                    lambda _caption, file: "" if app_bridge.deliver(
                        user_scope_id, username, text, file) else "The Veyllo App did not take it.")
        if not lane:
            return Delivery(False, None)
        send_text, send_file = lane
        error = lost or (attach.limit_reason(main) if attach else "")

        def try_file() -> str:
            try:
                return send_file(caption, attach)
            except ArrivalUnknown:
                return UNCONFIRMED
            except Exception as e:
                _log_file(name, channel_label(main), describe_error(e))
                return f"{channel_label(main)} did not accept it."

        # The Veyllo App takes text and file as one message; the text goes out alone when the
        # file cannot travel with it.
        together = main == "veyllo_app" and attach is not None and not error
        if together:
            error = try_file()
        cut, unclear = None, False
        try:
            delivered = bool((together and not error) or (text and send_text(text)))
        except PartlySent as e:
            delivered, cut = True, e
        except ArrivalUnknown:
            delivered, unclear = False, True
        if text and not delivered:
            if attach and not error:
                error = TEXT_UNCONFIRMED if unclear else TEXT_REFUSED
            return Delivery(False, None, error, text_unclear=unclear)
        if attach and not error and not together:
            error = try_file()
            delivered = bool(text) or not error
        if delivered and record:
            _record_outbound(main, str(endpoint), (cut.arrived if cut else text) or caption, uname,
                             user_scope_id, None if error else attach, kind=kind)

        def tell(note: str) -> bool:
            return _tell_person(main, str(endpoint), note, send_text, uname, user_scope_id, record)

        if cut:
            _tell_text_cut(cut, tell, user_scope_id)
        if error:
            _tell_file_error(main, name, error, tell)
        return Delivery(delivered, main if delivered else None, error,
                        cut.until if cut else "", bool(cut and cut.unclear))
    except Exception:
        return Delivery(False, None)


def _tell_person(channel: str, endpoint: str, note: str, send_text: Callable, uname: str,
                 user_scope_id: Any, record: bool) -> bool:
    """``note`` on the channel of a delivery that did not fully arrive, recorded like a message.
    Whether it went out; never raises."""
    try:
        if not send_text(note):
            return False
    except Exception:
        return False
    if record:
        _record_outbound(channel, endpoint, note, uname, user_scope_id)
    return True


def _tell_text_cut(cut: PartlySent, tell: Callable, user_scope_id: Any) -> None:
    """The person reads up to where a text that broke off arrived: an unattended run has nobody
    else to tell them. In the web UI when the channel does not take the note either."""
    if cut.unclear:
        note = (f'My long text may have arrived only up to "{cut.until}". Please check where it '
                "ends and ask me for the rest.")
    else:
        note = (f'My long text is incomplete. It arrived up to "{cut.until}". If the rest does not '
                "follow, ask me for it.")
    if tell(note):
        return
    try:
        from vaf.core.user_notifications import append_notification
        append_notification(user_scope_id, kind="channel_reply", title="Message incomplete",
                            status="skipped", summary=note)
    except Exception:
        pass


def _tell_file_error(channel: str, name: str, error: str, tell: Callable) -> None:
    """The person reads on the same channel that a file did not come, and why. Best effort. Not
    for a document that may have arrived: only the caller is told."""
    _log_file(name, channel_label(channel), error)
    if error == UNCONFIRMED:
        return
    tell(f"{name} could not be sent: {error} {person_step(error)}")


def get_contact_whitelist_telegram_entry(telegram_user_id: str) -> Optional[Dict[str, Any]]:
    """
    If telegram_user_id is in any user's contact list with allow_as_assistant_user=True,
    return an entry dict like Telegram whitelist: user_scope_id, vaf_username, telegram_user_id.
    Used by Telegram bridge to allow contacts as assistant users.
    """
    telegram_config = Config.get("telegram_config") or {}
    if not isinstance(telegram_config, dict):
        return None
    whitelist = telegram_config.get("whitelist") or []
    seen: set = set()
    try:
        from vaf.core.contacts_store import front_office_endpoints
    except Exception:
        return None
    wanted = str(telegram_user_id or "").strip()
    for entry in whitelist:
        if not isinstance(entry, dict):
            continue
        scope = entry.get("user_scope_id")
        uname = (entry.get("vaf_username") or "admin").strip()
        key = (str(scope), uname)
        if key in seen:
            continue
        seen.add(key)
        # The owner's book by username AND scope, the keys the WhatsApp bridge and the
        # dashboards read: a book saved under scopes/<uuid> was invisible to the
        # username-only lookup this replaced, so a tenant's contacts were counted as
        # reachable everywhere and never admitted here.
        if wanted and wanted in front_office_endpoints(uname, scope or None, "telegram"):
            return {
                "user_scope_id": scope,
                "vaf_username": uname,
                "telegram_user_id": wanted,
                "from_contact": True,  # So bridge/headless can treat as front-office (not the account owner)
            }
    return None
