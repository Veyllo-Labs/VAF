# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Central contacts list with optional personal file per contact.
Stored per user: data_dir/contacts.json (local admin) or data_dir/users/<username>/contacts.json.
Used by the agent (list_contacts, get_contact) and by bridges for the owner's decision about a
person (`contact_access`: allowed, denied, or nobody decided yet).
"""
import json
import logging
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Set, Tuple

from vaf.core.account_names import doubtful_folder, own_folder, readable_folder, reduced_name
from vaf.core.config import get_local_admin_scope_id, get_local_admin_username
from vaf.core.platform import Platform
from vaf.core.channels import CHAT_CHANNELS

logger = logging.getLogger("vaf.core.contacts_store")

_LOCK = threading.Lock()


def _local_admin() -> str:
    return get_local_admin_username().lower()


def _local_admin_scope_id() -> str:
    return get_local_admin_scope_id()


def _normalize_scope(scope: Any) -> str:
    """Canonical string for scope (UUID normalized so different string formats match)."""
    if scope is None:
        return ""
    s = str(scope).strip()
    if not s:
        return ""
    try:
        return str(uuid.UUID(s))
    except (ValueError, TypeError):
        return s


def _contacts_path(username: Optional[str] = None, user_scope_id: Optional[str] = None) -> Path:
    data_dir = Platform.data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    if user_scope_id:
        scope_str = str(user_scope_id).strip()
        if _normalize_scope(scope_str) == _normalize_scope(_local_admin_scope_id()):
            return data_dir / "contacts.json"
        scope_dir = data_dir / "scopes" / scope_str
        scope_dir.mkdir(parents=True, exist_ok=True)
        return scope_dir / "contacts.json"
    if is_local_admin_caller(username, None):
        return data_dir / "contacts.json"
    return own_folder(data_dir / "users", username, "contacts.json", lower=True) / "contacts.json"


def _contacts_paths(username: Optional[str] = None, user_scope_id: Optional[str] = None) -> Iterator[Path]:
    """The files to try, so contacts are found whether they were saved by scope or by name. One
    at a time: whose a file under a name is (`account_names.readable_folder`) is a question an
    account with contacts under its scope never asks."""
    data_dir = Platform.data_dir()
    if user_scope_id:
        yield _contacts_path(username, user_scope_id)
        scope_str = str(user_scope_id).strip()
        for folder in dict.fromkeys((scope_str, _normalize_scope(scope_str))):
            yield data_dir / "scopes" / folder / "contacts.json"
    elif is_local_admin_caller(username, None):
        yield data_dir / "contacts.json"
    # The local admin's book is here for the local admin only. Deliberate: _load_all walks on
    # past an empty or missing file, so with the admin path in every caller's list a tenant
    # without contacts read the admin's whole book, and the next write copied it into the
    # tenant's own file.
    name = (username or "").strip()
    if name and not (_is_the_local_admins(name) and reduced_name(name, lower=True) == _local_admin()):
        folder = readable_folder(data_dir / "users", name, "contacts.json", lower=True)
        if folder is not None:
            yield folder / "contacts.json"


def _is_the_local_admins(name: str) -> bool:
    return name.lower() == _local_admin()


def is_local_admin_caller(username: Optional[str], user_scope_id: Optional[str]) -> bool:
    """Whether this identity is the machine's local admin: by scope when a scope is given,
    by username otherwise (an empty username has always meant the local admin here). Compared
    as it is, not reduced: a name of signs alone is not an empty one."""
    if user_scope_id:
        return _normalize_scope(user_scope_id) == _normalize_scope(_local_admin_scope_id())
    name = (username or "").strip()
    return not name or _is_the_local_admins(name)


CHANNEL_TYPES = ("phone", "whatsapp", "telegram", "email", "discord")


def _contact_ensure_channels(c: Dict[str, Any]) -> Dict[str, Any]:
    """Ensure contact has a 'channels' list; derive from legacy fields if missing. Returns a copy."""
    out = dict(c)
    if "channels" in out and isinstance(out["channels"], list) and len(out["channels"]) > 0:
        return out
    channels: List[Dict[str, str]] = []
    if out.get("whatsapp_phone"):
        channels.append({"type": "phone", "value": (out.get("whatsapp_phone") or "").strip()})
    if out.get("telegram_user_id"):
        channels.append({"type": "telegram", "value": (out.get("telegram_user_id") or "").strip()})
    if out.get("telegram_username"):
        channels.append({"type": "telegram", "value": (out.get("telegram_username") or "").strip()})
    if out.get("email"):
        channels.append({"type": "email", "value": (out.get("email") or "").strip()})
    out["channels"] = channels
    return out


def _contact_whatsapp_values(c: Dict[str, Any]) -> List[str]:
    """Return all WhatsApp phone values for this contact. Includes type 'whatsapp' and 'phone' (phone is used as WhatsApp)."""
    c = _contact_ensure_channels(c)
    return [ch["value"] for ch in (c.get("channels") or []) if ch.get("value") and ch.get("type") in ("whatsapp", "phone")]


def _contact_telegram_values(c: Dict[str, Any]) -> List[str]:
    """Return all Telegram values (user_id or username) for this contact."""
    c = _contact_ensure_channels(c)
    return [ch["value"] for ch in (c.get("channels") or []) if ch.get("type") == "telegram" and ch.get("value")]


def _contact_email_values(c: Dict[str, Any]) -> List[str]:
    """Return all email values for this contact."""
    c = _contact_ensure_channels(c)
    return [ch["value"] for ch in (c.get("channels") or []) if ch.get("type") == "email" and ch.get("value")]


def _sync_legacy_from_channels(contact: Dict[str, Any]) -> None:
    """In-place: set legacy fields from first of each channel type (for bridge backward compat). Phone counts as WhatsApp."""
    channels = contact.get("channels") or []
    contact["whatsapp_phone"] = next(
        (ch["value"] for ch in channels if ch.get("value") and ch.get("type") in ("whatsapp", "phone")),
        None,
    )
    contact["telegram_user_id"] = next((ch["value"] for ch in channels if ch.get("type") == "telegram" and (ch.get("value") or "").strip().isdigit()), None)
    contact["telegram_username"] = next((ch["value"] for ch in channels if ch.get("type") == "telegram" and (ch.get("value") or "").strip().startswith("@")), None)
    contact["email"] = next((ch["value"] for ch in channels if ch.get("type") == "email" and ch.get("value")), None)


def _load_path(path: Path) -> List[Dict[str, Any]]:
    """One book file as its list: [] for a missing, empty or unreadable file."""
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            raw = data
        elif isinstance(data, dict) and "contacts" in data:
            raw = data["contacts"] if isinstance(data["contacts"], list) else []
        else:
            raw = []
        return [_contact_ensure_channels(c) for c in raw]
    except Exception as e:
        logger.warning("contacts_store load failed for %s: %s", path, e)
        return []


def _load_all(username: Optional[str] = None, user_scope_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Load contacts; try candidate paths (scope, username, local) so we find them regardless of save path."""
    for path in _contacts_paths(username, user_scope_id):
        rows = _load_path(path)
        if rows:
            return rows
    return []


def _save_path(path: Path, contacts: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(contacts, indent=2), encoding="utf-8")


def _save_all(contacts: List[Dict[str, Any]], username: Optional[str] = None, user_scope_id: Optional[str] = None) -> None:
    _save_path(_contacts_path(username, user_scope_id), contacts)


