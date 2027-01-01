# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What the machine owner's data kept by NAME needs when the owner gets another name.

Until the first account exists the owner is called "admin" and works under the placeholder scope.
The first account takes that scope over (`vaf/auth/user_admin.py`), so everything kept by scope
stays where it is. What is kept by name does not follow by itself: the files in `users/<name>/`
(profile, persona, soul, front office, WhatsApp login), the rows of the messenger history, the
GitHub activity, and the name in the whitelists. `claim_names` moves those.

The names still to do are `local_admin_former["names"]`, written in the same config write as the
new identity, so no crash separates the two. `create_first_admin` runs the claim before it creates
the defaults, and every start runs it while a name is left. Each step first makes the new place
complete and then lets go of the old one, and finds nothing to do when it is repeated.

Whose data it is: a former name counts only while no other account has it. The start asks the
account directory and leaves everything alone when that does not answer, unless this installation
never had an account (`_no_account_yet`).

An owner who got another name under an earlier version has no former name on the list. "admin" is
looked for all the same, once: `admin_done` is set when it is finished, or when an account had that
name, which then keeps everything, also when it is deleted later.

"Local Admin" is what the owner was called before "admin". No installation wrote that down, so its
folder is looked for, once: `earliest_done` is set when it was moved or when an account had the
name, and new accounts are refused it (`account_names.check_account_name`).

The WhatsApp login moves only when the caller says that no bridge process writes into it
(`move_login`): the web start before the bridges, and the browser set-up through
`whatsapp_bridge.run_while_stopped`. Until then the name stays on the list. The terminal and
`vaf setup` never say so, because a service may be running beside them.

The id of the agent's chat with a WhatsApp or mail contact carries the name and stays: the chat
goes on under it (`session.chat_goes_on_in`), for which a finished name is kept in `names_done`.

Named boundaries: where the new name already has a file of its own, that one stays and the old one
is left in the old folder. A present name that is no folder name on every system ("Dana B.",
"Who?") keeps its files where they are, the name on the list and a line in the log at every start.
An account named "admin" or "Local Admin" that was deleted before the first start that looks for
these names cannot be told from the owner.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set

from vaf.core.account_end import _OWNER_LEGACY_FOLDER

logger = logging.getLogger(__name__)

#: The name before "admin".
EARLIEST_NAME = _OWNER_LEGACY_FOLDER
#: The name until the first account exists.
FIRST_NAME = "admin"


def claim_names(*, move_login: bool = False, in_use: Optional[Iterable[str]] = None) -> List[str]:
    """Bring what is kept under the owner's former names to the present one; the names that are
    not finished. Never raises: a step that fails is logged and repeated at the next start.

    `in_use` are the names of the other accounts, for the caller that has just read them; without
    it the account directory is asked."""
    from vaf.core.config import Config
    from vaf.core.secure_store import machine_lock
    if not (Config.stored_or_none() or (Config.APP_DIR / "users" / EARLIEST_NAME).is_dir()):
        return []
    # The web server and a terminal can start together.
    with machine_lock(Config.APP_DIR / "owner_claim.lock") as held:
        return _claim_names(move_login, in_use) if held else _names_left()


def _names_left() -> List[str]:
    from vaf.core.config import Config, local_admin_former
    return local_admin_former(Config.stored_or_none() or {})["names"]


