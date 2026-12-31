# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Tag Links - Bidirectional tag connections for VAF Memory System.

When tags A and B are linked:
- All memories with A automatically get B (and vice versa)
- New memories saved with A get B, new memories with B get A
- Applies to existing memories on link creation (sync)

Tags are personal, so links are too: each account links its own tags, and only its own memories
follow. Every function takes the account as `user_scope_id`; None (nobody known) has no links.
All accounts share one file, read at every save of a memory, so a new link is bounded: its tags in
length, an account's links in number (`TagLinkLimit`).
"""

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
import json
import logging
import re
import threading
from vaf.core.config import Config, get_local_admin_scope_id
from vaf.core.secure_store import atomic_write_bytes, read_past_a_writer

logger = logging.getLogger(__name__)

_TAG_LINKS_FILE = "tag_links.json"
_lock = threading.Lock()
MAX_TAG_LENGTH = 128
MAX_LINKS_PER_ACCOUNT = 500


class TagLinkLimit(ValueError):
    """A link that is not added because it is too large or one too many. The text is for the person."""


def _path() -> Path:
    """Path to tag links JSON file."""
    return Path(Config.APP_DIR) / _TAG_LINKS_FILE


def _pairs(links: Any) -> List[Tuple[str, str]]:
    """The valid pairs of one stored list, lowercase, each once."""
    out = []
    for pair in links if isinstance(links, list) else []:
        if isinstance(pair, (list, tuple)) and len(pair) >= 2:
            a, b = str(pair[0]).strip().lower(), str(pair[1]).strip().lower()
            if a and b and a != b:
                out.append((a, b) if a < b else (b, a))
    return list(dict.fromkeys(out))


def _read() -> Dict[str, Any]:
    """The whole file. Raises when it is there and cannot be read: a write over it would lose
    every account's links."""
    path = _path()
    try:
        data = json.loads(read_past_a_writer(path))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict) or not isinstance(data.get("links_by_scope", {}), dict):
        raise ValueError(f"{path.name} does not hold tag links")
    return data


def _own_key(user_scope_id: Any) -> Optional[str]:
    """The account's key in `links_by_scope`, or None for the machine owner, whose links are the
    top-level `links`: the file's only list before links were kept per account. Raises without
    an account, which would otherwise read as the owner."""
    scope = str(user_scope_id or "").strip().lower()
    if not scope:
        raise ValueError("tag links need an account")
    return None if scope == str(get_local_admin_scope_id()).strip().lower() else scope


def _load(user_scope_id: Any) -> List[Tuple[str, str]]:
    """One account's links as normalized (tag_a, tag_b) pairs; none when the file cannot be read."""
    if not user_scope_id:
        return []
    try:
        data, key = _read(), _own_key(user_scope_id)
        return _pairs(data.get("links") if key is None else data.get("links_by_scope", {}).get(key))
    except Exception as e:
        logger.warning("Failed to load tag links: %s", e)
        return []


def forget_account(user_scope_id: Any) -> None:
    """Remove every link of an account that is deleted for good. Raises when the file is there
    and cannot be read or written."""
    def everything(links: List[Tuple[str, str]]) -> bool:
        there = bool(links)
        links.clear()
        return there
    _change(user_scope_id, everything)


def _change(user_scope_id: Any, change: Callable[[List[Tuple[str, str]]], bool]) -> bool:
    """Apply `change` to one account's list and store the file when it says it changed something.
    From the read to the write under one lock, and replaced whole, so neither a parallel change
    nor a crash costs another account its links."""
    with _lock:
        data, key = _read(), _own_key(user_scope_id)
        by_scope = data.setdefault("links_by_scope", {})
        links = _pairs(data.get("links") if key is None else by_scope.get(key))
        if not change(links):
            return False
        stored = [[a, b] for a, b in links]
        if key is None:
            data["links"] = stored
        elif stored:
            by_scope[key] = stored
        else:
            by_scope.pop(key, None)
        path = _path()
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(path, json.dumps(data, indent=2).encode("utf-8"), keep_mode=True)
        return True


def get_linked_tags(tag: str, user_scope_id: Any) -> Set[str]:
    """
    Get all tags the account linked to the given tag (bidirectional).

    Returns:
        Set of linked tags (excluding the input tag).
    """
    tag = (tag or "").strip().lower()
    return {b if a == tag else a for a, b in _load(user_scope_id) if tag in (a, b)} if tag else set()