def list_contacts(username: Optional[str] = None, user_scope_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Return all contacts for the user. Each contact has id, name, channels, personal file fields.
    Isolation: data is stored per username or user_scope_id (local admin: contacts.json; others: users/<username>/ or scopes/<user_scope_id>/contacts.json)."""
    with _LOCK:
        return list(_load_all(username, user_scope_id))


def get_contact_by_id(contact_id: str, username: Optional[str] = None, user_scope_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Return one contact by id, or None."""
    with _LOCK:
        for c in _load_all(username, user_scope_id):
            if c.get("id") == contact_id:
                return dict(c)
    return None


def get_contact_by_name(name: str, username: Optional[str] = None, user_scope_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Return first contact whose name matches (case-insensitive), or None."""
    matches = get_contacts_by_name(name, username, user_scope_id=user_scope_id)
    return matches[0] if matches else None


def get_contacts_by_name(name: str, username: Optional[str] = None, user_scope_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Return all contacts whose name matches (case-insensitive). Use to detect duplicates."""
    name_clean = (name or "").strip()
    if not name_clean:
        return []
    with _LOCK:
        return [dict(c) for c in _load_all(username, user_scope_id) if (c.get("name") or "").strip().lower() == name_clean.lower()]


# The servers whose JIDs carry a phone number. A list of what is allowed, not of what is not: a
# LID (also "@hosted.lid"), a bot, a group and any address WhatsApp introduces next are opaque
# ids, and their digits read as a number would name somebody else.
_PHONE_JID_SERVERS = frozenset({"s.whatsapp.net", "c.us", "hosted"})


def whatsapp_jid_digits(jid: Any) -> str:
    """The digits of the phone number in a WhatsApp JID ("491761234567:3@s.whatsapp.net" is
    "491761234567"), or "" for everything else: a LID, a bot, a group, a broadcast, a value
    without "@", fewer than 7 or more than 15 digits, digits that are not ASCII, white space (a
    JID has none, and Python and JavaScript trim different characters). The one rule for which
    JID is a number; `phoneOf` in whatsapp_node/wa-bridge.js is its twin."""
    user, at, server = (jid if isinstance(jid, str) else "").partition("@")
    if not at or server.lower() not in _PHONE_JID_SERVERS:
        return ""
    digits = user.split(":", 1)[0]
    return digits if digits.isascii() and digits.isdigit() and 7 <= len(digits) <= 15 else ""


def whatsapp_lid_key(jid: Any) -> str:
    """"<digits>@lid" for a LID JID, the key of the LID maps, or "" when the value is no LID. The
    device goes, and "@hosted.lid" (the id of the same person on a hosted account) counts too."""
    user, _, server = (jid if isinstance(jid, str) else "").partition("@")
    digits = user.split(":", 1)[0]
    if server.lower() not in ("lid", "hosted.lid") or not digits.isascii() or not digits.isdigit():
        return ""
    return f"{digits}@lid"


def phone_digits_canonical(value: str) -> str:
    """The digits that identify one phone number across every notation people type and
    channels emit: "+49 176 1234567", "0176 1234567", "0049 176 1234567" and
    "491761234567:3@s.whatsapp.net" all become "491761234567".

    Rules, in order: a JID contributes only its user part (before "@", without the
    ":device" suffix), and a JID that is not a phone contributes nothing
    (`whatsapp_jid_digits`); digits only; a leading "00" is the international prefix and is dropped; a
    trunk zero followed by 10 to 12 digits in total is read as a German national number
    (the one national convention this store knows: 089 1234567, 0151 1234567 and
    0176 12345678 are all valid there) and becomes 49..., but only when the raw value said
    nothing about the country, so "+0176..." and "0049..." are never rewritten.
    This is the ONE canonicaliser: the WhatsApp bridge, the dashboard routes and the
    contact book all match numbers through it, so a contact typed as 0176... and a chat
    stored as +49176... are the same person everywhere."""
    raw = value or ""
    # A JID is judged as it came: white space in it makes it none (`whatsapp_jid_digits`).
    raw = whatsapp_jid_digits(raw) if "@" in raw else raw.strip()
    raw = raw.split(":", 1)[0].strip()
    digits = "".join(c for c in raw if c.isdigit())
    if not digits:
        return ""
    country_given = raw.startswith("+") or digits.startswith("00")
    if digits.startswith("00"):
        digits = digits[2:]
    if not country_given and digits.startswith("0") and 10 <= len(digits) <= 12:
        return "49" + digits[1:]
    return digits


def whatsapp_store_key(value: str) -> Optional[str]:
    """The key under which the message store and the WhatsApp dashboard file a chat with
    this number: "+" followed by the canonical digits, or None when the value is not a
    phone number (a LID, a group, fewer than 7 or more than 15 digits). The bridge writes
    inbound and outbound rows under exactly this key, so anything that wants to find a
    person's messages asks here instead of building the key itself."""
    digits = phone_digits_canonical(value)
    if not digits or len(digits) < 7 or len(digits) > 15:
        return None
    return f"+{digits}"


# The older private name; the callers that grew up with it keep working.
_phone_digits_canonical = phone_digits_canonical


def get_contact_name_by_phone(phone: str, username: Optional[str] = None, user_scope_id: Optional[str] = None) -> Optional[str]:
    """Return the display name of the first contact that has this phone (any channel). Used to show names in chat lists.
    Uses canonical digits (0-prefix German mobile -> 49) so +49152... matches contact 0152...."""
    norm = _phone_digits_canonical(phone or "")
    if not norm:
        return None
    with _LOCK:
        for c in _load_all(username, user_scope_id):
            for p in _contact_whatsapp_values(c):
                if _phone_digits_canonical(p) == norm:
                    name = (c.get("name") or "").strip()
                    return name if name else None
    return None


def _normalize_channels(channels: Any) -> List[Dict[str, str]]:
    """Validate and return list of {type, value}. Drops invalid entries."""
    if not isinstance(channels, list):
        return []
    out: List[Dict[str, str]] = []
    for ch in channels:
        if not isinstance(ch, dict):
            continue
        t = (ch.get("type") or "").strip().lower()
        v = (ch.get("value") or "").strip()
        if t in CHANNEL_TYPES and v:
            out.append({"type": t, "value": v})
    return out


TAG_MAX_COUNT = 20
TAG_MAX_LENGTH = 40


def _normalize_tags(value: Any) -> List[str]:
    """A contact's tags as a clean list: a list/tuple or a comma-separated string (the agent
    tools hand over strings, the routes lists) becomes stripped, non-empty, case-insensitively
    deduplicated labels in first-seen spelling, at most TAG_MAX_LENGTH chars each and
    TAG_MAX_COUNT in total. Anything else, None included, is an empty list: a record never
    carries tags=None, so every reader may iterate the field."""
    if isinstance(value, str):
        parts = value.split(",")
    elif isinstance(value, (list, tuple, set)):
        parts = [str(v) for v in value if v is not None]
    else:
        return []
    out: List[str] = []
    seen: set = set()
    for raw in parts:
        tag = " ".join(raw.split())[:TAG_MAX_LENGTH].strip()
        if not tag or tag.lower() in seen:
            continue
        seen.add(tag.lower())
        out.append(tag)
        if len(out) >= TAG_MAX_COUNT:
            break
    return out


def create_contact(
    name: str,
    username: Optional[str] = None,
    *,
    user_scope_id: Optional[str] = None,
    channels: Optional[List[Dict[str, str]]] = None,
    whatsapp_phone: Optional[str] = None,
    telegram_username: Optional[str] = None,
    telegram_user_id: Optional[str] = None,
    email: Optional[str] = None,
    preferred_language: Optional[str] = None,
    how_to_address: Optional[str] = None,
    birthday: Optional[str] = None,
    notes: Optional[str] = None,
    allow_as_assistant_user: bool = False,
    assistant_access: Optional[str] = None,
    company: Optional[str] = None,
    role: Optional[str] = None,
    tags: Any = None,
    source: str = "manual",
) -> Dict[str, Any]:
    """Create a contact and return it with id. Use channels (list of {type, value}) and/or legacy fields.
    `source` records who created the record ("manual" from the window, "agent" from the tool, a
    channel name from its sync) and `created_at` when; both feed the record's own timeline entry."""
    import time as _time
    ch_list = _normalize_channels(channels) if channels else []
    if not ch_list:
        if (whatsapp_phone or "").strip():
            ch_list.append({"type": "whatsapp", "value": (whatsapp_phone or "").strip()})
        if (telegram_user_id or "").strip():
            ch_list.append({"type": "telegram", "value": (telegram_user_id or "").strip()})
        if (telegram_username or "").strip():
            ch_list.append({"type": "telegram", "value": (telegram_username or "").strip()})
        if (email or "").strip():
            ch_list.append({"type": "email", "value": (email or "").strip()})
    contact: Dict[str, Any] = {
        "id": str(uuid.uuid4()),
        "name": (name or "").strip(),
        "channels": ch_list,
        "whatsapp_phone": None,
        "telegram_username": None,
        "telegram_user_id": None,
        "email": None,
        "preferred_language": (preferred_language or "").strip() or None,
        "how_to_address": (how_to_address or "").strip() or None,
        "birthday": (birthday or "").strip() or None,
        "notes": (notes or "").strip() or None,
        "company": (company or "").strip() or None,
        "role": (role or "").strip() or None,
        "tags": _normalize_tags(tags),
        "source": (source or "manual").strip() or "manual",
        "created_at": _time.time(),
    }
    # A creation carries a DECISION or none at all. The old bool is accepted from callers that
    # predate the third state, and it can only ever mean "allowed": nobody creating a contact
    # with the default is saying "never answer this person", and a veto now outranks the
    # channel switch, so inventing one here would make every contact the form, the tool or a
    # sync creates permanently unanswerable.
    apply_contact_access(contact, assistant_access
                         if assistant_access else (ACCESS_ALLOWED if allow_as_assistant_user else None))
    _sync_legacy_from_channels(contact)
    with _LOCK:
        contacts = _load_all(username, user_scope_id)
        contacts.append(contact)
        _save_all(contacts, username, user_scope_id)
    return _contact_ensure_channels(dict(contact))


def update_contact(
    contact_id: str,
    username: Optional[str] = None,
    user_scope_id: Optional[str] = None,
    **updates: Any,
) -> Optional[Dict[str, Any]]:
    """Update contact by id. Only provided fields are updated. 'channels' = list of {type, value}. Returns updated contact or None."""
    with _LOCK:
        contacts = _load_all(username, user_scope_id)
        for i, c in enumerate(contacts):
            if c.get("id") == contact_id:
                allowed = {
                    "name", "channels", "whatsapp_phone", "telegram_username", "telegram_user_id", "email",
                    "preferred_language", "how_to_address", "birthday", "notes", "allow_as_assistant_user",
                    "assistant_access", "status", "company", "role", "tags",
                }
                # The decision is resolved ONCE, before the field loop, because a caller may send
                # both spellings and the loop would otherwise let the later key win: the three-state
                # word is the decision itself, and the legacy bool speaks only when the word is
                # absent. Written through the one writer so the bool cannot drift away from the
                # word; an unknown word clears rather than inventing a state. The bool's True is a
                # grant and its False the withdrawal of a decision, never a veto (bool() over a
                # three-state string is how a denial turns into a grant, Rule 4.7).
                if "assistant_access" in updates:
                    apply_contact_access(contacts[i], updates["assistant_access"])
                elif "allow_as_assistant_user" in updates:
                    apply_contact_access(contacts[i],
                                         ACCESS_ALLOWED if bool(updates["allow_as_assistant_user"]) else None)
                for k, v in updates.items():
                    if k not in allowed or k in ("assistant_access", "allow_as_assistant_user"):
                        continue
                    if k == "channels":
                        contacts[i]["channels"] = _normalize_channels(v)
                        _sync_legacy_from_channels(contacts[i])
                    elif k == "tags":
                        # Before the generic None branch: a cleared tag list is [], never None.
                        contacts[i]["tags"] = _normalize_tags(v)
                    elif v is None or (isinstance(v, str) and not v.strip()):
                        contacts[i][k] = None
                    else:
                        contacts[i][k] = v.strip() if isinstance(v, str) else v
                if "channels" in updates:
                    _sync_legacy_from_channels(contacts[i])
                _save_all(contacts, username, user_scope_id)
                return _contact_ensure_channels(dict(contacts[i]))
    return None


def delete_contact(contact_id: str, username: Optional[str] = None, user_scope_id: Optional[str] = None) -> bool:
    """Delete contact by id. Returns True if deleted."""
    return delete_contacts([contact_id], username, user_scope_id) == 1


def delete_contacts(contact_ids: List[str], username: Optional[str] = None, user_scope_id: Optional[str] = None) -> int:
    """Delete several contacts in one load and one save. Ids that are not in this user's
    file are ignored, so a foreign id can neither delete nor reveal anything. Returns the
    number removed."""
    wanted = {str(i) for i in (contact_ids or []) if i}
    if not wanted:
        return 0
    with _LOCK:
        contacts = _load_all(username, user_scope_id)
        new_list = [c for c in contacts if c.get("id") not in wanted]
        removed = len(contacts) - len(new_list)
        if removed:
            _save_all(new_list, username, user_scope_id)
        return removed


_UNSET: Any = object()


def update_contacts_bulk(
    contact_ids: List[str],
    username: Optional[str] = None,
    user_scope_id: Optional[str] = None,
    *,
    status: Any = _UNSET,
    add_tags: Any = None,
    remove_tags: Any = None,
) -> int:
    """Set a status and/or add and remove tags on several contacts at once: one load, one
    save. `status` left unset changes nothing, None or "" clears it. Ids outside this user's
    file are ignored. Returns the number of records touched."""
    wanted = {str(i) for i in (contact_ids or []) if i}
    add = _normalize_tags(add_tags)
    remove = {t.lower() for t in _normalize_tags(remove_tags)}
    if not wanted or (status is _UNSET and not add and not remove):
        return 0
    touched = 0
    with _LOCK:
        contacts = _load_all(username, user_scope_id)
        for c in contacts:
            if c.get("id") not in wanted:
                continue
            if status is not _UNSET:
                c["status"] = (status.strip() if isinstance(status, str) else None) or None
            if add or remove:
                # Removal has the last word: a tag named in both lists ends up removed.
                merged = _normalize_tags(_normalize_tags(c.get("tags")) + add)
                c["tags"] = [t for t in merged if t.lower() not in remove]
            touched += 1
        if touched:
            _save_all(contacts, username, user_scope_id)
    return touched


def contact_created(contact: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """When and from where this record came: {"ts", "source"} from created_at/source when
    the record has them, else the OLDEST channel link (its linked_at, that channel as
    source), else None. Records made before these fields existed all carry a link, so the
    window, the tool and the timeline show a date for every contact in the book."""
    try:
        ts = float(contact.get("created_at") or 0)
    except (TypeError, ValueError):
        ts = 0.0
    if ts:
        return {"ts": ts, "source": (contact.get("source") or "manual").strip() or "manual"}
    oldest: Optional[Dict[str, Any]] = None
    for chan, link in (contact.get("links") or {}).items():
        if not isinstance(link, dict):
            continue
        try:
            linked = float(link.get("linked_at") or 0)
        except (TypeError, ValueError):
            linked = 0.0
        if linked and (oldest is None or linked < oldest["ts"]):
            oldest = {"ts": linked, "source": str(chan)}
    return oldest


# ── status, notes, events: the personal file grows into a small CRM ─────────────
#
# Record-internal: status, notes, events, the summary and the self view live INSIDE the
# contact record, so they inherit the store's isolation for free: the record sits in the
# file of one username or one scope (see _contacts_path), and none of these functions
# reads another file. The cross-store glances further down (calendar, timeline,
# statistics) read the SAME user's other stores, keyed by the same username and scope.

# The status is a free label; these are the suggestions a fresh contact book offers.
CONTACT_STATUS_DEFAULTS = ("lead", "in_contact", "customer", "archived")


def _find_index(contacts: List[Dict[str, Any]], contact_id: str) -> int:
    for i, c in enumerate(contacts):
        if c.get("id") == contact_id:
            return i
    return -1


def _field_values(
    username: Optional[str],
    user_scope_id: Optional[str],
    field: str,
    *,
    defaults: tuple = (),
    by_frequency: bool = False,
) -> List[str]:
    """The distinct values of one label field across this user's book: the defaults first,
    then every value in use, in first-seen order or most-frequent first. A list-valued
    field (tags) contributes each of its entries."""
    counts: Dict[str, int] = {}
    order: List[str] = []
    with _LOCK:
        for c in _load_all(username, user_scope_id):
            raw = c.get(field)
            values = raw if isinstance(raw, list) else [raw]
            for v in values:
                s = (str(v) if v is not None else "").strip()
                if not s:
                    continue
                if s not in counts:
                    order.append(s)
                counts[s] = counts.get(s, 0) + 1
    if by_frequency:
        order.sort(key=lambda s: -counts[s])
    out = list(defaults)
    for s in order:
        if s not in out:
            out.append(s)
    return out


def contact_status_values(username: Optional[str] = None, user_scope_id: Optional[str] = None) -> List[str]:
    """The suggestions for the status field: the defaults plus every status in use."""
    return _field_values(username, user_scope_id, "status", defaults=CONTACT_STATUS_DEFAULTS)


def contact_tag_values(username: Optional[str] = None, user_scope_id: Optional[str] = None) -> List[str]:
    """Every tag in use in this user's book, most frequent first (the suggestions behind the
    tag input and the bulk bar)."""
    return _field_values(username, user_scope_id, "tags", by_frequency=True)


def add_contact_note(
    contact_id: str,
    text: str,
    username: Optional[str] = None,
    user_scope_id: Optional[str] = None,
    *,
    source: str = "user",
) -> Optional[Dict[str, Any]]:
    """Append a dated note to a contact ("interested in feature X", "follow up next week").
    `source` says who wrote it, "user" or "agent". Returns the note, None for an unknown contact."""
    import time as _time
    body = (text or "").strip()
    if not body:
        return None
    note = {"id": str(uuid.uuid4()), "ts": _time.time(), "text": body[:4000], "source": (source or "user").strip() or "user"}
    with _LOCK:
        contacts = _load_all(username, user_scope_id)
        i = _find_index(contacts, contact_id)
        if i < 0:
            return None
        log = contacts[i].get("notes_log") if isinstance(contacts[i].get("notes_log"), list) else []
        log.append(note)
        contacts[i]["notes_log"] = log[-500:]
        _save_all(contacts, username, user_scope_id)
    return note


def delete_contact_note(contact_id: str, note_id: str, username: Optional[str] = None, user_scope_id: Optional[str] = None) -> bool:
    with _LOCK:
        contacts = _load_all(username, user_scope_id)
        i = _find_index(contacts, contact_id)
        if i < 0:
            return False
        log = contacts[i].get("notes_log") if isinstance(contacts[i].get("notes_log"), list) else []
        kept = [n for n in log if n.get("id") != note_id]
        if len(kept) == len(log):
            return False
        contacts[i]["notes_log"] = kept
        _save_all(contacts, username, user_scope_id)
        return True


def _event_from_store(ev: Dict[str, Any]) -> Dict[str, Any]:
    """A calendar event in the shape the contact book always handed out (id, ts, when_ts,
    title, source, note) plus the calendar's own fields, so every reader of the old record
    list keeps working and the newer ones can show the reminder, the mirror and the link."""
    return {
        "id": str(ev.get("id") or ""),
        "ts": float(ev.get("created_at") or 0),
        "when_ts": float(ev.get("start_ts") or 0),
        "title": str(ev.get("title") or ""),
        "source": "agent" if (ev.get("created_by") or "") == "agent" else "user",
        "note": (ev.get("description") or "").strip() or None,
        "end_ts": float(ev.get("end_ts") or ev.get("start_ts") or 0),
        "all_day": bool(ev.get("all_day")),
        "location": (ev.get("location") or "").strip(),
        "reminder_minutes": ev.get("reminder_minutes"),
        "account_id": ev.get("account_id"),
        "sync_state": ev.get("sync_state"),
        "link": ev.get("link"),
    }


def contact_events(contact: Dict[str, Any], username: Optional[str] = None,
                   user_scope_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """The contact's own appointments: the events of the user's calendar linked to this
    contact (vaf/core/calendar_store.py), oldest first, in the record shape (see
    _event_from_store). Reads nothing and creates nothing when the scope has no calendar
    on disk; a record that still carries a legacy `events` list (a book that never opened a
    calendar) answers from that list, so the pure readers work before and after the move."""
    from vaf.core import calendar_store as cal
    cid = str(contact.get("id") or "").strip()
    if not cid:
        return []
    try:
        if cal.store_exists(username, user_scope_id):
            rows = cal.store_for(username, user_scope_id).events_for_contact(cid)
            return sorted((_event_from_store(e) for e in rows), key=lambda e: e["when_ts"])
    except Exception:
        pass
    return [e for e in (contact.get("events") or []) if isinstance(e, dict)]


def add_contact_event(
    contact_id: str,
    title: str,
    when_ts: float,
    username: Optional[str] = None,
    user_scope_id: Optional[str] = None,
    *,
    source: str = "user",
    note: Optional[str] = None,
    reminder_minutes: Optional[int] = None,
    mirror: bool = True,
) -> Optional[Dict[str, Any]]:
    """Attach a dated appointment to a contact ("meeting 10 Sep 15:00"): an event of the
    user's calendar linked to the contact. `when_ts` is unix time; the caller resolves the
    user's timezone (see vaf.core.user_time). The reminder defaults to the user's calendar
    setting; `mirror=False` keeps the event out of the connected calendar. None when the
    contact is not in the caller's book (another scope's id is not found) or the input is
    empty. The calendar is touched outside the book's lock: the store keeps its own."""
    label = (title or "").strip()
    try:
        when = float(when_ts)
    except (TypeError, ValueError):
        return None
    if not label or when <= 0:
        return None
    if get_contact_by_id(contact_id, username, user_scope_id=user_scope_id) is None:
        return None
    from vaf.core import calendar_store as cal
    from vaf.core import calendar_sync
    from vaf.core.user_time import resolve_user_timezone_name
    scope = cal.scope_for(username, user_scope_id)
    store = cal.CalendarStore(scope)     # the first use creates the calendar and moves the book's legacy events into it
    extra: Dict[str, Any] = {}
    if reminder_minutes is not None:
        try:
            extra["reminder_minutes"] = max(0, int(reminder_minutes))
        except (TypeError, ValueError):
            pass
    account = calendar_sync.default_account_for(scope, store=store) if mirror else None
    ev = store.add_event(
        title=label[:500], start_ts=when, tz=resolve_user_timezone_name(username),
        description=(note or "").strip()[:2000], contact_ids=[str(contact_id)],
        created_by="agent" if (source or "").strip() == "agent" else "user",
        account_id=calendar_sync.account_id_of(account) if account else None, **extra,
    )
    calendar_sync.after_local_change(scope, ev.get("account_id"))
    return _event_from_store(ev)


def delete_contact_event(contact_id: str, event_id: str, username: Optional[str] = None, user_scope_id: Optional[str] = None) -> bool:
    """Remove one of the contact's appointments from the calendar. False when the contact is
    not in the caller's book or the event is not one of this contact's."""
    if get_contact_by_id(contact_id, username, user_scope_id=user_scope_id) is None:
        return False
    from vaf.core import calendar_store as cal
    from vaf.core import calendar_sync
    if not cal.store_exists(username, user_scope_id):
        # A book that never opened a calendar still carries its events in the record.
        with _LOCK:
            contacts = _load_all(username, user_scope_id)
            i = _find_index(contacts, contact_id)
            if i < 0:
                return False
            events = contacts[i].get("events") if isinstance(contacts[i].get("events"), list) else []
            kept = [e for e in events if e.get("id") != event_id]
            if len(kept) == len(events):
                return False
            contacts[i]["events"] = kept
            _save_all(contacts, username, user_scope_id)
            return True
    scope = cal.scope_for(username, user_scope_id)
    store = cal.CalendarStore(scope)
    ev = store.get_event(str(event_id or ""))
    if not ev or str(contact_id) not in (ev.get("contact_ids") or []):
        return False
    store.delete_event(ev["id"])
    mirrored = bool(ev.get("external_id") and ev.get("account_id"))
    calendar_sync.after_local_change(scope, ev.get("account_id") if mirrored else None)
    return True


def contact_summary(contact: Dict[str, Any], now_ts: Optional[float] = None, *,
                    events: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """What the agent and the dashboard want at a glance: status, when and where the last
    contact happened (the newest of all channel links), the next appointment, the newest
    notes. Pure: reads the record and the `events` the caller hands in (contact_events,
    the calendar's rows linked to this contact); without them the record's legacy list."""
    import time as _time
    now = float(now_ts if now_ts is not None else _time.time())
    last: Optional[Dict[str, Any]] = None
    for chan, link in (contact.get("links") or {}).items():
        if not isinstance(link, dict):
            continue
        try:
            ts = float(link.get("last_seen_ts") or 0)
        except (TypeError, ValueError):
            ts = 0.0
        if ts and (last is None or ts > last["ts"]):
            last = {"channel": chan, "ts": ts}
    source_events = events if events is not None else (contact.get("events") or [])
    events = [e for e in source_events if isinstance(e, dict)]
    upcoming = sorted((e for e in events if float(e.get("when_ts") or 0) >= now), key=lambda e: float(e.get("when_ts") or 0))
    notes = [n for n in (contact.get("notes_log") or []) if isinstance(n, dict)]
    return {
        "status": (contact.get("status") or "").strip() or None,
        "last_contact": last,
        "next_event": upcoming[0] if upcoming else None,
        "upcoming_events": upcoming[:10],
        # Newest first; two notes written within one clock tick (Windows' time.time() ticks
        # coarsely) carry the same ts, and the reversed input keeps the later one in front.
        "recent_notes": sorted(reversed(notes), key=lambda n: float(n.get("ts") or 0), reverse=True)[:5],
        "notes_count": len(notes),
    }


def contact_self_view(contact: Dict[str, Any], now_ts: Optional[float] = None, days: int = 30, *,
                      events: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """What a contact may learn about their OWN record while they talk to the agent in Front
    Office: name, channels, preferred language, how to address, birthday, and their own
    upcoming appointments (title and time only, next `days` days; `events` from
    contact_events, else the record's legacy list). Deliberately
    absent: the free-form notes, the dated notes log, status, tags, company and role. Those
    are the owner's remarks and classification of the person and stay with the owner; an
    event's note is an owner remark too and is projected away. Pure over the record."""
    import time as _time
    c = _contact_ensure_channels(contact)
    now = float(now_ts if now_ts is not None else _time.time())
    horizon = now + max(1, int(days)) * 86400
    upcoming: List[Dict[str, Any]] = []
    for e in contact_summary(c, now_ts=now, events=events).get("upcoming_events") or []:
        try:
            when = float(e.get("when_ts") or 0)
        except (TypeError, ValueError):
            continue
        if when and when <= horizon:
            upcoming.append({"title": str(e.get("title") or "").strip(), "when_ts": when})
    channels = [{"type": (ch.get("type") or "").strip().lower(), "value": (ch.get("value") or "").strip()}
                for ch in (c.get("channels") or []) if (ch.get("value") or "").strip()]
    return {
        "name": (c.get("name") or "").strip() or "Unknown",
        "channels": channels,
        "preferred_language": (c.get("preferred_language") or "").strip() or None,
        "how_to_address": (c.get("how_to_address") or "").strip() or None,
        "birthday": (c.get("birthday") or "").strip() or None,
        "upcoming_events": upcoming,
    }


def format_contact_self_view(view: Dict[str, Any]) -> str:
    """The contact block the Front Office prompt carries, from contact_self_view."""
    from datetime import datetime
    lines = [f"Contact: {view.get('name') or 'Unknown'}", "Channels"]
    labels = {"whatsapp": "Phone (used as WhatsApp)", "phone": "Phone (used as WhatsApp)",
              "telegram": "Telegram", "email": "Email", "discord": "Discord"}
    for ch in view.get("channels") or []:
        label = labels.get(ch.get("type") or "")
        if label and ch.get("value"):
            lines.append(f"  {label}: {ch['value']}")
    lines.append("Personal file")
    if view.get("preferred_language"):
        lines.append(f"  Language: {view['preferred_language']}")
    if view.get("how_to_address"):
        lines.append(f"  How to address: {view['how_to_address']}")
    if view.get("birthday"):
        lines.append(f"  Birthday: {view['birthday']}")
    lines.append("Upcoming with the owner (the contact may ask about these)")
    events = view.get("upcoming_events") or []
    for e in events:
        try:
            when = datetime.fromtimestamp(float(e.get("when_ts") or 0)).strftime("%Y-%m-%d %H:%M")
        except (TypeError, ValueError, OSError, OverflowError):
            continue
        lines.append(f"  {when} {e.get('title') or ''}".rstrip())
    if not events:
        lines.append("  (none)")
    return "\n".join(lines)


# ── cross-store glances: what the user's other stores know about this person ────
#
# Best-effort by design: each source sits in its own try/except and a missing store
# answers nothing instead of being created. Every read is keyed by the caller's own
# username and user_scope_id, the same pair that picks the store FILE, so a tenant sees
# only their own calendar, messages and mail. Two named boundaries: Discord
# rows are written under the literal admin identity (discord_bridge stores with
# username "admin" and no scope), so the discord lane runs for the local admin only; and a
# legacy per-username caller (username, no scope) reaches the legacy mail store only, the
# rule vaf/mail/tool_bridge.messages_for_address_merged enforces.

def contact_calendar_events(
    contact: Dict[str, Any],
    username: Optional[str] = None,
    user_scope_id: Optional[str] = None,
    days: int = 30,
) -> List[Dict[str, Any]]:
    """Upcoming events of the user's calendar that mention this contact (name or one of its
    addresses in the title or description) without being linked to it; the linked ones are
    the contact's own (contact_events). A store query, offline; empty when the scope has no
    calendar on disk (nothing is created), when the contact has nothing to match by, or
    when the lookup fails. Each hit: id, summary, start and end (ISO in the user's zone, a
    date for an all-day event), all_day, link, account_id, source."""
    try:
        from datetime import datetime, timezone
        from zoneinfo import ZoneInfo
        from vaf.core import calendar_store as cal
        from vaf.core.user_time import resolve_user_timezone_name
        if not cal.store_exists(username, user_scope_id):
            return []
        needles = [s.lower() for s in [contact.get("name") or ""] + _contact_email_values(contact) if (s or "").strip()]
        if not needles:
            return []
        import time as _time
        now = _time.time()
        store = cal.store_for(username, user_scope_id)
        hits = store.search_events(needles, now, now + max(1, int(days)) * 86400)
        cid = str(contact.get("id") or "")
        tz_name = resolve_user_timezone_name(username)
        out: List[Dict[str, Any]] = []
        for e in hits:
            if cid and cid in (e.get("contact_ids") or []):
                continue
            try:
                zone = ZoneInfo(str(e.get("tz") or tz_name or "UTC"))
            except Exception:
                zone = timezone.utc
            if e.get("all_day"):
                start, end = e.get("start_date"), e.get("end_date")
            else:
                start = datetime.fromtimestamp(float(e["start_ts"]), zone).isoformat()
                end = datetime.fromtimestamp(float(e["end_ts"]), zone).isoformat()
            out.append({"id": e.get("id"), "summary": e.get("title") or "", "start": start, "end": end,
                        "all_day": bool(e.get("all_day")), "link": e.get("link"), "account_id": e.get("account_id"),
                        "source": e.get("source")})
        return out
    except Exception:
        return []


TIMELINE_KINDS = ("message", "mail", "note", "event", "created")
_MESSAGE_CHANNELS = CHAT_CHANNELS


def _timeline_sort_key(item: Dict[str, Any]) -> tuple:
    return (float(item.get("ts") or 0), str(item.get("kind") or ""), str(item.get("id") or ""))


def encode_timeline_cursor(item: Dict[str, Any]) -> str:
    """An opaque page marker: the sort key of the last item shown, URL-safe."""
    import base64
    import json as _json
    raw = _json.dumps(list(_timeline_sort_key(item)), separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_timeline_cursor(cursor: Optional[str]) -> Optional[tuple]:
    """The sort key a cursor encodes, or None for an empty or unreadable cursor (page one)."""
    import base64
    import json as _json
    s = (cursor or "").strip()
    if not s:
        return None
    try:
        raw = base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
        ts, kind, ident = _json.loads(raw.decode("utf-8"))
        return (float(ts), str(kind), str(ident))
    except Exception:
        return None


def message_channel_username(channel: str, username: Optional[str]) -> str:
    # discord_bridge writes every row as username "admin"; the rows sit in the admin's file,
    # which the local admin caller reads anyway, so the row filter has to use the same name.
    return "admin" if channel == "discord" else ((username or "").strip() or "admin")


def contact_timeline(
    contact: Dict[str, Any],
    username: Optional[str] = None,
    user_scope_id: Optional[str] = None,
    *,
    limit: int = 50,
    cursor: Optional[str] = None,
    kinds: Optional[Any] = None,
    lid_map: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Everything the user's stores hold about this person, newest first, as one list:
    {"items": [...], "next_cursor": str | None}. Item: {"kind": message | mail | note |
    event | created, "id", "ts", "channel", "direction": in | out | None, "title", "body",
    "source", "ref": {...}}.

    Sources: the record's notes_log (note) and events (event, at the moment it was
    attached; ref.when_ts is the appointment), the record's own creation (created, from
    contact_created), the message store per endpoint per channel (message; deleted
    tombstones skipped; ref.chat_id lets a window jump into the chat), and the mail stores
    per address (mail; direction from headers, see messages_for_address_merged). Every
    source is best-effort on its own, so a broken mail engine never empties the messages.

    Paging: the cursor is the sort key (ts, kind, id) of the last item shown. Every store
    source is asked for limit + 1 rows at or before the cursor's ts (inclusive, so a second
    shared by several items is never skipped), the merge drops what sorts at or above the
    cursor, and next_cursor is set when more than limit items remain OR a store source
    returned as many rows as it was asked for (it may hold older ones). More than limit + 1
    rows within one and the same second is the one case that can lose rows; message stores
    do not produce it. `kinds` narrows the sources (a tab), so a notes-only view opens no
    message store."""
    limit = max(1, min(int(limit or 50), 200))
    want = set(TIMELINE_KINDS) if not kinds else {str(k).strip().lower() for k in kinds}
    cursor_key = decode_timeline_cursor(cursor)
    before_ts = cursor_key[0] if cursor_key else None
    per_source = limit + 1
    truncated = False
    items: List[Dict[str, Any]] = []

    def _keep(ts: Any) -> bool:
        try:
            t = float(ts or 0)
        except (TypeError, ValueError):
            return False
        return bool(t) and (before_ts is None or t <= before_ts)

    if "note" in want:
        for n in (contact.get("notes_log") or []):
            if isinstance(n, dict) and _keep(n.get("ts")):
                items.append({"kind": "note", "id": str(n.get("id") or ""), "ts": float(n["ts"]), "channel": None,
                              "direction": None, "title": None, "body": str(n.get("text") or ""),
                              "source": n.get("source") or "user", "ref": {"note_id": n.get("id")}})
    if "event" in want:
        for e in contact_events(contact, username, user_scope_id):
            if isinstance(e, dict) and _keep(e.get("ts")):
                items.append({"kind": "event", "id": str(e.get("id") or ""), "ts": float(e["ts"]), "channel": None,
                              "direction": None, "title": str(e.get("title") or ""), "body": str(e.get("note") or ""),
                              "source": e.get("source") or "user",
                              "ref": {"event_id": e.get("id"), "when_ts": e.get("when_ts")}})
    if "created" in want:
        created = contact_created(contact)
        if created and _keep(created["ts"]):
            link = (contact.get("links") or {}).get(created["source"]) if isinstance(contact.get("links"), dict) else None
            shown = (link or {}).get("display_name") if isinstance(link, dict) else None
            items.append({"kind": "created", "id": "created", "ts": float(created["ts"]), "channel": None,
                          "direction": None, "title": (str(shown).strip() or None) if shown else None,
                          "body": created["source"], "source": created["source"], "ref": {"source": created["source"]}})

    # The LID bindings of this account's own lane count too: its messages to a LID-addressed
    # person sit under that LID in its own store.
    if lid_map is None:
        lid_map = whatsapp_lid_map(user_scope_id)
    endpoints = contact_endpoints(contact, with_lids=True, lid_map=lid_map) if ({"message", "mail"} & want) else {}

    if "message" in want:
        for chan in _MESSAGE_CHANNELS:
            keys = endpoints.get(chan) or []
            if not keys:
                continue
            if chan == "discord" and not is_local_admin_caller(username, user_scope_id):
                continue
            try:
                from vaf.core.channel_message_store import get_chat_messages, store_exists
                if not store_exists(username, user_scope_id):
                    continue
                row_user = message_channel_username(chan, username)
                # A LID key reads its number's rows as well (`get_chat_messages` resolves it),
                # so the same stored row can come back under two keys: one item per row, named
                # by the key it is stored under.
                seen_rows = set()
                for key in keys:
                    rows = get_chat_messages(row_user, key, limit=per_source, user_scope_id=user_scope_id,
                                             channel=chan, before_ts=before_ts)
                    truncated = truncated or len(rows) >= per_source
                    for row in rows:
                        if (row.get("content_type") or "text") == "deleted" or not _keep(row.get("ts")):
                            continue
                        direction = "out" if (row.get("direction") or "in") == "out" else "in"
                        # The store's message_id is unique per row, so two messages in the same
                        # second stay two items (and two page keys); a row without one, which
                        # the store never produces, falls back to time and direction.
                        ident = str(row.get("message_id") or "").strip() or f"{float(row['ts']):.3f}:{direction}"
                        stored_key = str(row.get("chat_id") or key)
                        if (stored_key, ident, direction) in seen_rows:
                            continue
                        seen_rows.add((stored_key, ident, direction))
                        items.append({"kind": "message", "id": f"{chan}:{stored_key}:{ident}",
                                      "ts": float(row["ts"]), "channel": chan, "direction": direction, "title": None,
                                      "body": str(row.get("body") or ""), "source": "agent" if direction == "out" else None,
                                      "ref": {"chat_id": row.get("chat_id") or key, "content_type": row.get("content_type") or "text"}})
            except Exception as e:
                logger.debug("contact_timeline: %s lane skipped: %s", chan, e)

    if "mail" in want:
        for addr in endpoints.get("email") or []:
            try:
                from vaf.mail.tool_bridge import messages_for_address_merged
                rows = messages_for_address_merged(addr, before_ts, per_source, username, user_scope_id)
                truncated = truncated or len(rows) >= per_source
                for row in rows:
                    if not _keep(row.get("ts")):
                        continue
                    items.append({"kind": "mail", "id": f"mail:{row.get('account_id') or ''}:{row.get('message_id') or ''}",
                                  "ts": float(row["ts"]), "channel": "email", "direction": row.get("direction") or "in",
                                  "title": str(row.get("subject") or ""), "body": str(row.get("snippet") or ""),
                                  "source": None,
                                  "ref": {"account_id": row.get("account_id"), "folder": row.get("folder"),
                                          "message_id": row.get("message_id"), "from": row.get("from"), "to": row.get("to")}})
            except Exception as e:
                logger.debug("contact_timeline: mail lane skipped for one address: %s", e)

    if cursor_key is not None:
        items = [it for it in items if _timeline_sort_key(it) < cursor_key]
    items.sort(key=_timeline_sort_key, reverse=True)
    page = items[:limit]
    next_cursor = encode_timeline_cursor(page[-1]) if page and (len(items) > limit or truncated) else None
    return {"items": page, "next_cursor": next_cursor}


def contact_activity_stats(
    contact: Dict[str, Any],
    username: Optional[str] = None,
    user_scope_id: Optional[str] = None,
    *,
    lid_map: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """The key figures over a person's stored messages: {"messages", "from_agent",
    "first_ts", "last_ts", "by_channel": {channel: chat_stats}}. first_ts is the oldest
    STORED message (history loads on demand), so the window labels it as such; the true
    first-seen date is contact_created. Same channel and identity rules as contact_timeline."""
    out: Dict[str, Any] = {"messages": 0, "from_agent": 0, "first_ts": None, "last_ts": None, "by_channel": {}}
    if lid_map is None:
        lid_map = whatsapp_lid_map(user_scope_id)
    endpoints = contact_endpoints(contact, with_lids=True, lid_map=lid_map)
    for chan in _MESSAGE_CHANNELS:
        keys = endpoints.get(chan) or []
        if not keys or (chan == "discord" and not is_local_admin_caller(username, user_scope_id)):
            continue
        try:
            from vaf.core.channel_message_store import chat_stats
            s = chat_stats(message_channel_username(chan, username), keys, user_scope_id=user_scope_id, channel=chan)
        except Exception as e:
            logger.debug("contact_activity_stats: %s lane skipped: %s", chan, e)
            continue
        if not s.get("count"):
            continue
        out["by_channel"][chan] = s
        out["messages"] += int(s["count"])
        out["from_agent"] += int(s.get("out_count") or 0)
        for bound, pick in (("first_ts", min), ("last_ts", max)):
            if s.get(bound) is not None:
                out[bound] = float(s[bound]) if out[bound] is None else pick(out[bound], float(s[bound]))
    return out


def find_contact_by_phone(phone: str, username: Optional[str] = None, user_scope_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The contact carrying this phone number on any phone/WhatsApp channel, regardless of
    the owner's decision about them (`contact_access` answers that separately). Canonical
    digit match, so 0152... and +49152... are one number."""
    norm = _phone_digits_canonical(phone or "")
    if not norm:
        return None
    with _LOCK:
        for c in _load_all(username, user_scope_id):
            for p in _contact_whatsapp_values(c):
                if _phone_digits_canonical(p) == norm:
                    return _contact_ensure_channels(dict(c))
    return None


def _looks_like_a_number(name: str) -> bool:
    digits = "".join(ch for ch in (name or "") if ch.isdigit())
    return bool(digits) and len(digits) >= 7 and len(digits) >= len((name or "").replace(" ", "").lstrip("+")) - 2


def sync_channel_contacts(
    channel: str,
    entries: List[Dict[str, Any]],
    username: Optional[str] = None,
    user_scope_id: Optional[str] = None,
) -> Dict[str, int]:
    """Fold what a messaging channel knows about people into the contact book.

    One entry per person: {"endpoint": E.164 phone, "display_name": the name the channel
    shows, "last_seen_ts": unix time of the newest message}. Rules, in this order:
      * an entry without a name is skipped: a bare number is not a contact yet, it is a
        chat, and the WhatsApp window already lists those;
      * the endpoint is matched against every phone/WhatsApp channel value of every
        contact (canonical digits); a match records the link on that contact and fills
        its name only when the contact had none or was named after its number;
      * no match creates the contact with the channel's name and the number as a
        `whatsapp` channel;
      * no decision about the person is ever written: whether they may reach the assistant
        stays the user's own answer in the contact book, and a synced record carries none
        (which is why a record without one means "nobody decided", not "refused").
    The link itself is `links[channel] = {endpoint, display_name, last_seen_ts, linked_at}`,
    the field the dashboard's channel icon and "last contact via" line read. One load,
    one save. Returns {"created": n, "linked": n, "skipped": n}."""
    import time as _time
    chan = (channel or "").strip().lower()
    out = {"created": 0, "linked": 0, "skipped": 0}
    if chan not in CHANNEL_TYPES or not entries:
        return out
    with _LOCK:
        contacts = _load_all(username, user_scope_id)
        by_digits: Dict[str, Dict[str, Any]] = {}
        for c in contacts:
            for p in _contact_whatsapp_values(c):
                key = _phone_digits_canonical(p)
                if key and key not in by_digits:
                    by_digits[key] = c
        changed = False
        for e in entries:
            endpoint = str((e or {}).get("endpoint") or "").strip()
            name = str((e or {}).get("display_name") or "").strip()
            key = _phone_digits_canonical(endpoint)
            if not key or not name or _looks_like_a_number(name):
                out["skipped"] += 1
                continue
            try:
                seen = float((e or {}).get("last_seen_ts") or 0) or None
            except (TypeError, ValueError):
                seen = None
            link = {"endpoint": endpoint if endpoint.startswith("+") else "+" + key,
                    "display_name": name, "last_seen_ts": seen}
            existing = by_digits.get(key)
            if existing is not None:
                links = existing.get("links") if isinstance(existing.get("links"), dict) else {}
                prev = links.get(chan) if isinstance(links.get(chan), dict) else {}
                if prev.get("display_name") == name and (prev.get("last_seen_ts") or 0) >= (seen or 0):
                    continue
                link["linked_at"] = prev.get("linked_at") or _time.time()
                if prev.get("last_seen_ts") and (seen or 0) < float(prev["last_seen_ts"]):
                    link["last_seen_ts"] = prev["last_seen_ts"]
                links[chan] = link
                existing["links"] = links
                if not (existing.get("name") or "").strip() or _looks_like_a_number(existing.get("name") or ""):
                    existing["name"] = name
                out["linked"] += 1
                changed = True
                continue
            link["linked_at"] = _time.time()
            contact: Dict[str, Any] = {
                "id": str(uuid.uuid4()),
                "name": name,
                "channels": [{"type": "whatsapp" if chan == "whatsapp" else chan, "value": link["endpoint"]}],
                "whatsapp_phone": None, "telegram_username": None, "telegram_user_id": None, "email": None,
                "preferred_language": None, "how_to_address": None, "birthday": None, "notes": None,
                "allow_as_assistant_user": False,
                "company": None, "role": None, "tags": [],
                "source": chan, "created_at": link["linked_at"],
                "links": {chan: link},
            }
            _sync_legacy_from_channels(contact)
            contacts.append(contact)
            by_digits[key] = contact
            out["created"] += 1
            changed = True
        if changed:
            _save_all(contacts, username, user_scope_id)
    return out


# ── may this person reach the assistant: three answers, not two ────────────────
#
# `allow_as_assistant_user` is a plain bool, and its False meant two different things: "the
# owner switched this person off" and "nobody ever decided". They are not the same, and the
# difference is the whole rule: a DENIED contact is never answered, even
# on an open channel; an ALLOWED contact is answered on every channel where they have an
# endpoint, even with the channel closed; a contact nobody decided about is answered only
# while that channel stands open to new senders.
#
# Reading two states where three exist is how a guard goes quietly wrong, so there is ONE
# reader and ONE writer, and every other site asks them. The old bool is still written, so a
# record stays readable by anything that has not been converted, and an old record is read
# through the same door: True means allowed, False means nobody decided (the channel sync
# wrote that False for every named chat, so treating it as a denial would silence people the
# owner never touched).

ACCESS_ALLOWED = "allowed"
ACCESS_DENIED = "denied"
ACCESS_VALUES = (ACCESS_ALLOWED, ACCESS_DENIED)


def contact_access(contact: Optional[Dict[str, Any]]) -> Optional[str]:
    """`"allowed"`, `"denied"`, or None when nobody has decided about this person."""
    if not isinstance(contact, dict):
        return None
    raw = str(contact.get("assistant_access") or "").strip().lower()
    if raw in ACCESS_VALUES:
        return raw
    return ACCESS_ALLOWED if contact.get("allow_as_assistant_user") else None


def apply_contact_access(contact: Dict[str, Any], access: Optional[str]) -> Dict[str, Any]:
    """Write a decision into a record (in place) and keep the old bool in step. `None` clears
    the decision back to "nobody decided", which is what a person un-deciding looks like."""
    value = str(access or "").strip().lower()
    if value not in ACCESS_VALUES:
        contact.pop("assistant_access", None)
        contact["allow_as_assistant_user"] = False
        return contact
    contact["assistant_access"] = value
    contact["allow_as_assistant_user"] = value == ACCESS_ALLOWED
    return contact


def get_contacts_allowing_assistant(username: Optional[str] = None, user_scope_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Contacts the owner ALLOWED to reach the assistant, for the bridges' checks. Read through
    `contact_access`, so a record that predates the third state is understood the same way."""
    with _LOCK:
        return [dict(c) for c in _load_all(username, user_scope_id)
                if contact_access(c) == ACCESS_ALLOWED]


def get_contacts_denied_assistant(username: Optional[str] = None, user_scope_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Contacts the owner explicitly switched OFF. Their veto holds on every channel, open or
    closed, which is why they are their own list rather than "everyone who is not allowed"."""
    with _LOCK:
        return [dict(c) for c in _load_all(username, user_scope_id)
                if contact_access(c) == ACCESS_DENIED]


# ── endpoints: where a contact's messages live ──────────────────────────────────
#
# The message store keys a chat by channel-specific ids: "+<E.164 digits>" for WhatsApp,
# the numeric chat id for Telegram, the numeric user id for Discord; mail is keyed by
# address. A contact record holds the values a person typed or a channel synced, in
# whatever notation. These two functions are the one place that turns a record into store
# keys, so the dashboard, the bridge, the cross-chat filter and the timeline never build
# a key by hand again.

def whatsapp_lid_map(user_scope_id: Optional[str] = None, *,
                     whatsapp_config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The LID -> number map one account's WhatsApp lane reads: the installation's shared map
    (`whatsapp_config.lid_to_e164`), overlaid with what WhatsApp told that account's own bridge
    (`lid_learned_by_scope[user_scope_id]`, `learn_whatsapp_lid`), overlaid with the account's
    own assignments (`lid_to_e164_by_scope[user_scope_id]`). Without a scope it is the shared
    map alone. A shape that is not a dict counts as empty; values come back as stored.

    The ONE reader of both maps: the bridge's inbound and send paths, the store's LID lookup,
    the contact lookup, the inbox and the dashboard all ask here, so the scope rule holds in
    every one of them at once. The shared map applies to every account, which is why only an
    admin's assignment and what an admin's own bridge learned are written there; anybody
    else's assignment or learned pair lands in their own maps and acts on their own lane only.
    A learned pair is no less the account's word than an assignment: WhatsApp also passes on
    what that account's phone has in its address book. Measured on the
    single map this replaced: a non-admin bound a LID to the admin's own number, the admin's
    bridge answered that sender as the admin, and every send to the admin's number went to it.

    The order is oldest to newest (`bind_whatsapp_lid`), the account's own bindings last, so
    the account's own assignment is the one a send picks (`newest_lid_for_digits`).

    `whatsapp_config`: the block to read, for a writer that holds it; the stored one otherwise."""
    wc = whatsapp_config
    if wc is None:
        try:
            from vaf.core.config import Config
            wc = Config.get("whatsapp_config") or {}
        except Exception:
            return {}
    if not isinstance(wc, dict):
        return {}
    shared = wc.get("lid_to_e164")
    out: Dict[str, Any] = dict(shared) if isinstance(shared, dict) else {}
    scope = str(user_scope_id or "").strip()
    if scope:
        for key in ("lid_learned_by_scope", "lid_to_e164_by_scope"):
            own = _lid_map_of(wc, key, scope)
            for lid in own:
                out.pop(lid, None)
            out.update(own)
    return out


def _lid_map_of(whatsapp_config: Dict[str, Any], key: str, scope: str) -> Dict[str, Any]:
    """One account's own map under a per-scope key of `whatsapp_config`; {} for another shape."""
    by_scope = whatsapp_config.get(key)
    own = by_scope.get(scope) if isinstance(by_scope, dict) else None
    return own if isinstance(own, dict) else {}


# How many pairs one account's bridge may have learned; past it the oldest goes. The account's
# own assignments are a map of their own (capped where they are made) and are never dropped.
LEARNED_LIDS_PER_ACCOUNT = 1000


def learn_whatsapp_lid(lid: str, phone: str, user_scope_id: Optional[str]) -> bool:
    """Remember the pair WhatsApp told this account's bridge, as the newest LID of its number;
    whether anything was written. An admin's goes into the shared map, anybody else's (and that
    of an account whose role cannot be read) into their own (`whatsapp_lid_map` says why).

    An admin can have learned pairs in its own map as well, from before it became one or from a
    moment its role could not be read (`share_whatsapp_lid` says what happens to them).

    A pair that already is the newest of its number there writes nothing and takes no lock: this
    runs for every message from a LID."""
    from vaf.core.config import Config, is_admin_account
    lid, number = whatsapp_lid_key(lid), whatsapp_store_key(phone)
    if not lid or not number or lid == f"{number[1:]}@lid":
        return False
    scope = str(user_scope_id or "").strip()
    known = Config.get("whatsapp_config")
    known = known if isinstance(known, dict) else {}
    # The shared map says it. Not so when a map of the account's own does: an admin's pair is still
    # to be shared then, and an assignment is not what WhatsApp said.
    if (_is_newest_lid(whatsapp_lid_map(scope), lid, number)
            and not any(lid in _lid_map_of(known, key, scope)
                        for key in ("lid_learned_by_scope", "lid_to_e164_by_scope"))):
        return False
    shared = is_admin_account(scope)
    if not shared and not scope:
        return False

    def learned(wc: Dict[str, Any]) -> Dict[str, Any]:
        if shared:
            return share_whatsapp_lid(wc, lid, number, scope)
        own = _lid_map_of(wc, "lid_learned_by_scope", scope)
        if _is_newest_lid(own, lid, number):
            return wc
        return _with_own_lids(wc, "lid_learned_by_scope", scope, bind_whatsapp_lid(own, lid, number))

    if learned(known) is known:
        return False
    with Config._locked():
        config = Config.load()
        stored = config.get("whatsapp_config")
        stored = stored if isinstance(stored, dict) else {}
        changed = learned(stored)
        if changed is stored:
            return False
        config["whatsapp_config"] = changed
        Config.save(config)
    return True


def share_whatsapp_lid(whatsapp_config: Dict[str, Any], lid: str, number: str,
                       user_scope_id: Optional[str], *, assigned: bool = False) -> Dict[str, Any]:
    """`whatsapp_config` with a pair an admin heard (or `assigned` by hand) as the newest of its
    number in the shared map, for every account and for the admin itself; the same object when
    nothing changes. The caller holds the config lock from its load to its save.

    The admin may hold a map of its own from before it became one, and for its own lane that map
    outranks the shared one. This LID leaves it, whatever number it stood for there. The other LIDs
    of the number stay, because messages are stored under them and belong in the person's chat;
    since one of those would then be the one a send picks, the pair goes in behind them as well.
    They are not moved to the shared map: they are one account's word from a time it could only
    speak for itself, and must not act on anybody else. An assignment by hand goes through the
    account's earlier assignments too, which outrank everything it heard."""
    out = dict(whatsapp_config)
    shared = whatsapp_config.get("lid_to_e164")
    changed = not _is_newest_lid(shared, lid, number)
    if changed:
        out["lid_to_e164"] = bind_whatsapp_lid(shared, lid, number)
    scope = str(user_scope_id or "").strip()
    keys = ("lid_learned_by_scope", "lid_to_e164_by_scope") if assigned else ("lid_learned_by_scope",)
    for key in keys:
        own = _lid_map_of(whatsapp_config, key, scope)
        kept = {k: v for k, v in own.items() if k != lid}
        if newest_lid_for_digits(number[1:], kept):
            kept = own if _is_newest_lid(own, lid, number) else bind_whatsapp_lid(kept, lid, number)
        if list(kept.items()) != list(own.items()):     # a new order is equal to `!=` on dicts
            out, changed = _with_own_lids(out, key, scope, kept), True
    return out if changed else whatsapp_config


def _with_own_lids(whatsapp_config: Dict[str, Any], key: str, scope: str,
                   own: Dict[str, Any]) -> Dict[str, Any]:
    """A copy of `whatsapp_config` with one account's own map under `key` replaced. Of what a
    bridge learned the oldest goes at the limit, an assignment never."""
    if key == "lid_learned_by_scope":
        own = dict(list(own.items())[max(0, len(own) - LEARNED_LIDS_PER_ACCOUNT):])
    by_scope = whatsapp_config.get(key)
    return {**whatsapp_config, key: {**(by_scope if isinstance(by_scope, dict) else {}), scope: own}}


def _is_newest_lid(lid_map: Any, lid: str, number: str) -> bool:
    """Whether the map says `lid` is `number`, and has no newer LID for it."""
    return (isinstance(lid_map, dict) and lid_map.get(lid) == number
            and newest_lid_for_digits(number[1:], lid_map) == lid)


def bind_whatsapp_lid(lid_map: Any, lid: str, phone: str) -> Dict[str, Any]:
    """A copy of a stored LID map with `lid` bound to `phone` as its LAST entry. The place is
    the meaning: a number can collect several LIDs, and the last one is the one it uses now
    (`newest_lid_for_digits`)."""
    out = dict(lid_map) if isinstance(lid_map, dict) else {}
    out.pop(lid, None)
    out[lid] = phone
    return out


def newest_lid_for_digits(digits: str, lid_map: Optional[Dict[str, Any]]) -> str:
    """The LID a send to this canonical number goes to: the newest of the ones the map binds to
    it (`bind_whatsapp_lid`), or "". WhatsApp sends "<number>@lid" at times; an id whose digits
    are the number's is no LID, nor is one that is not digits, and neither is answered."""
    for lid in reversed(_lid_keys_for_digits([digits], lid_map)):
        if whatsapp_lid_key(lid) == lid and lid != f"{digits}@lid":
            return lid
    return ""


def _lid_keys_for_digits(digit_keys: List[str], lid_map: Optional[Dict[str, Any]]) -> List[str]:
    """The "<lid>@lid" jids whose mapped number is one of these canonical digit strings.
    Agent-sent messages to a LID-addressed account are stored under the raw lid jid, so a
    person's messages can sit under two keys; the persisted LID map joins them. Without a
    `lid_map` the shared map is read (`whatsapp_lid_map(None)`).

    NAMED BOUNDARY, cost: one canonicalisation per map entry, linear in the map. Measured over
    a merged map: about 15 ms at 10,000 entries and 150 ms at 100,000 (the dict copy in
    `whatsapp_lid_map` is 0.08 ms and 1.6 ms of that). It runs once per send in the serial,
    network-bound sender thread; the suffix matcher it replaced did the same digit work per
    entry. Real maps hold tens to low thousands of entries and an account's own two maps are
    capped at 1000 each, so no index is kept; one keyed by canonical digits is the fix if a map ever
    grows past that."""
    if lid_map is None:
        lid_map = whatsapp_lid_map(None)
    if not isinstance(lid_map, dict) or not lid_map:
        return []
    wanted = set(digit_keys)
    out: List[str] = []
    for lid, e164 in lid_map.items():
        lid_s = str(lid or "").strip()
        # A number is a string (an int from a hand edit reads the same); anything else is
        # not a number, whatever digits its printed form carries.
        if not lid_s.endswith("@lid") or isinstance(e164, bool) or not isinstance(e164, (str, int)):
            continue
        if phone_digits_canonical(str(e164)) in wanted and lid_s not in out:
            out.append(lid_s)
    return out


def whatsapp_chat_keys(chat_id: str, user_scope_id: Optional[str] = None) -> List[str]:
    """Every key one WhatsApp person's messages can sit under in this account's store: the number
    first, then the LIDs its LID map (`whatsapp_lid_map`) binds to it, from either side. A
    value that is neither a number nor a mapped LID is its own only key."""
    cid = str(chat_id or "").strip()
    lid_map = whatsapp_lid_map(user_scope_id)
    number = whatsapp_store_key(str(lid_map.get(whatsapp_lid_key(cid)) or "") if whatsapp_lid_key(cid)
                                else cid if cid.startswith("+") else "")
    if not number:
        return [chat_id]
    keys = [number, *_lid_keys_for_digits([number[1:]], lid_map)]
    return keys if cid in keys else [*keys, chat_id]


def whatsapp_send_jid(value: str, user_scope_id: Optional[str] = None, *,
                      lid_map: Optional[Dict[str, Any]] = None) -> str:
    """The JID a WhatsApp send to this number goes to, or "" when the number is unusable.
    The ONE number path of every outbound WhatsApp lane: the agent's `send_whatsapp`, the
    dashboard routes, the bridge's name pass and the registered main-user number.

    `shown_text.phone_digits` first (only ASCII digits, a leading ``+`` and the separators
    the cards drop), then `phone_digits_canonical` (the contact book's reading: ``0176 ...``
    and ``0049 176 ...`` become ``49176...``), then 7 to 15 digits, then the newest LID of the
    account's map (`whatsapp_lid_map(user_scope_id)`, or `lid_map` when the caller has it) by
    EXACT canonical number (`newest_lid_for_digits`), else
    ``<digits>@s.whatsapp.net``. Measured on the copies this replaced: they kept every
    character whose ``isdigit()`` is true (an Arabic-Indic seven landed in the JID), joined
    the digits around text (``+491761234567 ext 99`` dialled ``49176123456799``), sent
    ``0176 1234567`` to ``01761234567`` or ``1761234567`` (no WhatsApp ID starts with 0 and
    the second is another number), and matched the LID map by suffix in both directions, so
    ``+34917612345`` reached the LID of ``+4917612345``.

    NAMED BOUNDARY: the inbound readers (`whatsapp_bridge._jid_to_e164`,
    `whatsapp_routes._jid_to_phone`) ask `whatsapp_jid_digits`, not this function: they read
    JIDs WhatsApp sends, never typed text. The session key (`whatsapp_bridge._normalize_phone`)
    stays as it is; rewriting it would split every existing chat session in two."""
    from vaf.core.shown_text import phone_digits
    plain = phone_digits(value)
    if plain is None:
        return ""
    digits = phone_digits_canonical(plain)
    if not digits or len(digits) < 7 or len(digits) > 15:
        return ""
    if lid_map is None:
        lid_map = whatsapp_lid_map(user_scope_id)
    return newest_lid_for_digits(digits, lid_map) or f"{digits}@s.whatsapp.net"


def contact_endpoints(
    contact: Dict[str, Any],
    *,
    with_lids: bool = False,
    lid_map: Optional[Dict[str, Any]] = None,
) -> Dict[str, List[str]]:
    """The store keys of one contact per channel: {"whatsapp": ["+4917..."], "telegram":
    ["12345"], "discord": ["9876"], "email": ["bob@example.com"]}.

    WhatsApp keys come from whatsapp_store_key over every phone/WhatsApp value; with
    with_lids=True the "<lid>@lid" jids mapped to the same number are appended (the
    timeline and statistics want both keys, the dashboard's phone lists do not). Telegram
    keeps numeric values only: an "@username" cannot be matched to a stored chat id.
    Addresses are lowercased. Pure over the record, apart from the optional config read
    for the lid map (pass lid_map to avoid it)."""
    c = _contact_ensure_channels(contact)
    out: Dict[str, List[str]] = {"whatsapp": [], "telegram": [], "discord": [], "email": []}
    for p in _contact_whatsapp_values(c):
        key = whatsapp_store_key(p)
        if key and key not in out["whatsapp"]:
            out["whatsapp"].append(key)
    if with_lids and out["whatsapp"]:
        for lid in _lid_keys_for_digits([k[1:] for k in out["whatsapp"]], lid_map):
            if lid not in out["whatsapp"]:
                out["whatsapp"].append(lid)
    for v in _contact_telegram_values(c):
        v = (v or "").strip()
        if v.isdigit() and v not in out["telegram"]:
            out["telegram"].append(v)
    for ch in (c.get("channels") or []):
        if (ch.get("type") or "").strip().lower() == "discord":
            v = (ch.get("value") or "").strip()
            if v and v not in out["discord"]:
                out["discord"].append(v)
    for e in _contact_email_values(c):
        e = (e or "").strip().lower()
        if e and e not in out["email"]:
            out["email"].append(e)
    return out


def find_contact_by_channel(
    channel: str,
    value: str,
    username: Optional[str] = None,
    user_scope_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """The contact carrying this store key on one channel, whatever the owner decided about
    them. It is the one lookup every access question goes through: the record first, the
    decision second (`contact_access`), because a lookup that filters by the permission
    cannot tell "denied" from "nobody decided" and cannot name the person at all.
    Keys are the ones contact_endpoints builds (`+<digits>` for WhatsApp, the
    numeric id for Telegram), so a JID or a formatted number is normalised first."""
    chan = (channel or "").strip().lower()
    key = _endpoint_key(chan, value, user_scope_id)
    if not key:
        return None
    with _LOCK:
        for c in _load_all(username, user_scope_id):
            if key in (contact_endpoints(c).get(chan) or []):
                return _contact_ensure_channels(dict(c))
    return None


def _endpoint_key(chan: str, value: str, user_scope_id: Optional[str]) -> Optional[str]:
    """The key `contact_endpoints` builds for this address on one channel, or None."""
    raw = str(value or "").strip()
    if not chan or not raw:
        return None
    if chan == "whatsapp":
        if raw.endswith("@lid"):
            # A LID is an opaque id, not a number: its digits must never be read as a phone.
            # The persisted map of this account's lane (`whatsapp_lid_map`) says which number it stands for; without an entry there is no key,
            # so the lookup finds nobody rather than a wrong somebody. The bridge's live Node
            # mappings are its own and are resolved there before it asks here; the headless
            # runner and the admission ask with the raw JID and land here.
            try:
                mapped = str(whatsapp_lid_map(user_scope_id).get(raw) or "").strip()
            except Exception:
                mapped = ""
            if not mapped:
                return None
            raw = mapped
        return whatsapp_store_key(raw.split("@")[0] if "@" in raw else raw)
    # contact_endpoints lowercases mail addresses; the sender's spelling must not decide.
    return raw.lower() if chan == "email" else raw


def blocked_before(username: Optional[str] = None,
                   user_scope_id: Optional[str] = None) -> Dict[str, Set[str]]:
    """Per channel the addresses that an older contact file of this name blocks, when that file
    could have been this account's as well as another one's (`account_names.doubtful_folder`).

    Such a file is read by neither for anything else. But whoever blocked a person there must
    not find them answered: of the two mistakes, answering somebody who was blocked is the one
    the person cannot take back. An own decision about the same person always wins
    (`sender_access`), so they can be allowed again. Empty for everybody whose name gives no
    such file.

    NAMED BOUNDARY: an account with such a name can tell whether an address is blocked in that
    file, because the contact book says that the assistant does not answer there. It is a yes or
    no for an address the account entered itself; no name and nothing else of the file is shown."""
    name = (username or "").strip()
    folder = Platform.data_dir() / "users" / reduced_name(name, lower=True)
    blocked = [c for c in _load_path(folder / "contacts.json") if contact_access(c) == ACCESS_DENIED]
    if not blocked or doubtful_folder(folder.parent, name, "contacts.json", lower=True) is None:
        return {}
    out: Dict[str, Set[str]] = {}
    for c in blocked:
        for chan, keys in contact_endpoints(c).items():
            out.setdefault(chan, set()).update(keys)
    return out


def sender_access(channel: str, value: str, username: Optional[str] = None,
                  user_scope_id: Optional[str] = None,
                  contact: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """What was decided about whoever writes from this address: `contact_access` of their
    record, and while nobody has decided there, a block from before (`blocked_before`). A record
    alone does not lift such a block, because the channel syncs create records nobody has
    decided about. Every door that lets a sender in asks here. ``contact`` is the record when the
    caller has looked it up already."""
    if contact is None:
        contact = find_contact_by_channel(channel, value, username, user_scope_id)
    decided = contact_access(contact)
    if decided:
        return decided
    chan = (channel or "").strip().lower()
    key = _endpoint_key(chan, value, user_scope_id)
    return ACCESS_DENIED if key and key in blocked_before(username, user_scope_id).get(chan, ()) else None


def enrol_front_office_contact(
    channel: str,
    value: str,
    name: Optional[str],
    username: Optional[str] = None,
    user_scope_id: Optional[str] = None,
) -> Dict[str, Any]:
    """The record a bridge creates for a sender the open Front Office let in: the name the
    channel showed (or the id), the one channel value, `source = "front_office"` so the book
    says where the record came from - and NO decision about them.

    The record is not a permission. It exists so the person appears in the book and the owner
    CAN decide; what answers them meanwhile is the open channel. Enrolling them as allowed
    would be a standing, channel-independent pass that outlives the switch being turned off,
    which is the mass-grant this round removed. Idempotent: an existing record on that channel
    is returned unchanged, decision included."""
    existing = find_contact_by_channel(channel, value, username, user_scope_id)
    if existing is not None:
        return existing
    chan = (channel or "").strip().lower()
    key = str(value or "").strip()
    if chan == "whatsapp":
        key = whatsapp_store_key(key.split("@")[0] if "@" in key else key) or key
    elif chan == "email":
        key = key.lower()
    label = (name or "").strip() or key
    return create_contact(
        label, username, user_scope_id=user_scope_id,
        channels=[{"type": chan, "value": key}],
        source="front_office",
    )


def local_admin_identity() -> Tuple[str, Optional[str]]:
    """The identity the local admin's own contact book is reached by: (username, scope).
    A lane that runs for the local admin alone (the Discord bridge writes every row under
    the literal name "admin" and no scope) must not read the book with that literal: on an
    install whose admin has another name, that is another user's book."""
    scope = _local_admin_scope_id()
    return (_local_admin(), scope or None)


def admit_front_office_sender(
    channel: str,
    value: str,
    *,
    username: Optional[str] = None,
    user_scope_id: Optional[str] = None,
    raw_policy: Any = None,
    display_name: str = "",
    explicit_match: bool = False,
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """The admission of one sender on a Front Office channel, the same for every bridge.

    One record lookup answers both halves of the question: WHO this is, and what the owner
    decided about them (`sender_access`: allowed, denied, or nobody decided). The policy
    then says whether the message reaches the agent, and a stranger the open channel let in
    is enrolled, once, with NO decision on the record: the channel is what answers them, and
    the record exists so the owner can decide later. Enrolling them as "allowed" would hand
    out a channel-independent pass that survives closing the channel.

    Returns (allowed, reason, record). The record is whoever was admitted, whatever the
    decision says, because the caller needs the person, not the permission: the runner pins
    the Front Office contact with it. Called by the Discord bridge and the Telegram bridge's
    stranger path; the WhatsApp bridge decides inline (a named boundary in its own file).
    """
    from vaf.core.channel_ingress_policy import evaluate_ingress
    chan = (channel or "").strip().lower()
    key = str(value or "").strip()
    rec = find_contact_by_channel(chan, key, username, user_scope_id) if key else None
    allowed, reason = evaluate_ingress(
        chan, raw_policy, explicit_match=bool(explicit_match),
        access=sender_access(chan, key, username, user_scope_id, rec))
    if not allowed:
        return False, reason, None
    if reason == "front_office_open" and rec is None:
        rec = enrol_front_office_contact(chan, key, display_name, username, user_scope_id)
        try:
            from vaf.core.security_events import log_security_event
            log_security_event("contact_access_changed", channel=chan, username=str(username or ""),
                               path=str(rec.get("id") or ""),
                               detail=f"added by the open Front Office: {rec.get('name') or key}")
        except Exception:
            pass
    return True, reason, rec


def front_office_endpoints(
    username: Optional[str] = None,
    user_scope_id: Optional[str] = None,
    channel: str = "whatsapp",
) -> Set[str]:
    """The store keys, on one channel, of every contact the owner ALLOWED to reach the
    assistant. The bridges decide ingress with it and the dashboards label chats with it; one
    implementation, the same keys everywhere."""
    out: Set[str] = set()
    chan = (channel or "").strip().lower()
    for c in get_contacts_allowing_assistant(username, user_scope_id=user_scope_id):
        out.update(contact_endpoints(c).get(chan) or [])
    return out


def assistant_reach(
    contact: Dict[str, Any],
    *,
    channels: Optional[Iterable[str]] = None,
    raw_policy: Any = None,
    doors: Optional[Dict[str, bool]] = None,
    blocked: Optional[Dict[str, Set[str]]] = None,
) -> Dict[str, Any]:
    """May the agent answer this person right now, and why:
    `{"answers": bool, "reason": str, "channels": [...]}`.

    The question every surface asks ABOUT A PERSON, folded once here. Two things decide it and
    they answer different questions: this person's own decision (`contact_access`) holds on
    every channel, open or closed, and where nobody has decided, that channel's Inbound does.
    The reason is the ingress vocabulary the bridges log (`contact_allowed`, `contact_denied`,
    `front_office_open`, `not_paired`), because it IS the bridge's rule: `evaluate_ingress`
    decides, with the real door handed in.

    Folding it at the surface is what this replaces, and the second half is the half that goes
    wrong: the contact book read the raw policy flag and would have shown a Telegram chat as
    answered on a bot with two owners, which the bridge refuses, while the WhatsApp window
    offered a "the channel decides" position without knowing what that channel decides.

    `channels` narrows the question to one lane (a channel window asks about its own channel);
    by default it is every Front Office channel this contact has an address on. A contact with
    no such address is still asked, with no door, so a blocked person reads as blocked rather
    than as a shut channel. `doors` is `messaging_connections.front_office_doors()`, handed in
    by a caller listing many people so the doors are read once instead of once per person;
    `blocked` is `blocked_before()` of the account the contact belongs to, read once too.
    """
    from vaf.core.channel_ingress_policy import FRONT_OFFICE_CHANNELS, evaluate_ingress
    endpoints = contact_endpoints(contact)
    access = contact_access(contact)
    if channels is None:
        lanes = [ch for ch in FRONT_OFFICE_CHANNELS if endpoints.get(ch)]
    else:
        lanes = [str(ch or "").strip().lower() for ch in channels if str(ch or "").strip()]
    if doors is None:
        from vaf.core.messaging_connections import front_office_doors
        doors = front_office_doors(raw_policy)
    answers, reason = False, "not_paired"
    for lane in (lanes or [""]):
        # An own decision holds on every channel, a block from before for its address alone.
        before = not access and set(endpoints.get(lane) or ()) & set((blocked or {}).get(lane, ()))
        ok, why = evaluate_ingress(lane, raw_policy, explicit_match=False,
                                   access=ACCESS_DENIED if before else access,
                                   door_open=bool(doors.get(lane, False)))
        if reason != "contact_denied" or ok:
            reason = why
        if ok:
            answers = True
            break
    return {"answers": answers, "reason": reason, "channels": lanes}


def denied_endpoints(
    username: Optional[str] = None,
    user_scope_id: Optional[str] = None,
    channel: str = "whatsapp",
) -> Set[str]:
    """The store keys, on one channel, of every contact the owner switched OFF. Its own lookup
    because a denial outranks an open channel: the bridge has to know the difference between
    "not allowed" and "refused", and only this set is the refusal."""
    out: Set[str] = set()
    chan = (channel or "").strip().lower()
    for c in get_contacts_denied_assistant(username, user_scope_id=user_scope_id):
        out.update(contact_endpoints(c).get(chan) or [])
    before = blocked_before(username, user_scope_id).get(chan, set()) - out
    return out | (before - front_office_endpoints(username, user_scope_id, chan) if before else set())