def _claim_names(move_login: bool, in_use: Optional[Iterable[str]]) -> List[str]:
    from vaf.core.config import LEGACY_LOCAL_ADMIN_SCOPE_ID, Config, local_admin_former
    stored = Config.stored_or_none()
    if stored is None:
        return []
    new = str(stored.get("local_admin_username") or "admin").strip()
    former = local_admin_former(stored)
    recorded = former["names"]
    names = list(recorded)
    if not former["earliest_done"] and EARLIEST_NAME not in names \
            and (Config.APP_DIR / "users" / EARLIEST_NAME).is_dir():
        names.append(EARLIEST_NAME)
    names = [name for name in names if name != new]
    if not former["admin_done"] and new != FIRST_NAME and FIRST_NAME not in names:
        names.append(FIRST_NAME)
    if not new or not (names or recorded):
        return []

    from vaf.core import account_end
    from vaf.core.path_jail import portable_name_key
    if in_use is None:
        from vaf.core.tool_dispatch import resolve_account_directory
        rows = resolve_account_directory()
        if not rows and not _no_account_yet(stored):
            logger.warning("What is kept under the owner's former name is not looked at: no "
                           "account could be read. The next start tries again.")
            return names
        own = str(stored.get("local_admin_scope_id") or LEGACY_LOCAL_ADMIN_SCOPE_ID).lower()
        in_use = [row["username"] for row in rows if row["user_scope_id"].lower() != own]
    try:
        # A deletion that was cut off left the data under the name, and it is finished later.
        in_use = [*in_use, *account_end.names_not_freed()]
    except account_end.AccountEndError as e:
        logger.warning("What is kept under the owner's former name is not looked at: %s. The next "
                       "start tries again.", e)
        return names
    taken = {portable_name_key(name) for name in in_use}

    if EARLIEST_NAME in names and EARLIEST_NAME not in recorded:
        # Written down before anything moves: its folder, by which it was found, is one of the steps.
        try:
            _note_the_earliest()
        except Exception as e:  # noqa: BLE001 - the next start finds it again
            logger.warning("The owner's earliest name could not be written down: %s", e)
            return names

    left = []
    for old in names:
        if portable_name_key(old) in taken:
            logger.warning("What is kept under the owner's former name %r stays there: another "
                           "account has that name", old)
        elif not _claim(old, new, move_login, in_use, sure=old != FIRST_NAME or old in recorded):
            left.append(old)
    try:
        _write_down(names, new, left, taken)
    except Exception as e:  # noqa: BLE001 - the next start repeats it
        logger.warning("The owner's former names could not be taken off the settings: %s", e)
        return names
    return left


def _note_the_earliest() -> None:
    from vaf.core.config import Config, local_admin_former
    with Config._locked():
        config = Config.load()
        former = local_admin_former(config)
        if EARLIEST_NAME not in former["names"]:
            config["local_admin_former"] = {**former, "names": [*former["names"], EARLIEST_NAME]}
            Config.save(config)


def _no_account_yet(stored: Dict[str, Any]) -> bool:
    """Nobody is asked about here because nobody exists: the owner has the scope from before the
    first account, no account ever got it, and the keyring knows no administrator."""
    from vaf.auth import account_seal
    from vaf.core.config import LEGACY_LOCAL_ADMIN_SCOPE_ID, local_admin_former
    scope = str(stored.get("local_admin_scope_id") or LEGACY_LOCAL_ADMIN_SCOPE_ID).strip()
    return (scope == LEGACY_LOCAL_ADMIN_SCOPE_ID and not local_admin_former(stored)["placeholder_taken"]
            and not account_seal.admin_established())


def _claim(old: str, new: str, move_login: bool, in_use: List[str], *, sure: bool) -> bool:
    """Every step for one name, each on its own; True when none is left. Without `sure` the name
    was only looked for and nobody wrote down that the owner had it: the WhatsApp login, which
    would be used at once, stays where it is then, and linking again makes a new one."""
    from vaf.core.channel_message_store import rename_owner
    done = True
    for what, step in (("the front office profile", lambda old, new: _front_office(old, new, in_use)),
                       ("the GitHub activity", _github_activity),
                       ("the messenger history", rename_owner),
                       ("the files", _user_folders),
                       ("the WhatsApp login", _whatsapp_stays if not sure
                        else _whatsapp if move_login else _no_whatsapp)):
        try:
            done = step(old, new) is not False and done
        except Exception as e:  # noqa: BLE001 - one store must not cost the others
            logger.warning("What is kept under the owner's former name %r: %s could not be moved "
                           "(%s). The next start tries again.", old, what, e)
            done = False
    return done


def _no_folder_name(old: str, new: str, what: str) -> bool:
    """Logged; False, so the name stays on the list."""
    from vaf.core.whatsapp_auth import is_one_folder_name
    logger.warning("What is kept under the owner's former name %r stays there (%s): %r is not a "
                   "folder name on every system", old, what, old if is_one_folder_name(new) else new)
    return False