def expand_tags_with_links(tags: List[str], user_scope_id: Any) -> List[str]:
    """
    Expand a list of tags with all tags the account linked to them.

    Given tags [A, B] and link A-C, returns [A, B, C] (sorted, unique, lowercase).
    """
    own = {t.strip().lower() for t in tags or [] if t and t.strip()}
    linked = {tag for pair in (_load(user_scope_id) if own else []) if own & set(pair) for tag in pair}
    return sorted(own | linked)


def add_link(tag_a: str, tag_b: str, user_scope_id: Any) -> bool:
    """
    Add a bidirectional link between two tags for one account.

    Returns True if link was added, False if already existed. Raises TagLinkLimit past a limit;
    links from before there was one stay.
    """
    a, b = (tag_a or "").strip().lower(), (tag_b or "").strip().lower()
    if not a or not b or a == b:
        return False
    if max(len(a), len(b)) > MAX_TAG_LENGTH:
        raise TagLinkLimit(f"A linked tag can have at most {MAX_TAG_LENGTH} characters.")
    pair = (a, b) if a < b else (b, a)

    def add(links: List[Tuple[str, str]]) -> bool:
        if pair in links:
            return False
        if len(links) >= MAX_LINKS_PER_ACCOUNT:
            raise TagLinkLimit(f"You can have at most {MAX_LINKS_PER_ACCOUNT} tag links. Remove one first.")
        links.append(pair)
        return True
    added = _change(user_scope_id, add)
    if added:
        logger.info("Tag link added: %s <-> %s", a, b)
    return added


def remove_link(tag_a: str, tag_b: str, user_scope_id: Any) -> bool:
    """
    Remove one account's link between two tags.

    Returns True if link was removed.
    """
    a, b = (tag_a or "").strip().lower(), (tag_b or "").strip().lower()
    pair = (a, b) if a < b else (b, a)
    removed = _change(user_scope_id, lambda links: pair in links and (links.remove(pair) or True))
    if removed:
        logger.info("Tag link removed: %s <-> %s", a, b)
    return removed


def list_links(user_scope_id: Any) -> List[Tuple[str, str]]:
    """Return one account's tag links as list of (tag_a, tag_b) pairs."""
    return _load(user_scope_id)


_VARIANT_KEY_INPUT_CAP = 128
_VARIANT_SEPARATORS = re.compile(r"[\s_\-/.]+")


def tag_variant_key(tag: str) -> str:
    """What two spellings of one tag have in common: lowercase, at most 128 characters, no
    separators (whitespace, `_`, `-`, `/`, `.`), and a trailing plural `s` dropped above four
    characters. Idempotent: a key is its own key. That is why a double `s` is kept ("class" is
    not the plural of "clas"): dropping one would leave a key that ends in `s` again."""
    k = str(tag or "").lower()[:_VARIANT_KEY_INPUT_CAP]
    k = _VARIANT_SEPARATORS.sub("", k)
    if len(k) > 4 and k.endswith("s") and not k.endswith("ss"):
        k = k[:-1]
    return k


def tag_variant_groups(tag_counts: Dict[str, int]) -> List[Dict[str, Any]]:
    """Spellings of one tag that should be one: `[{"from", "to", "count_from"}]`. Pure.

    Tags with the same `tag_variant_key` form a group. Inside a group the target is the most used
    spelling (ties: the shorter, then the alphabetically first), and every other member maps to
    it. A group of one yields nothing and no tag maps to itself. Measured on a real store: 311
    distinct tags on personal memories, 196 of them used once, and 14 groups of variants holding
    28 tags. Proposes only: changing tags is `RagPipeline.retag`, per scope, on the user's yes."""
    groups: Dict[str, List[Tuple[str, int]]] = {}
    for tag, count in (tag_counts or {}).items():
        t = str(tag or "")
        if not t.strip():
            continue
        key = tag_variant_key(t)
        if not key:
            continue
        try:
            n = int(count)
        except (TypeError, ValueError):
            n = 0
        groups.setdefault(key, []).append((t, n))
    out: List[Dict[str, Any]] = []
    for members in groups.values():
        if len(members) < 2:
            continue
        target = sorted(members, key=lambda m: (-m[1], len(m[0]), m[0]))[0][0]
        for t, n in members:
            if t != target:
                out.append({"from": t, "to": target, "count_from": n})
    out.sort(key=lambda g: (g["to"], g["from"]))
    return out