def _folder(root: Path, name: str) -> Optional[Path]:
    """`root/users/<name>`, or None for a name that is not one folder name."""
    from vaf.core.whatsapp_auth import is_one_folder_name
    return root / "users" / name if is_one_folder_name(name) else None


def _same(a: Path, b: Path) -> bool:
    try:
        return a.samefile(b)
    except OSError:
        return False


def _user_folders(old: str, new: str) -> Optional[bool]:
    from vaf.core.config import Config
    from vaf.core.platform import Platform
    done = None
    for root in dict.fromkeys((Path(Config.APP_DIR), Path(Platform.data_dir()))):
        source, target = _folder(root, old), _folder(root, new)
        if source is None or target is None:
            if (root / "users" / old).is_dir():
                done = _no_folder_name(old, new, "the files")
            continue
        if not source.is_dir():
            continue
        _name_the_profile(source / "user_identity.json", old, new)
        if _same(source, target):
            continue                                    # "admin" and "Admin" where names ignore case
        _move_tree(source, target, new, top=True)
    return done


def _move_tree(source: Path, target: Path, new: str, *, top: bool = False) -> None:
    """What `target` lacks or has only as a default comes from `source`. A folder both have is
    gone through; an entry that is the new name's own stays, and so does the old one."""
    from vaf.core.channel_message_store import is_store_entry
    from vaf.core.front_office_profile import PROFILE_FILE
    target.mkdir(parents=True, exist_ok=True)
    for entry in sorted(source.iterdir()):
        if top and (entry.name.startswith("whatsapp") or entry.name == PROFILE_FILE
                    or is_store_entry(entry.name)):
            continue                                    # `_whatsapp`, `_front_office`, `rename_owner`
        place = target / entry.name
        if not os.path.lexists(place) or _is_default(place, new):
            os.replace(entry, place)
        elif entry.is_dir() and not entry.is_symlink() and place.is_dir():
            _move_tree(entry, place, new)
        else:
            logger.info("%s stays: %s has its own", entry, target)
    try:
        source.rmdir()
    except OSError:
        pass                                            # something stays in it


def _is_default(path: Path, name: str) -> bool:
    from vaf.auth.user_workspace import is_default_file
    return is_default_file(path, name)


def _name_the_profile(path: Path, old: str, new: str) -> None:
    """A profile nobody gave a name carries the account's. Written before the move, so the file
    that arrives is finished."""
    from vaf.core.data_files import write_json_atomic
    profile = _json(path)
    if isinstance(profile, dict) and str(profile.get("name") or "").strip() in ("", old):
        write_json_atomic(path, {**profile, "name": new}, encrypt=False, indent=4)


def _json(path: Path) -> Any:
    import json
    from vaf.core.secure_store import read_past_a_writer
    try:
        return json.loads(read_past_a_writer(path).decode("utf-8"))
    except (OSError, ValueError):
        return None


def _move_file(source: Path, target: Path) -> None:
    if not source.is_file() or os.path.lexists(target):
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(source, target)


def _front_office(old: str, new: str, in_use: List[str]) -> None:
    """From the folder of the old name, or an older one from the folder without its signs, while no
    other account's name gives that folder too."""
    from vaf.core.account_names import NoOwnFolder, _only_ours, own_folder, reduced_name
    from vaf.core.config import Config
    from vaf.core.front_office_profile import PROFILE_FILE
    users, form = Path(Config.APP_DIR) / "users", reduced_name(old)
    own = _folder(Path(Config.APP_DIR), old)
    source = own if own is not None and own.name != form else None
    if source is None or not (source / PROFILE_FILE).is_file():
        source = users / form
        if not form or not (source / PROFILE_FILE).is_file():
            return
        if not _only_ours(form, old, same=(new,), accounts=[(name, "another") for name in in_use]):
            logger.warning("The front office profile of the owner's former name %r stays where it "
                           "is: another account's name gives the same folder", old)
            return
    try:
        target = own_folder(users, new)
    except NoOwnFolder:
        return              # it stays, like the owner's other files there (`_no_folder_name`)
    _move_file(source / PROFILE_FILE, target / PROFILE_FILE)


def _github_activity(old: str, new: str) -> None:
    # "admin" keeps it in the data directory itself, every other name in its own folder.
    from vaf.github.activity import _get_activity_file
    _move_file(_get_activity_file(old), _get_activity_file(new))


def _whatsapp_entries(name: str) -> List[Path]:
    from vaf.core.config import Config
    folder = _folder(Path(Config.APP_DIR), name)
    try:
        return [p for p in sorted(folder.iterdir()) if p.name.startswith("whatsapp")] if folder else []
    except OSError:
        return []


def _whatsapp_stays(old: str, new: str) -> None:
    if _whatsapp_entries(old):
        logger.warning("The WhatsApp login under the name %r stays there and is not used, because "
                       "nothing says that the owner had that name. Link WhatsApp again.", old)


def _no_whatsapp(old: str, new: str) -> bool:
    return not _whatsapp_entries(old)


def _whatsapp(old: str, new: str) -> Optional[bool]:
    from vaf.core.config import Config
    from vaf.core.verified_download import remove_tree_or_link
    from vaf.core.whatsapp_auth import whatsapp_auth_exists
    target = _folder(Path(Config.APP_DIR), new)
    entries = _whatsapp_entries(old)
    if not entries:
        return None
    if target is None:
        return _no_folder_name(old, new, "the WhatsApp login")
    if _same(entries[0].parent, target):
        return None
    if whatsapp_auth_exists(new):
        logger.warning("A WhatsApp login is linked under the owner's present name; the one under "
                       "the former name stays in %s and is not used", entries[0].parent)
        return None
    target.mkdir(parents=True, exist_ok=True)
    # The login last: while it is under the old name, a repeat still moves the rest.
    for entry in sorted(entries, key=lambda p: p.name == "whatsapp"):
        place = target / entry.name
        if entry.name == "whatsapp" and os.path.lexists(place):
            remove_tree_or_link(os.fspath(place))       # begun and never linked
        if not os.path.lexists(place):
            os.replace(entry, place)
    try:
        entries[0].parent.rmdir()
    except OSError:
        pass
    return None


def _write_down(names: List[str], new: str, left: List[str], taken: Set[str]) -> None:
    """The present name in the owner's whitelist entries, and the finished names off the list, in
    one config write. Nothing is written when nothing changed. A name another account has by now
    goes off the list and is not kept as one of the owner's: it ends with that account."""
    from vaf.core.config import Config, former_owner_scopes, get_local_admin_scope_id, local_admin_former
    from vaf.core.path_jail import portable_name_key
    with Config._locked():
        config = Config.load()
        owner = {"", get_local_admin_scope_id(), *former_owner_scopes()}
        renamed = {name for name in names if portable_name_key(name) not in taken}
        changed = False

        def _entry(entry: Any) -> Any:
            nonlocal changed
            if (isinstance(entry, dict) and str(entry.get("vaf_username") or "").strip() in renamed
                    and str(entry.get("user_scope_id") or "").strip() in owner):
                changed = True
                return {**entry, "vaf_username": new}
            return entry

        for key in ("telegram_config", "whatsapp_config", "discord_config"):
            block = config.get(key)
            if isinstance(block, dict):
                config[key] = {k: [_entry(e) for e in v] if isinstance(v, list) else v
                               for k, v in block.items()}
        former: Dict[str, Any] = local_admin_former(config)
        still = [name for name in former["names"] if name in left or name not in names and name != new]
        finished = [name for name in names if name not in left]
        after = {**former, "names": still,
                 "names_done": list(dict.fromkeys([*former["names_done"], *(
                     name for name in finished if name in renamed and name not in (FIRST_NAME, EARLIEST_NAME))])),
                 "earliest_done": former["earliest_done"] or EARLIEST_NAME in finished,
                 "admin_done": former["admin_done"] or FIRST_NAME in finished}
        if after != former:
            config["local_admin_former"] = after
            changed = True
        if changed:
            Config.save(config)
