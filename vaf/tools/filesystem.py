# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
import errno
import io
import os
import shutil
import tempfile
from vaf.core.outgoing_file import OutgoingFile
from vaf.core.path_jail import (JudgedWalk, PathEscape, describe_error, is_overlong_path,
                                links_without_end)
from vaf.core.work_folder import in_work_folder
from vaf.core.workspace_guard import WEB_UI_FOLDER, WEB_UI_WAY_OUT
from vaf.tools.base import BaseTool
from pathlib import Path
from typing import List, Tuple
import heapq

# Common Safety Logic
BLOCKED_DIRS = [
    "Windows", "Program Files", "Program Files (x86)", "System32",  # Windows
    "/etc", "/usr", "/sys", "/proc", "/var", "/boot",  # Linux/Mac
    ".git", ".ssh", "node_modules", ".env", "id_rsa",
    # The recovery kit is the master key to everything VAF encrypts, and it is
    # written where the user can find it - which is also where the agent's own
    # file tools and the attachment indexer look. Without this, VAF reads its
    # own recovery secret and stores it as a plaintext chunk and an embedding
    # in the memory database, from which short text is largely recoverable.
    # Name-based, because the user is told to move the file wherever they like.
    "VAF-BackThisUp.md",
]

# VAF program root - agent must NEVER access this (source code, config, secrets)
_VAF_PROJECT_ROOT = Path(__file__).resolve().parents[2]

# The system temp directory, in BOTH spellings. Every staging lane (the upload
# funnel, the sidebar-document lane, the browser download sweep) writes its
# bytes to temp before the jailed read - on Linux that is /tmp and was never
# blocked, but macOS' tempfile answers with the SYMLINK spelling
# /var/folders/... , which the absolute /var entry in BLOCKED_DIRS refused:
# every clean upload came back "Access denied: /var", on macOS only (CI red the
# local gates could not see). Temp is exempt from the blocked-dir screen;
# everything else under /var stays blocked, and the VAF-root, VAF-data and
# per-user jail checks apply to temp paths like to any other.
_TEMP_ROOTS = tuple(dict.fromkeys(
    p for p in (tempfile.gettempdir(), os.path.realpath(tempfile.gettempdir())) if p))

# The entries of BLOCKED_DIRS that are places on a Windows drive. Elsewhere the same word is an
# ordinary folder name (the ``windows`` folder of a Flutter project), so in other letter cases
# it counts only directly below a drive.
_WINDOWS_PLACES = frozenset({"Windows", "Program Files", "Program Files (x86)", "System32"})


def _other_forms(norm: str) -> Tuple[str, ...]:
    """The components of ``norm`` as macOS and Windows compare names (`name_parts`): those
    systems open one file under names that differ in letter case, and more. Empty elsewhere."""
    from vaf.core.data_stores import name_parts
    from vaf.core.platform import Platform
    return name_parts(norm) if Platform.is_macos() or Platform.is_windows() else ()


def _is_blocked_name(blocked: str, folded: Tuple[str, ...]) -> bool:
    """Whether the name ``blocked`` of BLOCKED_DIRS is among ``folded`` (`_other_forms`)."""
    if blocked in _WINDOWS_PLACES:
        return folded[1:2] == (blocked.casefold(),) and folded[0].endswith(":")
    return blocked.casefold() in folded


# ── Per-user filesystem jail ─────────────────────────────────────────────────────────────────────
# While a jailed tool run executes, is_safe_path additionally enforces that the tool can access only
# the CALLER's OWN data - never another user's VAF_Projects/<uid8>/. This is a contextvar so it is
# scoped to that run only: when unset (the default) it has ZERO effect. Set/reset via
# set_librarian_scope/reset_librarian_scope; the jail info comes from compute_user_jail (single
# source - do not re-derive it per tool). Installed by MECHANISM, not by roster: every tool
# that declares `file_access` on BaseTool enters this jail around run() (base.py wraps it in
# user_jail - that declaration is the supported form), plus the librarian's env-carried lane,
# which cannot use the declaration and installs it by hand. An earlier version of this comment
# listed the declaring tools by name and was stale within two rounds - the guards are
# `tests/test_path_tools_ask_the_shared_rule.py` (a new path-taking tool cannot quietly skip
# asking) and `tests/test_file_access_declaration.py` (the declaration wires the jail, and a
# path-taking tool declares it or is named there with a reason).
import contextlib as _contextlib
import contextvars as _contextvars
_librarian_scope_ctx = _contextvars.ContextVar("vaf_librarian_scope", default=None)


def set_librarian_scope(scope_info):
    """scope_info: None (no jail) or dict {is_admin: bool, uid8: str, allowed_roots: list[Path]}.
    Returns a token to pass to reset_librarian_scope."""
    return _librarian_scope_ctx.set(scope_info)


def reset_librarian_scope(token):
    try:
        _librarian_scope_ctx.reset(token)
    except Exception:
        pass


def _visible_skill_roots(user_scope_id):
    """Folders of the skills this user may see, for the READ jail only.

    use_skill hands the model absolute paths to a skill's bundled files and tells it to
    open them with read_file, so a read jail that allowed only the user's own project
    tree would break every skill shipping reference material. Visibility is per user and
    already has an authority - the manifest's shared_with, via
    get_visible_skill_ids_for_user - but the FOLDERS all sit in one directory, so without
    this list "allow skills" would mean "allow everyone's skills", including a skill kept
    private to another user.

    Read-only on purpose: editing authority is a different question with a different
    answer (can_user_edit_skill), so these roots never enter the write jail.
    Fail-closed to an empty list - the caller keeps their own root and loses skill reads,
    rather than the lookup failure widening anything."""
    try:
        from vaf.core.skills_registry import get_skills_dir, get_visible_skill_ids_for_user
        base = get_skills_dir()
        return [base / sid for sid in get_visible_skill_ids_for_user(user_scope_id)]
    except Exception:
        return []


#: Room folders per account, briefly. `joined_rooms` opens every room on the machine
#: and decrypts each manifest, and this is asked on the PER TOOL CALL path - the same
#: reason `room_owner_scope` keeps a cache. The window is short and stated rather than
#: tuned: an account removed from a shared room keeps its folder for at most this long.
_SHARED_ROOM_ROOTS_TTL_S = 10.0
_shared_room_roots_cache: dict = {}


def _shared_room_roots(user_scope_id):
    """The room folders this account may enter that are NOT in its own tree.

    Only rooms shared across accounts have any: a room belonging to one account lives
    in that account's own project tree, where the ordinary jail already reaches it.
    A shared room's folder stays where it is - under the account that opened it - and
    the members it admitted are let in here, rather than the folder being moved
    somewhere everybody can reach, which would widen far more than it closes.

    Membership is the authority, taken from the room itself. Fail-closed to an empty
    list: the caller keeps their own tree and loses the shared folder, rather than a
    lookup failure widening anything.
    """
    scope = str(user_scope_id or "")
    if not scope:
        return []
    import time as _t
    cached = _shared_room_roots_cache.get(scope)
    if cached and cached[0] > _t.monotonic():
        return list(cached[1])
    roots = []
    try:
        from vaf.core.a2a.room import joined_rooms, participant_key
        seen = set()
        for lane in ("agent", "cli"):
            for room, _identity in joined_rooms(participant_key(lane, scope)):
                if room.room_id in seen or not room.manifest.get("multi_scope"):
                    continue
                seen.add(room.room_id)
                folder = room.workspace_dir(create=False)
                if folder:
                    roots.append(folder)
    except Exception:
        roots = []
    _shared_room_roots_cache[scope] = (_t.monotonic() + _SHARED_ROOM_ROOTS_TTL_S,
                                       list(roots))
    if len(_shared_room_roots_cache) > 64:
        _shared_room_roots_cache.clear()
    return list(roots)


def compute_user_jail(user_scope_id, user_role=None, *, mode="write"):
    """Jail info for set_librarian_scope, shared by every tool that confines file
    access to the caller (librarian, write_file, edit_file, read tools, send_mail
    attachments).

    `mode` picks the allowed roots, because reading legitimately reaches further than
    writing: "read" adds the folders of the skills visible to this user (see
    _visible_skill_roots). "write" - the default, and what every existing caller gets -
    stays at the caller's own project tree. A tool installs the jail for the operation it
    performs. is_safe_path knows the difference only for its static screens (its
    ``read_only`` flag): VAF's own state is refused to both, except the readable store rows
    for reads (is_vaf_state mode="read"), and the home directory's configuration only to
    writes (is_host_config); the per-account roots come from the jail installed here.

    Admin means the same thing here as everywhere else in VAF (is_admin_identity):
    the DB role, OR the configured local-admin scope. The scope half is not
    redundant - a direct consumer and the tokenless desktop have no role, and an
    owner session carries the admin's real UUID rather than None, so a plain
    truthiness check would jail the machine owner out of their own files (live
    regression class). The role half is not redundant either: a SECOND admin
    account carries its own scope UUID and used to be jailed here while every
    other gate in the app already treated it as a full admin.

    user_role must come from the caller's trusted context (the injected, JWT-derived
    role), never from an argument the model chose - the dispatcher overwrites it.
    Fail-closed: on any error the caller gets a jail with no allowed roots rather
    than no jail at all."""
    try:
        from vaf.core.config import is_admin_identity
        from vaf.core.session import get_user_projects_root
        scope = str(user_scope_id or "")
        if (not scope) or is_admin_identity(user_role, scope):
            return {"is_admin": True, "uid8": None, "allowed_roots": []}
        own_root = get_user_projects_root(scope)
        roots = [own_root] if own_root else []
        if mode == "read":
            roots = roots + _visible_skill_roots(scope)
        # The shared folder of every room this account was admitted to across the
        # account line. In BOTH modes, unlike the skill roots: a room's folder is
        # where members put what the others should see, so a member that may read it
        # and not write into it can receive files and never send one.
        shared = _shared_room_roots(scope)
        return {"is_admin": False, "uid8": scope.replace("-", "").lower()[:8],
                "allowed_roots": roots + shared, "shared_roots": shared}
    except Exception:
        return {"is_admin": False, "uid8": "", "allowed_roots": []}


@_contextlib.contextmanager
def user_jail(user_scope_id, user_role=None, *, mode="write"):
    """Install the per-user jail for the duration of one tool body.

    Every jailed tool needs the same four steps (resolve, skip for an admin, set the
    contextvar, reset it in a finally) and each hand-written copy is a chance to forget
    the finally. It must be entered INSIDE the tool, and the reason is NOT that the
    dispatcher cannot reach it - the bounded run copies the caller's context into the worker
    thread on purpose, so a contextvar set outside does arrive (vaf/core/bounded_run.py).
    The reason is that the dispatcher is not always there: the coder, the workflow engine
    and automations call these tools directly, so run() is the only place that always runs.

    A falsy scope means a direct consumer (coder, workflow engine, automations) - no jail,
    exactly as before this existed.

    NESTING ONLY EVER NARROWS. An inner jail may shrink the roots it inherits and may never
    add one, and it can never lift an outer jail by resolving to an admin. Without that rule
    nesting WIDENS, and not hypothetically: the librarian installs the default `write` mode
    around its whole run while its read sub-tools enter `read`, which reaches further by the
    folders of the skills this user may see. That gap opened with the Phase 3 unification -
    before it the sub-tools received no scope at all, so the inner call was a no-op and there
    was nothing to widen.
    Stated at its true size, because an overstated example devalues the rule it justifies:
    those extra roots are the skills THIS user is allowed to see, decided by a separate
    authority (`get_visible_skill_ids_for_user`). It widened onto data the caller is
    separately entitled to, not onto someone else's. The MECHANISM is the forbidden one all
    the same, and the next widening will not be that harmless.

    What nesting keeps is the INTERSECTION of the two trees (`_intersect_roots`): an inner
    root inside an outer one whole, and an outer root inside an inner one as the overlap -
    never the inner parent itself. The second half is what lets a tool's own account jail
    run inside a turn confined to one folder (`narrowed_jail`): without it the account's
    project tree, being the folder's parent, was dropped and the tool reached nothing."""
    token = None
    if user_scope_id:
        info = compute_user_jail(user_scope_id, user_role, mode=mode)
        outer = _librarian_scope_ctx.get(None)
        if outer:
            if info.get("is_admin"):
                # DEFENSIVE, AND TODAY EQUIVALENT TO DOING NOTHING - deliberately kept, and
                # deliberately not covered by a test of its own. Replacing this line with
                # `pass` leaves the whole suite green, because an admin resolution also fails
                # the `if not info.get("is_admin")` below: no token is set and the outer
                # contextvar survives by itself. Both routes end in the same place.
                # It is load-bearing for one property that is NOT visible here: this holds
                # only as long as user_jail never CLEARS the contextvar, but merely sets it
                # or does nothing. Rewrite it to always install a token and this line becomes
                # the thing that stops an inner admin from lifting an outer jail. The
                # PROPERTY is tested (test_an_inner_admin_cannot_lift_an_outer_jail); this
                # line is not, and pinning an equivalent line would be the ballast the test
                # rules call a reason for deletion.
                info = outer
            else:
                info = {**info, "allowed_roots": _intersect_roots(
                    info.get("allowed_roots"), outer.get("allowed_roots"))}
        if not info.get("is_admin"):
            token = set_librarian_scope(info)
    try:
        yield
    finally:
        if token is not None:
            reset_librarian_scope(token)


def _root_within(path, root) -> bool:
    """Whether ``path`` is ``root`` or lies below it, both already ``abspath``-ed. Compared with
    the host's separator, so a Windows root is not read as a prefix of a sibling folder."""
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _intersect_roots(inner_roots, outer_roots) -> list:
    """The roots a jail nested inside another may reach: the intersection of the two trees.

    An inner root inside an outer root is kept whole, and an OUTER root inside an inner root is
    kept as the overlap: a turn confined to one room folder (`narrowed_jail`) and a tool whose
    own jail is the account's whole project tree meet at that folder. Every other root is
    dropped, so nesting can never reach a path the outer jail refused, and an outer jail with
    no roots leaves none."""
    outer = [os.path.abspath(str(r)) for r in (outer_roots or [])]
    kept: list = []
    for r in (inner_roots or []):
        inner = os.path.abspath(str(r))
        for o in outer:
            if _root_within(inner, o):
                overlap = r
            elif _root_within(o, inner):
                overlap = o
            else:
                continue
            if all(os.path.abspath(str(k)) != os.path.abspath(str(overlap)) for k in kept):
                kept.append(overlap)
    return kept


@_contextlib.contextmanager
def narrowed_jail(roots):
    """Confine every file tool in this context to ``roots``, beneath whatever jail is installed.

    For a turn whose file tools must see one folder and nothing else, whoever the account is:
    an admin is not jailed by `user_jail`, so the per-account jail cannot express it. The roots
    are allowed and also named as shared roots, so a folder in another account's tree (a room
    shared across accounts lives under the account that opened it) passes the cross-account
    invariant in `_jail_info_allows`. Nested like `user_jail`: under an installed jail the
    result is the intersection (`_intersect_roots`), and a tool that enters its own
    `user_jail` inside this keeps only the overlap. Empty ``roots`` reaches nothing. Reset in a
    ``finally``."""
    roots = [Path(r) for r in (roots or []) if str(r or "").strip()]
    outer = _librarian_scope_ctx.get(None)
    if outer:
        if outer.get("is_admin"):
            allowed = list(roots)
        else:
            allowed = _intersect_roots(roots, outer.get("allowed_roots"))
    else:
        allowed = list(roots)
    token = set_librarian_scope({"is_admin": False, "uid8": "", "allowed_roots": allowed,
                                 "shared_roots": list(allowed)})
    try:
        yield
    finally:
        reset_librarian_scope(token)


def jail_allows(path, *, user_scope_id, user_role=None, mode="read") -> bool:
    """Whether this account's file jail lets it reach ``path``: the question `user_jail`
    enforces inside a tool run, asked from outside one.

    A request handler that serves or stores a file on an account's behalf needs exactly the
    rule that account's own tools obey, and until this existed it could not ask it - the rule
    lived in private functions, so the web file routes carried a hand copy that knew the
    account folder but not the skills, and the save routes carried none. Tool and route now
    ask the same function.

    Same arguments, same meaning as `user_jail`: an empty scope is a direct consumer with no
    account (no jail, True), an admin identity is not jailed (True), anyone else reaches
    their own project tree, the shared folder of every room they were admitted to and, in
    "read" mode, the skills visible to them. The role must come from the caller's
    authenticated identity, never from a request body. A request lane must refuse an
    authenticated account that carries no scope BEFORE asking, because an empty scope here
    means "no account", not "an account that could not be identified".

    Only the per-account half of `is_safe_path`: the static screens (system folders, VAF's
    own data directory, key file names) are a separate question. A route asks those too:
    `vaf.is_vaf_state(path, mode=...)` for VAF's own data (in "read" mode as well, or an
    admin is served the credential stores) and, before storing, `vaf.is_host_config(path)`
    for the home directory's configuration. It neither reads nor
    changes the jail of the run it is called from. ``path`` is resolved, so a link inside an
    allowed folder is judged by where it points. Fail-closed: any error is False.

    A path longer than any file system opens (`vaf.is_overlong_path`) and a network share or
    device path (`vaf.is_remote_path`) are False first, for every caller: resolving the first
    costs time that grows with the square of its length, resolving the second on Windows
    already contacts that host."""
    try:
        from vaf.core.path_jail import is_overlong_path, is_remote_path
        if is_overlong_path(str(path or "")):
            return False
        if is_remote_path(str(path or "")):
            return False
        return account_reaches(os.path.expanduser(str(path)), user_scope_id=user_scope_id,
                               user_role=user_role, mode=mode)
    except Exception:
        return False


def account_reaches(path, *, user_scope_id, user_role=None, mode="read") -> bool:
    """`jail_allows` for a path VAF built itself, from the Documents folder and ids it cleaned:
    the account's rule alone, without the screens for text somebody typed. A home folder may lie
    on a share (a roaming profile, ``\\\\server\\home``), and there every path of VAF's own is
    spelled like one.

    Never for a path from a model, a request or a peer: that is `jail_allows`.

    NAMED BOUNDARY: not on the facade. The folders it is for are VAF's own layout; its callers
    are the workspace routes, the page renderer and the workflow engine."""
    try:
        if not str(user_scope_id or ""):
            return True
        info = compute_user_jail(user_scope_id, user_role, mode=mode)
        return bool(info.get("is_admin")) or _jail_info_allows(info, os.path.abspath(str(path)))
    except Exception:
        return False


def _librarian_jail_ok(abs_path) -> bool:
    """True if abs_path is allowed under the active librarian jail. Fail-closed. No jail set => True."""
    info = _librarian_scope_ctx.get()
    if not info:
        return True
    return _jail_info_allows(info, abs_path)


def _jail_info_allows(info, abs_path) -> bool:
    """The jail's decision for one path, given what compute_user_jail answered. Shared by the
    jail of a running tool (`_librarian_jail_ok`) and the question asked from outside one
    (`jail_allows`), so the two cannot drift. An allowed or shared root counts only where it
    really lies (`vaf.core.session.folder_where_it_lies`). Fail-closed."""
    try:
        import re as _re_j
        from vaf.core.platform import Platform
        from vaf.core.session import folder_where_it_lies
        def _inside(root) -> bool:
            real = folder_where_it_lies(root)
            return real is not None and (target == real or target.is_relative_to(real))
        target = Path(abs_path).resolve()
        if info.get("is_admin"):
            return True  # local admin / machine owner: full access (still bounded by VAF/BLOCKED checks)
        # HARD cross-user invariant: any VAF_Projects/<8-hex> that is not the caller's own is DENIED.
        projects_root = (Platform.documents_dir() / "VAF_Projects").resolve()
        if target == projects_root or target.is_relative_to(projects_root):
            rel = target.relative_to(projects_root)
            first = rel.parts[0] if rel.parts else ""
            if _re_j.fullmatch(r"[0-9a-f]{8}", first) and first != (info.get("uid8") or ""):
                # ONE exception, and it has to live INSIDE this invariant rather than
                # in the allow-list below, because this returns before the list is
                # ever consulted. A room shared across accounts keeps its folder in
                # the tree of the account that opened it, so for every other member
                # the path looks exactly like somebody else's - which it is, and they
                # were admitted to it.
                #
                # It checks the FOLDER and not merely that the caller has one: the
                # allow-list underneath would refuse a foreign path anyway, so the two
                # agree today and no test can tell them apart. It is written the tight
                # way regardless, because the day something else is added to
                # `allowed_roots` is the day the loose form stops being equivalent.
                if not any(_inside(r) for r in (info.get("shared_roots") or [])):
                    return False
        # Positive allow-list: a remote (non-admin) user may only read inside their own allowed roots.
        for r in (info.get("allowed_roots") or []):
            try:
                if _inside(r):
                    return True
            except Exception:
                continue
        return False
    except Exception:
        return False  # fail-closed

def _resolve_folder_alias(path_str: str) -> str:
    """Resolve folder aliases like 'Desktop', 'Documents' to actual paths.
    If Desktop is not accessible, automatically falls back to Documents."""
    from pathlib import Path
    from vaf.core.platform import Platform
    
    path_lower = path_str.lower()
    home = Path.home()

    # LLMs sometimes emit /home/user/ as the home directory.
    # Remap it to the actual home so writes land in the right place.
    import re as _re
    # Use a function replacement so the home path is inserted literally. On
    # Windows str(home) is e.g. "C:\\Users\\me"; passing it as a plain
    # replacement string makes re.sub parse "\U" as a regex escape and raise
    # "bad escape \U" (and would also mangle "\g"/backslashes elsewhere).
    path_str = _re.sub(
        r'^/home/user(?=/|$)',
        lambda _m: str(home),
        path_str,
    )

    # Check if path contains folder alias
    folder_aliases = {
        "desktop": home / "Desktop",
        "documents": home / "Documents",
        "downloads": home / "Downloads",
        "pictures": home / "Pictures",
        "videos": home / "Videos",
        "music": home / "Music",
    }
    
    # German folder names (Windows often uses these, but check on all platforms)
    # Some Linux/macOS users might also have German folder names
    german_mappings = {
        "desktop": ["Desktop", "Arbeitsplatz"],
        "documents": ["Documents", "Dokumente"],
        "pictures": ["Pictures", "Bilder"],
        "videos": ["Videos"],
        "music": ["Music", "Musik"],
        "downloads": ["Downloads", "Herunterladen"],
    }
    
    for key, variants in german_mappings.items():
        for variant in variants:
            variant_path = home / variant
            if variant_path.exists():
                folder_aliases[key] = variant_path
    
    # Helper to check if a path is writable
    def is_writable(path: Path) -> bool:
        """Check if a directory is writable."""
        if not path.exists():
            return False
        try:
            # Try to create a test file
            test_file = path / ".vaf_write_test"
            test_file.touch()
            test_file.unlink()
            return True
        except (PermissionError, OSError):
            return False
    
    # Check if path starts with or contains a folder alias
    for alias, alias_path in folder_aliases.items():
        # Check if path starts with the alias AT A PATH BOUNDARY (the alias alone,
        # or the alias followed by a separator). Without the boundary check a bare
        # filename like "Documentsfile.txt" would be misrouted into ~/Documents/.
        _matched = None
        for _cand in (alias, alias.capitalize()):
            if path_str == _cand or path_str.startswith(_cand + "/") or path_str.startswith(_cand + "\\"):
                _matched = _cand
                break
        if _matched:
            # Replace alias with actual path
            remaining = path_str[len(_matched):].lstrip('\\/')
            
            # Special handling for Desktop: check if writable, fallback to Documents
            if alias.lower() == "desktop":
                if not is_writable(alias_path):
                    # Desktop not writable, use Documents as fallback
                    documents_path = folder_aliases.get("documents", home / "Documents")
                    if documents_path.exists():
                        if remaining:
                            return str(documents_path / remaining)
                        else:
                            return str(documents_path)
            
            if remaining:
                return str(alias_path / remaining)
            else:
                return str(alias_path)
        # Also check for Windows-style paths (Desktop\file.txt)
        if '\\' in path_str or '/' in path_str:
            parts = path_str.replace('\\', '/').split('/')
            if parts[0].lower() == alias:
                # Relative, like the branch above: a rooted rest (`DOCUMENTS///host/share`)
                # would replace the folder when joined, and on Windows `//host/share` is a
                # network share that resolving already contacts.
                remaining = '/'.join(parts[1:]).lstrip('/')
                
                # Special handling for Desktop: check if writable, fallback to Documents
                if alias.lower() == "desktop":
                    if not is_writable(alias_path):
                        # Desktop not writable, use Documents as fallback
                        documents_path = folder_aliases.get("documents", home / "Documents")
                        if documents_path.exists():
                            if remaining:
                                return str(documents_path / remaining)
                            else:
                                return str(documents_path)
                
                return str(alias_path / remaining) if remaining else str(alias_path)
    
    return path_str

# The answers to a write into VAF's own state. They name what to use instead, so the model
# switches to it rather than retrying the file tool: the dedicated tools for the three kinds
# of content that have one, and the settings' own commands for everything else (the MCP
# server list, the tool permissions, the configuration), which none of those tools changes.
VAF_STATE_WRITE_REFUSAL = (
    "Access denied: VAF's own data (tools, skills, workflows, settings) is changed through its "
    "own tools - create_agent_tool, create_skill/update_skill, create_agent_workflow - not the "
    "file tools")
VAF_SETTINGS_WRITE_REFUSAL = (
    "Access denied: this is VAF's own data (settings such as the MCP servers, tool permissions "
    "or the configuration), which the file tools do not change; settings have their own "
    "commands")
_STATE_CONTENT_FOLDERS = frozenset({"custom_tools", "skills", "workflows"})
WEB_UI_WRITE_REFUSAL = (
    f"Access denied: this is {WEB_UI_FOLDER}. Its pages run with the sign-in of everybody who "
    f"opens them, so the file tools do not change it: {WEB_UI_WAY_OUT}")
VAF_STATE_READ_REFUSAL = "Access denied: VAF's own data directory"
REMOTE_PATH_REFUSAL = (
    "Access denied: a network share or device path (\\\\server\\share, //server/share, "
    "\\\\?\\, \\\\.\\) is not opened by the file tools")
ENDLESS_LINKS_REFUSAL = (
    "Access denied: the path leads through links that have no end or are too long; name the file "
    "itself")
PATH_TOO_LONG_REFUSAL = (
    "Access denied: the path is longer than 4096 characters; use a shorter path")


def tool_work_folder(kwargs) -> Tuple[str, str]:
    """``(base_dir, "")`` for a tool that works in ``kwargs["base_dir"]`` (default: the working
    folder), or ``("", refusal)`` when this caller may not work there.

    Six tools take that folder: the four git tools, ``update_codex`` and ``add_memory``. Inside
    a coder run the wrapper (`_base_dir_tool`) hands them the run folder; on the main agent, a
    messenger, an automation, a workflow step and a content-only coder run ``base_dir`` is
    whatever the model wrote. Each tool probes or writes below it first, so the folder is asked
    `project_dir_refusal` before anything touches it, in its order: a network share or device
    path (resolving one on Windows opens the share and sends the account's NTLM login attempt),
    then the home directory, a standard folder itself, VAF's own data or VAF's code, then the
    caller's file jail in write mode. A non-admin works only in its own projects and the shared
    folders of its rooms; an admin and a direct consumer reach every folder the first two
    questions allow.

    The caller is ``user_scope_id``/``user_role`` from the tool's ``identity_kwargs``, which
    the dispatcher assigns over whatever the model wrote. A call that carries neither is a
    direct consumer with no account. A refusal names the folder as given, never resolved: a
    refused '.' must not show the program folder's path to a tenant. A relative folder is read
    against the one this turn works in (`vaf.core.work_folder`), before it is judged. An
    allowed folder is resolved once (``~`` expanded), judged again on that text, and returned as
    exactly that text: the tool works in that folder and not in a same-named one below the
    process's working folder, and a folder swapped for a link between the first answer and the
    resolution resolves elsewhere and meets the rule again. The tools pass the returned text
    as ``expect_folder`` (`run_project_git`, `PersistenceManager`), which refuses the folder
    once it no longer has that real path.
    """
    base_dir = kwargs.get("base_dir") or "."
    from vaf.core.workspace_guard import project_dir_refusal
    scope, role = kwargs.get("user_scope_id"), kwargs.get("user_role")
    try:
        # `~name` of nobody raises here, where os.path would read it as a folder's name.
        given = str(base_dir)
        folder = in_work_folder(Path(given).expanduser() if given.startswith("~") else given)
        reason = project_dir_refusal(folder, user_scope_id=scope, user_role=role)
    except (OSError, RuntimeError, ValueError):
        reason = "it could not be checked"
    if reason:
        return "", (f"❌ Refused: cannot work in '{base_dir}': {reason}. Name a folder you may "
                    "work in as base_dir.")
    try:
        resolved = str(Path(folder).resolve())
    except (OSError, RuntimeError, ValueError):
        return "", f"❌ Refused: cannot work in '{base_dir}': it could not be checked."
    reason = project_dir_refusal(resolved, user_scope_id=scope, user_role=role)
    if reason:
        return "", (f"❌ Refused: cannot work in '{base_dir}': {reason}. Name a folder you may "
                    "work in as base_dir.")
    return resolved, ""
HOST_CONFIG_WRITE_REFUSAL = (
    "Access denied: the home directory's configuration (dot files and folders such as "
    "~/.bashrc, ~/.config or ~/.local, autostart entries) runs or steers programs outside VAF "
    "and is not changed by the file tools; change it in a terminal yourself, or with "
    "host_bash, which asks first")


def _vaf_state_refusal(path) -> str:
    """The refusal for a write into VAF's state at ``path``: the content kinds that have a tool
    of their own get those tools named, everything else the settings answer. Both spellings:
    a link in Documents that points at custom_tools names no content folder itself, its
    target does. The folder set as VAF's web interface has an answer of its own."""
    from vaf.core.data_stores import in_state_roots
    if not in_state_roots(path):
        return WEB_UI_WRITE_REFUSAL
    try:
        real = os.path.realpath(path)
    except (OSError, ValueError):
        real = ""
    parts = {c.casefold() for p in (str(path), real) for c in p.replace("\\", "/").split("/")}
    return VAF_STATE_WRITE_REFUSAL if parts & _STATE_CONTENT_FOLDERS else VAF_SETTINGS_WRITE_REFUSAL


def is_safe_path(path, *, read_only=False):
    """The static screen behind every path-taking tool: (True, absolute path) or (False, the
    refusal). A relative path is read against the folder this turn works in
    (`vaf.core.work_folder`), so a caller opens the path that comes back and never its own
    text. ``read_only=True`` says the caller only reads; the default is the write rule,
    so a caller that forgets the flag can only lose access to VAF's state, never gain a
    write into it."""
    # Before anything below touches the disk (the state check already resolves): on Windows
    # resolving a share path opens an SMB connection to that host with the account's NTLM
    # login attempt, and the path comes from the model, which a page or a mail can steer.
    # Before that, the length: every check below resolves or compares the path, in time that
    # grows with the square of its length, and no file system opens one this long.
    from vaf.core.path_jail import is_overlong_path, is_remote_path, links_without_end
    if is_overlong_path(str(path or "")):
        return False, PATH_TOO_LONG_REFUSAL
    if is_remote_path(str(path or "")):
        return False, REMOTE_PATH_REFUSAL
    # Asked of the text: no file system opens a path with a null byte in it, and what the checks
    # below make of one depends on the system and the Python version.
    if "\0" in str(path or ""):
        return False, "Invalid path"
    try:
        # First resolve folder aliases
        resolved = _resolve_folder_alias(path)
        abs_path = in_work_folder(resolved)
        # Every check below resolves the path, most of them more than once. Links without an
        # end lead nowhere, for a read and a write alike.
        if links_without_end(abs_path):
            return False, ENDLESS_LINKS_REFUSAL

        # VAF's own state is written by its own registries and never by a file tool, for
        # every caller, the machine owner included: the custom tools there are executed at
        # the next agent load, the MCP server list names commands VAF starts, the trust
        # store holds standing tool grants, and skills and workflows steer later turns.
        # Each registry (create_agent_tool, create_skill, create_agent_workflow) checks what
        # it saves; a generic write would skip that and work on every lane at once, the
        # messenger chats, workflows and automations included. The roots are
        # data_stores.roots() less the projects (one list), compared in every spelling. The
        # folder set as VAF's web interface counts for a write as well (is_vaf_state): its
        # pages run with everybody's sign-in.
        # Before the ~/.vaf screen below, so a write into skills/ or workflows/ gets this
        # answer and not the credential-store one.
        #
        # Reading them is refused too (is_vaf_state mode="read"): the same roots hold every
        # account's messages, mail and contacts, the key files, the MCP commands and the
        # tool grants, and a credential read out through a chat or sent on as an attachment
        # outlives anything this instance can revoke. The exceptions are the store rows
        # marked agent_readable (skills, workflows, custom tools), which tools hand the
        # model paths into.
        #
        # The home directory's configuration (vaf.core.workspace_guard.is_host_config: its
        # dot entries, autostart, the Python user site, launch agents) is refused to writes
        # for every caller as well: a file there runs at the next login, shell or Python
        # start, outside every VAF containment, and these tools run unconfirmed on lanes
        # where injected text drives them. host_bash, which asks first, is the owner's way.
        from vaf.core.data_stores import is_vaf_state, one_name
        if read_only:
            if is_vaf_state(abs_path, mode="read"):
                return False, VAF_STATE_READ_REFUSAL
        else:
            if is_vaf_state(abs_path):
                return False, _vaf_state_refusal(abs_path)
            from vaf.core.workspace_guard import is_host_config
            if is_host_config(abs_path):
                return False, HOST_CONFIG_WRITE_REFUSAL

        # CRITICAL: Never allow access to VAF program root (source, config, secrets)
        try:
            # The whole folder above ``vaf``, in a pip install site-packages: a file there runs
            # at every Python start. `in_vaf_code` would protect only the package.
            target = Path(one_name(Path(abs_path).resolve()))
            vaf_root = Path(one_name(_VAF_PROJECT_ROOT))
            if target == vaf_root or target.is_relative_to(vaf_root):
                return False, "Access denied: VAF program directory is protected"
        except (ValueError, OSError):
            pass

        # Block system locations by PATH COMPONENT / PREFIX, not raw substring. A
        # substring match wrongly rejected legitimate paths that merely *contain* a
        # blocked token: the macOS temp dir "/private/var/folders/..." contains "/var",
        # "~/.environment" contains ".env", "C:\\Users\\Windows10Fan" contains "Windows".
        # Absolute roots (/etc, /var, ...) now match the dir itself or anything strictly
        # under it; name-based tokens (.ssh, node_modules, Windows, ...) match only when
        # they are a whole path component.
        norm = abs_path.replace("\\", "/")
        components = norm.split("/")
        # Inside the system temp dir the ABSOLUTE-root screens stand down -
        # they are location screens, and temp IS the location every staging
        # lane writes to (see _TEMP_ROOTS: macOS spells its temp dir
        # /var/folders/..., inside the /var block). The NAME-based tokens
        # (.env, .ssh, id_rsa, ...) keep applying everywhere including temp:
        # they describe what the file IS, not where it lies, and the learn and
        # viewer lanes pin exactly that.
        location = one_name(norm)
        folded = _other_forms(norm)
        in_temp = any(
            location == t or location.startswith(t + "/")
            for t in (one_name(r.replace("\\", "/").rstrip("/")) for r in _TEMP_ROOTS)
            if t
        )
        for blocked in BLOCKED_DIRS:
            if blocked.startswith("/"):
                if in_temp:
                    continue
                if location == blocked or location.startswith(blocked + "/"):
                    return False, f"Access denied: {blocked}"
            elif blocked in components or _is_blocked_name(blocked, folded):
                return False, f"Access denied: {blocked}"
        # A ``.vaf`` component anywhere is refused to every caller, for reads as well, the
        # machine owner included: ~/.vaf holds config.json (every api_key_*, the JWT secret),
        # ssl/ private keys, browser_sessions/ (live cookies), speaker_profiles/ and
        # sessions/, and a project's own .vaf/ (codex, memory) is VAF's memory of that
        # project, not files for a tool. Deny-by-default, so a new folder there is protected
        # the day it is added. The state check above already answered for ~/.vaf itself; this screen also covers the .vaf folders outside the
        # state roots. The only exceptions are the store rows marked agent_readable
        # (vaf.core.data_stores: skills/ and workflows/), compared case-exact in every
        # spelling that lies inside VAF's state, so a differently cased spelling of them is
        # refused rather than let through. Case-folded here, because macOS and Windows open ~/.VAF as ~/.vaf.
        if ".vaf" in (c.casefold() for c in components) or ".vaf" in folded:
            from vaf.core.data_stores import is_agent_readable_state
            if not is_agent_readable_state(abs_path):
                return False, VAF_STATE_READ_REFUSAL
        # Librarian per-user jail (no-op unless a librarian run set the scope contextvar).
        if not _librarian_jail_ok(abs_path):
            return False, "Access denied: outside your own data"
        # Every check above (except the VAF-root check and the jail, which resolve for
        # themselves) ran against the UNRESOLVED path - os.path.abspath follows no
        # symlinks - so a link inside an allowed folder could smuggle in a protected
        # target: the downstream open() follows the link. Resolve, and when the real
        # path differs, ask this same rule about the real one. The nested call does not
        # come back here: a resolved path resolves to itself. One that does not was given
        # back unresolved (links that change meanwhile, or lead in a circle) and is refused,
        # or this would go on for as long as the answer differs. The RETURN VALUE stays the
        # unresolved abs_path - callers pin that.
        real = str(Path(abs_path).resolve())
        if not os.path.isabs(real):
            # On Windows, a Python without the fix of gh-102475: a later part spelled like a drive
            # (`a\C:\x`) comes back as `C:x`, a name in the process's current folder. No file
            # can have such a name, and what lies in that folder must not decide the answer.
            return False, "Invalid path"
        if real != abs_path:
            if str(Path(real).resolve()) != real:
                return False, ENDLESS_LINKS_REFUSAL
            ok, verdict = is_safe_path(real, read_only=read_only)
            if not ok:
                return False, verdict
        return True, abs_path
    except Exception:
        return False, "Invalid path"

def _read_refusal(path: str) -> str:
    """The refusal `is_safe_path` has for reading ``path``, or "". An answer about another path
    (the ``/home/user`` a model writes for the home directory) is none about this one."""
    ok, answer = is_safe_path(path, read_only=True)
    if ok:
        return "" if answer == path else "Invalid path"
    return answer


def _plain_name(name: str) -> bool:
    """Whether no name rule of `is_safe_path` can refuse an entry called ``name``. Anything a
    rule might read as more than one harmless name answers False, and is then asked whole."""
    if "\\" in name or name in BLOCKED_DIRS or name.casefold() == ".vaf":
        return False
    folded = _other_forms(name)
    return not folded or not (".vaf" in folded or any(
        _is_blocked_name(blocked, folded) for blocked in BLOCKED_DIRS
        if not blocked.startswith("/")))


def _holds_no_place(folder: str) -> bool:
    """Whether none of the places `is_safe_path` knows by their location lies in ``folder`` (a
    path without links): VAF's data, its program folder, the system folders, the accounts'
    project folders. Below such a folder an entry's name is all that rule can still refuse.
    The root of a file system or drive answers False: a few names count only directly in it."""
    from vaf.core.data_stores import in_state_roots, one_name, projects_dir
    if os.path.dirname(folder) == folder or in_state_roots(folder, holds=True):
        return False
    try:
        here = Path(one_name(folder))
        places = [_VAF_PROJECT_ROOT, projects_dir().resolve(),
                  *(b for b in BLOCKED_DIRS if b.startswith("/"))]
        return not any(Path(one_name(place)).is_relative_to(here) for place in places)
    except (OSError, ValueError):
        return False


def walk_allowed(root, *, skip=None, wanted=None, stats=False, onerror=None) -> JudgedWalk:
    """Walk ``root`` (a folder, or one file) for a caller, every entry judged by the rule a
    direct read of it gets: `is_safe_path` for reading, the file jail of the running tool
    included. A tool that searches, lists, copies or sends a folder walks with this and opens
    with `JudgedEntry.open`; `vaf.core.path_jail.JudgedWalk` says what it yields, what the
    arguments mean and why reading cannot end at another file than the one that was judged.

    `PathEscape` with `is_safe_path`'s sentence when ``root`` itself is refused.

    `is_safe_path` costs a few hundred microseconds, and a large project holds tens of
    thousands of entries. Its rules are of two kinds: places (VAF's data, the system folders,
    other accounts) and names (``.env``, ``.git``). Below a folder that holds none of the
    places only a name can change the answer, so there an ordinary name takes its folder's.
    `tests/test_walk_allowed.py` compares the two over random trees.

    On the facade as ``vaf.walk_allowed``."""
    ok, answer = is_safe_path(root, read_only=True)
    if not ok:
        raise PathEscape(answer)
    return JudgedWalk(answer, _read_refusal, clear=_holds_no_place, plain=_plain_name,
                      skip=skip, wanted=wanted, stats=stats, onerror=onerror)


def open_allowed(path):
    """One file for a caller to read, binary: judged like `walk_allowed` judges an entry and
    opened as the file that was judged. `PathEscape` with the refusal, or because it is no
    file; ``OSError`` when it cannot be read.

    NAMED BOUNDARY: a folder the caller may enter but not list (mode 0711) is refused, for a
    file directly in it too, because the folder is opened to prove where it is.

    NAMED BOUNDARY, the facade: not there. Its callers are the linter and the coder's own
    looks at a project; ``vaf.walk_allowed`` on a file gives an application the same entry."""
    entry = walk_allowed(path).start()
    if not entry.is_file:
        raise PathEscape(f"{path} is not a file")
    return entry.open()


def _below_projects(path: str) -> str:
    """What of the absolute ``path`` lies below ``VAF_Projects``, or "" for any other path. Read
    from the text alone, as `Platform.documents_dir` or its real path spells the folder, so
    nothing is asked of a share somebody else named."""
    from vaf.core.data_stores import projects_dir
    for base in (os.path.abspath(projects_dir()), os.path.realpath(projects_dir())):
        if path != base and _root_within(path, base):
            return path[len(base):].strip(os.sep)
    return ""


def _stored_refusal(path: str) -> str:
    """`_read_refusal`, without the screens for where a path lies when it is below
    ``VAF_Projects``: that folder is VAF's own, and it may be on a share (a profile on a server)
    or below ``/var`` (a system whose ``/home`` is a link to ``/var/home``). What is left there
    is asked as always: the protected names, VAF's data and code, the account's jail."""
    below = "" if is_overlong_path(path) else _below_projects(path)
    if not below or links_without_end(path) or not all(map(_plain_name, below.split(os.sep))):
        return _read_refusal(path)
    from vaf.core.data_stores import is_vaf_state
    from vaf.core.workspace_guard import in_vaf_code
    if is_vaf_state(path, mode="read"):
        return VAF_STATE_READ_REFUSAL
    if in_vaf_code(path):
        return "Access denied: VAF program directory is protected"
    return "" if _librarian_jail_ok(path) else "Access denied: outside your own data"


def open_stored(path):
    """`open_allowed` for a path VAF wrote down itself, such as an image kept with a chat or the
    document of a learning job: the same rule for the caller, and the file that was judged is
    the one that is opened. Only where ``VAF_Projects`` lies is not held against a file in it
    (`_stored_refusal`).
    ``FileNotFoundError`` when nothing is there any more.

    A path from a model, a request or a peer comes here only after its own screen
    (`is_safe_path`, the file routes' `_allowed_file_path`); one that was not screened is
    `open_allowed`'s.

    NAMED BOUNDARY, the facade: not there. Its callers are `vaf.core.vision_infer.load_image` and
    the learning of a document (`vaf.tools.learn_job`, `learn_document`, the learn button); an
    application reads a file on an account's behalf through ``vaf.walk_allowed``."""
    path = os.fspath(path)
    entry = (JudgedWalk(path, _stored_refusal) if _below_projects(path)
             else walk_allowed(path)).start()
    if entry.is_file:
        return entry.open()
    if is_missing(entry):
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), path)
    raise PathEscape(f"{path} is not a file")


def outgoing_allowed(text):
    """The file a tool was asked to send, judged and opened: ``(file, path, refusal)``. ``file``
    is an `OutgoingFile`, which the caller closes, or None; ``path`` is where the text leads
    (``file://`` and folder names such as ``Downloads`` resolved, a link not), so a path without
    a file means there is none; ``refusal`` is the answer to give instead of sending.

    For every tool that sends an attachment. Whose files it may take is not decided here: the
    tool declares ``file_access`` and `BaseTool` installs the account's jail around it."""
    text = (text or "").strip()
    if not text:
        return None, "", ""
    try:
        entry = walk_allowed(text[7:] if text.lower().startswith("file://") else text).start()
    except PathEscape as e:
        return None, "", str(e)
    try:
        return OutgoingFile.judged(entry), entry.path, ""
    except (PathEscape, OSError) as e:
        return None, "", f"Nothing was sent: could not read {entry.name}: {describe_error(e)}"


def is_missing(entry) -> bool:
    """Whether there is nothing at a judged path (`walk_allowed`'s ``start``), as opposed to a
    folder, a pipe or a device."""
    try:
        entry.stat()
        return False
    except (FileNotFoundError, NotADirectoryError):
        return True


def list_allowed(folder, *, wanted=None, stats=False):
    """What a caller may read directly in ``folder``: ``(dirs, files, left_out)``, judged like
    `walk_allowed`. Raises `PathEscape` for a refused folder, ``OSError`` for one that cannot
    be listed: missing, a file, no permission."""
    def _fail(exc):
        raise exc
    walk = walk_allowed(folder, wanted=wanted, stats=stats, onerror=_fail)
    if not walk.start().is_dir:
        code = errno.ENOTDIR if os.path.lexists(walk.root) else errno.ENOENT
        raise OSError(code, os.strerror(code), str(folder))
    for _here, dirs, files in walk:
        return dirs, files, walk.left_out
    return [], [], walk.left_out


def left_out_note(count: int, verb: str = "shown") -> str:
    """One sentence for what a walk left out, or "". No names: they were not to be read."""
    if not count:
        return ""
    what = "1 entry was" if count == 1 else f"{count} entries were"
    return (f"{what} not {verb}: the file tools do not open them (protected names such as .env, "
            ".git or node_modules, VAF's own data, links to nothing or to a place that may not be "
            "read).")


class ListFilesTool(BaseTool):
    name = "list_files"
    category    = "files"
    identity_kwargs = ("user_role", "user_scope_id")
    file_access = "read"
    permission_level = "read"
    side_effect_class = "none"
    description = "Lists files in a directory."

    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Absolute path"},
            "sort_by": {"type": "string", "enum": ["name", "date", "size"], "description": "Sort order (default: name)"},
            "limit": {"type": "integer", "description": "Max files to return (default: 100)"}
        },
        "required": ["path"]
    }


    def run(self, **kwargs) -> str:
        path = kwargs.get('path', '.')
        sort_by = kwargs.get('sort_by', 'name')
        limit = kwargs.get('limit', 100)
        
        safe, res = is_safe_path(path, read_only=True)
        if not safe: return res
        
        try:
            entries = []
            dirs, files, left_out = list_allowed(res, stats=True)
            for entry in dirs + files:
                try:
                    stat = entry.stat()
                    entries.append({
                        "name": entry.name,
                        "is_dir": entry.is_dir,
                        "size": stat.st_size,
                        "mtime": stat.st_mtime
                    })
                except: pass
            
            # Sorting
            if sort_by == 'date':
                entries.sort(key=lambda x: x['mtime'], reverse=True) # Newest first
            elif sort_by == 'size':
                entries.sort(key=lambda x: x['size'], reverse=True) # Largest first
            else:
                entries.sort(key=lambda x: x['name'].lower())

            # Formatting
            import datetime
            output = f"Directory Listing: {res} (Total files found: {len(entries)}) (Sorted by: {sort_by})\n"
            output += f"{'Type':<6} {'Date':<18} {'Size':<10} {'Name'}\n"
            output += "-"*60 + "\n"
            
            count = 0
            for e in entries:
                if count >= limit:
                    output += f"... (and {len(entries) - limit} more)\n"
                    break
                    
                dt = datetime.datetime.fromtimestamp(e['mtime']).strftime('%Y-%m-%d %H:%M')
                
                if e['is_dir']:
                    size_str = "<DIR>"
                    type_str = "[DIR]"
                else:
                    type_str = "[FILE]"
                    # Size formatting
                    if e['size'] < 1024: size_str = f"{e['size']} B"
                    elif e['size'] < 1024*1024: size_str = f"{e['size']/1024:.1f} KB"
                    else: size_str = f"{e['size']/(1024*1024):.1f} MB"
                
                output += f"{type_str:<6} {dt:<18} {size_str:<10} {e['name']}\n"
                count += 1
            if left_out:
                output += left_out_note(left_out) + "\n"
                
            return output if output else "Empty Directory"
        except Exception as e: return str(e)


class FolderSizeTool(BaseTool):
    name = "folder_size"
    category    = "files"
    identity_kwargs = ("user_role", "user_scope_id")
    file_access = "read"
    permission_level = "read"
    side_effect_class = "none"
    description = "Calculates the total size of a folder (recursive), with optional largest-files preview."

    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Folder path (absolute or relative)"},
            "top_n": {"type": "integer", "description": "Show N largest files (default: 10)"},
            "max_files": {"type": "integer", "description": "Safety cap for scanned files (default: 200000)"},
        },
        "required": ["path"],
    }


    def run(self, **kwargs) -> str:
        path = kwargs.get("path", "")
        top_n = int(kwargs.get("top_n", 10) or 10)
        max_files = int(kwargs.get("max_files", 200000) or 200000)

        if not path:
            return "Error: No path provided."

        safe, abs_path = is_safe_path(path, read_only=True)
        if not safe:
            return abs_path

        root = Path(abs_path)
        if not root.exists():
            return f"Error: Path not found: {abs_path}"
        if not root.is_dir():
            return f"Error: Not a directory: {abs_path}"

        def fmt_size(num_bytes: int) -> str:
            if num_bytes < 1024:
                return f"{num_bytes} B"
            if num_bytes < 1024 * 1024:
                return f"{num_bytes / 1024:.1f} KB"
            if num_bytes < 1024 * 1024 * 1024:
                return f"{num_bytes / (1024 * 1024):.1f} MB"
            return f"{num_bytes / (1024 * 1024 * 1024):.2f} GB"

        total_bytes = 0
        file_count = 0
        dir_count = 0
        largest: List[Tuple[int, str]] = []  # min-heap of (size, path)
        top_n = max(0, min(top_n, 50))

        walk = walk_allowed(abs_path, stats=True)
        try:
            for _here, _dirs, files in walk:
                dir_count += 1

                for entry in files:
                    file_count += 1
                    if file_count > max_files:
                        raise RuntimeError(f"Scan aborted: too many files (> {max_files}).")

                    try:
                        size = entry.stat().st_size
                    except Exception:
                        continue

                    total_bytes += int(size)

                    if top_n > 0:
                        pstr = entry.path
                        if len(largest) < top_n:
                            heapq.heappush(largest, (int(size), pstr))
                        else:
                            if int(size) > largest[0][0]:
                                heapq.heapreplace(largest, (int(size), pstr))
        except RuntimeError as e:
            # Return partial results with explicit warning
            warning = str(e)
        else:
            warning = ""

        largest_sorted = sorted(largest, key=lambda x: x[0], reverse=True)

        out = []
        out.append("### Folder Size")
        out.append(f"Path: {abs_path}")
        out.append(f"Total size: **{fmt_size(total_bytes)}**")
        out.append(f"Files: {file_count}")
        out.append(f"Directories: {dir_count}")
        if walk.left_out:
            out.append(left_out_note(walk.left_out, "counted"))
        if warning:
            out.append(f"\n⚠️ {warning}")
        if largest_sorted:
            out.append("\n**Largest files:**")
            for size, pstr in largest_sorted:
                out.append(f"- {fmt_size(size)} - {pstr}")

        return "\n".join(out)

class ReadFileTool(BaseTool):
    name = "read_file"
    category    = "files"
    identity_kwargs = ("user_role", "user_scope_id")
    file_access = "read"
    permission_level = "read"
    side_effect_class = "none"
    description = """Reads the content of a file. Supports text, PDF, Word (.docx), Excel (.xlsx), PowerPoint (.pptx).

Use this when:
- User asks to read a specific file
- Sub-agent created a file (look for "🔗 EXTRACTED FILE PATHS" in sub-agent result!)
- Need to analyze document content quickly

**IMPORTANT:** If a sub-agent just created a file, the path is already in the conversation context!
Example: research_agent says "Saved to: C:\\...\\report.html" → use read_file("C:\\...\\report.html")

Large files are never a reason to stop: a big text file returns a first window
plus a structure index (headings with line numbers) - continue with
start_line/end_line to read any part. PDFs work the same with first_page/last_page.
Excel workbooks show every visible sheet with the values as Excel displays them and their
formulas; read one sheet with sheet=<name> (a hidden one too) and rows with
start_line/end_line. Their numbers come in English notation: quote them to the person in
theirs.
For semantic analysis across many files, consider librarian_agent instead."""

    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "start_line": {"type": "integer", "description": "First line to return (1-indexed), for an Excel sheet the first row. Use to read a file in sections."},
            "end_line": {"type": "integer", "description": "Last line to return (inclusive), for an Excel sheet the last row. Omit to read to end of file."},
            "sheet": {"type": "string", "description": "Excel only: the name of the sheet to read, as listed in the sheet list; a hidden sheet is read too when named. With start_line/end_line, rows of that sheet."},
            "first_page": {"type": "integer", "description": "PDF only: first page to read (1-indexed). Default 1."},
            "last_page": {"type": "integer", "description": "PDF only: last page to read (inclusive). Omit for the default window from first_page."},
        },
        "required": ["path"]
    }

    # PDF pages returned when no explicit range is asked for. The limit is
    # NAMED to the caller: the honest header says which pages of how many were
    # read and how to continue (first_page=N) - never a bare "(truncated)".
    _PDF_READ_DEFAULT_PAGES = 50

    # This tool budgets its own result, so the dispatch funnel's generic cap
    # (max_result_chars, 2000 in the chat lane) must not cut it again: the cap
    # destroyed exactly the facts a reader needs to continue (measured live: a
    # 2,781-char summary file arrived cut at 2,000 with no line count and no
    # start_line hint, and PDF page windows forced the model into ever-smaller
    # page slices). The exemption's contract (TOOL_ROUTER_ARCHITECTURE.md) is
    # honored by _cap_result below: no branch can return more than
    # _RESULT_CHAR_BUDGET, and the cap always names the total and the range
    # parameters to continue with. Side effect of the declaration, wanted: the
    # error classifier judges results by anchored prefixes only, so file CONTENT
    # containing the word "failed" cannot paint a successful read as an error.
    result_is_deliverable = True
    # What a refused or failed read answers, case for case: is_safe_path's refusals, this
    # tool's own "Error: ..." and "Error reading ...". The answer of a read is the file
    # itself, so a file that starts with "Failed" or "Cannot" is still a read.
    failure_openers = ("Access denied:", "Invalid path", "Error:", "Error reading ")

    # One ceiling for every branch (was three byte-similar hand copies in the
    # docx/xlsx/pptx branches, each ending in a factless "... (truncated)").
    _RESULT_CHAR_BUDGET = 15000
    # Text window target: whole lines up to this many chars, leaving headroom
    # inside _RESULT_CHAR_BUDGET for the header and the structure index.
    _TEXT_WINDOW_CHARS = 12000
    # Structure index: at most this many heading lines.
    _INDEX_MAX_ENTRIES = 50

    def run(self, **kwargs) -> str:
        result = self._read(**kwargs)
        return self._cap_result(result)

    def _cap_result(self, result: str) -> str:
        """The bounded-output promise behind result_is_deliverable, in one place.

        The text branch windows itself below the budget; this ceiling is for the
        branches whose natural unit is not characters (a 50-page PDF window, a
        dense spreadsheet) and for absurd explicit ranges. It cuts at a line
        boundary and names the facts: how much of how much, and which range
        parameters continue the read."""
        text = str(result)
        if len(text) <= self._RESULT_CHAR_BUDGET:
            return text
        cut = text.rfind("\n", 0, self._RESULT_CHAR_BUDGET)
        if cut < self._RESULT_CHAR_BUDGET // 2:
            # One enormous line (minified files): a "line boundary" cut would
            # keep almost nothing, so cutting mid-line is the honest choice.
            cut = self._RESULT_CHAR_BUDGET
        return (f"{text[:cut]}\n\n[Output capped at {cut:,} of {len(text):,} chars. "
                f"Read a smaller part: PDFs with first_page/last_page, "
                f"text with start_line/end_line.]")

    def _read(self, **kwargs) -> str:
        path = kwargs.get('path', '')
        start_line = kwargs.get('start_line')
        end_line = kwargs.get('end_line')
        # Judged once; every branch below opens this entry, never the path again, so what is
        # read is the file that was judged, whatever stands at its name by then.
        try:
            entry = walk_allowed(path).start()
        except PathEscape as e:
            refusal = str(e)
            return refusal if refusal.startswith(self.failure_openers) else f"Error: {refusal}"
        try:
            if not entry.is_file:
                return "Error: File not found." if is_missing(entry) else "Error: Not a file."

            # Get file extension
            file_path = Path(entry.path)
            ext = file_path.suffix.lower()

            # An image is not text: its bytes read as noise and fill the context. The model
            # looks at images through analyze_image, which takes this very path under the
            # same read boundary - so say that instead, with the size when it can be read.
            from vaf.tools.vision import AnalyzeImageTool
            if ext in AnalyzeImageTool._IMAGE_SUFFIXES:
                size = ""
                try:
                    from PIL import Image
                    with entry.open() as fh, Image.open(fh) as _im:
                        size = f", {_im.width}x{_im.height} px"
                except Exception:
                    pass
                return (f"{file_path.name} is an image ({ext[1:].upper()}{size}). You do not see "
                        f"images directly: call analyze_image(image_path=\"{entry.path}\", "
                        "prompt=\"<what you need to know>\") to look at it.")
            
            # ═══════════════════════════════════════════════════════════
            # PDF Files
            # ═══════════════════════════════════════════════════════════
            if ext == '.pdf':
                try:
                    from vaf.core.pdf_extract import extract_pdf_markdown, format_pdf_read_result
                    # Shared extractor: pdfplumber markdown (headings + tables), PyPDF2 + OCR
                    # fallbacks. The shared formatter renders the result honestly (page range
                    # covered, continuation hint, named OCR reason) - the hand-rolled 15k cut
                    # with its guessed "no embedded text?" message lived here twice (this tool
                    # + the librarian) and destroyed the facts the extractor already knew.
                    first = max(1, int(kwargs.get('first_page') or 1))
                    last = kwargs.get('last_page')
                    window = (max(0, int(last) - first + 1) if last
                              else self._PDF_READ_DEFAULT_PAGES)
                    with entry.open() as fh:
                        res_md = extract_pdf_markdown(
                            fh, max_pages=window, ocr_fallback=True, first_page=first)
                    return format_pdf_read_result(res_md, file_name=file_path.name)

                except ImportError:
                    return "Error: PDF support not installed. Run: pip install pdfplumber PyPDF2"
                except Exception as e:
                    err_str = str(e)
                    hint = " For AES-encrypted PDFs run: pip install pycryptodome" if ("PyCryptodome" in err_str or "AES" in err_str) else ""
                    return f"Error reading PDF: {describe_error(e)}{hint}"
            
            # ═══════════════════════════════════════════════════════════
            # Word Documents (.docx)
            # ═══════════════════════════════════════════════════════════
            elif ext == '.docx':
                try:
                    from vaf import document_text
                    with entry.open() as fh:
                        document = document_text(fh, kind="docx", queue_key=kwargs.get("user_scope_id"))
                    full_text = document.text
                    # No local cut: _cap_result is the one ceiling, and it names the facts.
                    return f"### Word Document: {file_path.name}\n**Paragraphs:** {document.paragraphs}\n**Tables:** {document.tables}\n\n{full_text}"
                    
                except ImportError:
                    return "Error: Word document support not installed. Run: pip install python-docx"
                except Exception as e:
                    return f"Error reading Word document: {describe_error(e)}"
            
            # ═══════════════════════════════════════════════════════════
            # Excel Files (.xlsx, .xlsm, .xls)
            # ═══════════════════════════════════════════════════════════
            elif ext in ('.xlsx', '.xlsm', '.xls'):
                try:
                    from vaf.core.workbook_model import workbook_text
                    sheet = kwargs.get('sheet')
                    # Every sheet as Excel shows it, with formulas, framed as data and
                    # budgeted below _RESULT_CHAR_BUDGET; one sheet and its rows with
                    # sheet / start_line / end_line. An .xls is refused in the opener's words.
                    # Deliberate: locale "en". The reader is the model, which reads en
                    # grouping most reliably (in de "1.798" is one thousand seven hundred
                    # and ninety-eight, a silent wrong total when misread); the header states
                    # the separators, every date carries its ISO value, the person still sees
                    # their language in the viewer and in the reply, and the only language
                    # lookup a tool has creates a workspace folder for a nameless tenant.
                    # calculate="on": a workbook a script wrote holds its formulas without
                    # values, and an empty total read as "nothing" is a wrong answer. The
                    # framework calculates them once per file and account with LibreOffice,
                    # never writes the file, and the text says the values are VAF's.
                    with entry.open() as fh:
                        text = workbook_text(
                            fh, sheet=str(sheet) if sheet not in (None, "") else None,
                            first_row=int(start_line or 1),
                            last_row=int(end_line) if end_line is not None else None,
                            max_chars=self._TEXT_WINDOW_CHARS, locale="en",
                            more_hint="Continue with sheet={sheet}, start_line={row}.",
                            queue_key=kwargs.get("user_scope_id"), calculate="on")
                    return f"### Excel File: {file_path.name}\n{text}"
                except ImportError:
                    return "Error: Excel support not installed. Run: pip install \"vaf[docs]\""
                except KeyError as e:
                    message = e.args[0] if e.args else "no such sheet in this workbook"
                    return f"Error: {message}. Name one of its sheets; a read without sheet lists them all."
                except Exception as e:
                    return f"Error reading Excel file: {describe_error(e)}"
            
            # ═══════════════════════════════════════════════════════════
            # PowerPoint Files (.pptx)
            # ═══════════════════════════════════════════════════════════
            elif ext == '.pptx':
                try:
                    from vaf import document_text
                    with entry.open() as fh:
                        full_text = document_text(fh, kind="pptx", queue_key=kwargs.get("user_scope_id")).text
                    # No local cut: _cap_result is the one ceiling, and it names the facts.
                    return f"### PowerPoint: {file_path.name}\n{full_text}"
                    
                except ImportError:
                    return "Error: PowerPoint support not installed. Run: pip install python-pptx"
                except Exception as e:
                    return f"Error reading PowerPoint file: {describe_error(e)}"
            
            # ═══════════════════════════════════════════════════════════
            # Text Files (default)
            # ═══════════════════════════════════════════════════════════
            else:
                with io.TextIOWrapper(entry.open(), encoding='utf-8', errors='ignore') as f:
                    lines = f.readlines()
                total_lines = len(lines)
                if start_line is not None or end_line is not None:
                    s = max(1, int(start_line or 1)) - 1  # convert to 0-indexed
                    e = int(end_line) if end_line is not None else total_lines
                    selected = lines[s:e]
                    header = f"[Lines {s+1}-{min(e, total_lines)} of {total_lines} total]\n"
                    return header + "".join(selected)
                content = "".join(lines)
                if len(content) <= self._TEXT_WINDOW_CHARS:
                    return content
                # Large text file: a WINDOW plus the facts, never a blind cut.
                # Same shape as the PDF lane (default window, honest header,
                # continuation hint), in the unit text actually has: lines. The
                # structure index gives line numbers to jump to, so the reader
                # is not blind about everything outside the window.
                window: list = []
                used = 0
                for line in lines:
                    if window and used + len(line) > self._TEXT_WINDOW_CHARS:
                        break
                    window.append(line)
                    used += len(line)
                shown = len(window)
                cont = (f" Continue with start_line={shown + 1}, or jump via the structure index."
                        if shown < total_lines else "")
                header = f"[Lines 1-{shown} of {total_lines} total | {len(content):,} chars.{cont}]\n"
                index = self._structure_index(lines)
                return header + (index + "\n" if index else "") + "".join(window)

        except Exception as e:
            # Opened like every other failure here, so a caller that judges the answer by its
            # start (the coder's read-before-edit, the chat lane's status) sees a failed read,
            # not a file whose text is an OS message.
            return f"Error: could not read {path}: {e}"

    def _structure_index(self, lines: list) -> str:
        """Markdown heading index with line numbers, for jumping with start_line.

        Deterministic and free (no model call): atx headings only, which is what
        the files this lane produces and receives actually carry (summaries,
        transcripts, reports are written as Markdown). Fewer than three headings
        is no structure worth a block; over the cap, the tail is counted rather
        than silently dropped."""
        entries = []
        in_fence = False
        for i, line in enumerate(lines, start=1):
            stripped = line.strip()
            if stripped.startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            hashes = len(stripped) - len(stripped.lstrip("#"))
            if 1 <= hashes <= 6 and stripped[hashes:hashes + 1] == " ":
                entries.append(f"  line {i}: {stripped[:100]}")
        if len(entries) < 3:
            return ""
        shown = entries[:self._INDEX_MAX_ENTRIES]
        more = len(entries) - len(shown)
        block = "[Structure index]\n" + "\n".join(shown)
        if more > 0:
            block += f"\n  (+{more} more headings)"
        return block

class WriteFileTool(BaseTool):
    """Write one file whole.

    NAMED BOUNDARY: the agent's own write names no revision - it is the author of the
    change, and a model that re-reads before every write gains nothing a revision would add.
    What protects the person is the other side: the editors' saves name the revision they
    were edited from (`vaf.core.file_revision`), so the person's next save after this write
    is refused instead of erasing it, and an editor holding unsaved changes shows the
    rewrite as a banner rather than being reloaded over (web/app/page.tsx, document_ready).
    """
    name = "write_file"
    category    = "files"
    # session_id: the chat the written file is announced to (assigned by the funnel, the
    # caller's own chat or None), never a value the model writes into the call.
    identity_kwargs = ("user_role", "user_scope_id", "session_id")
    file_access = "write"
    permission_level = "write"
    side_effect_class = "reversible"
    description = (
        "Writes content to a file (creates or overwrites). Use for saving any single-file "
        "artifact the content of which you already have (html, svg, txt, code, ...). "
        "A relative path lands in the current chat workspace; an absolute or ~ path is "
        "honored (VAF's own directory, system locations and the home directory's "
        "configuration, such as ~/.bashrc, ~/.config or ~/.local, are protected). "
        "For files PRODUCED BY CODE in python_sandbox (images, PDFs), do NOT route them "
        "through here as base64 - use the sandbox's export_files parameter instead (large "
        "base64 gets truncated in context). content_base64 exists only for SMALL binary "
        "data you already hold. For multi-file code projects use coding_agent instead."
    )
    input_examples = [
        {"path": "chart.svg", "content": "<svg xmlns=\"http://www.w3.org/2000/svg\">...</svg>"},
        {"path": "report/summary.md", "content": "# Summary\n..."},
        {"path": "diagram.png", "content_base64": "iVBORw0KGgoAAAANSUhEUgAA..."},
    ]

    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "content": {"type": "string", "description": "Text content (UTF-8). Use content_base64 for binary files."},
            "content_base64": {"type": "string", "description": "Base64-encoded binary content (png/jpg/pdf/...). Mutually exclusive with content."}
        },
        "required": ["path"]
    }

    # Weak models often send synonyms; repair_tool_input (R0) remaps them to
    # the canonical names before dispatch. Kept OFF the model-facing schema
    # above (live incident: a local model sent file_path/message and the
    # write was silently lost).
    input_aliases = {
        "path": ["file_path", "filepath", "filename", "file"],
        # "file_content" observed live (live incident: a 4B model burned
        # four calls on it before finding a mapped name).
        "content": ["message", "text", "body", "data", "file_content", "contents"],
    }


    def run(self, **kwargs) -> str:
        path = kwargs.get('path', '')
        content = kwargs.get('content', '')
        # Binary lane: content_base64 decodes to raw bytes (png/jpg/pdf/... - the
        # sandbox can render and print base64, but a str content cannot carry
        # binary). Exactly one of content / content_base64 must be provided;
        # explicit content="" (create an empty file) stays valid.
        _b64 = kwargs.get('content_base64') or ''
        if _b64:
            if (content or '') != '':
                return "Tool Error: pass either content OR content_base64, not both."
            try:
                import base64 as _b64mod
                import binascii as _binascii
                _data = _b64mod.b64decode(_b64, validate=True)
            except (_binascii.Error, ValueError):
                return "Tool Error: content_base64 is not valid base64 data."
        elif 'content' not in kwargs or kwargs.get('content') is None:
            return "Tool Error: provide content (text) or content_base64 (binary)."
        else:
            _data = (content or "").encode("utf-8")
            # An Excel workbook is a zip package: text written under its name is a file
            # Excel cannot open, reported here as written (CSV text saved as Budget.xlsx).
            if os.path.splitext(str(path or ""))[1].lower() in (".xlsx", ".xlsm"):
                from vaf.core.tool_dispatch import advise_tools
                advise_tools("edit_spreadsheet")
                return ("Tool Error: an Excel workbook is not text, so write_file does not "
                        "write one from content. Create or change it with edit_spreadsheet "
                        "(values, formulas, formats), or pass the workbook's own bytes as "
                        "content_base64.")
        # Main-agent calls inject the chat workspace: a relative path ("chart.svg")
        # resolves there instead of against the process cwd (which is the protected
        # VAF root when the backend runs from the repo, so it would be denied).
        _ws = kwargs.get('_session_workspace') or ""
        if _ws and path and not os.path.isabs(os.path.expanduser(str(path))):
            path = os.path.join(str(_ws), str(path))
        safe, res = is_safe_path(path)
        if not safe: return res

        # Reroute writes that would land loose in the home directory into
        # Documents/VAF, so the agent neither creates arbitrary home-level dirs
        # (e.g. ~/my_project/) nor leaves a cwd-relative bare filename at the home
        # root (e.g. a workflow write_file step with path="draft" run from a
        # process whose cwd is the home dir). An EXPLICIT absolute or ~-anchored
        # target is the user's deliberate choice (e.g. ~/notes.md) and is written in
        # place; the home directory's dot entries never get here (is_safe_path refuses
        # them as its configuration).
        _explicit_target = os.path.isabs(os.path.expanduser(path or ""))
        try:
            from vaf.core.platform import Platform as _Plat
            _home = Path.home()
            # Resolve BOTH sides: is_safe_path's os.path.abspath symlink-resolves the
            # cwd, but $HOME may itself be an unresolved symlink - comparing raw would
            # miss a home write on such setups and re-open the litter-the-home bug.
            _rel = Path(res).resolve().relative_to(_home.resolve())   # ValueError if not under home
            _first = _rel.parts[0] if _rel.parts else None
            _multi_segment = len(_rel.parts) > 1
            _known_home_dirs = {
                "Documents", "Downloads", "Desktop", "Pictures", "Videos", "Music",
                "Dokumente", "Bilder", "Musik", "Herunterladen",  # German
                "VAF", ".vaf", ".config", ".local", ".cache", ".ssh",
            }
            _out = _Plat.get_vaf_output_dir()
            if _first and _first not in _known_home_dirs and not (_home / _first).exists():
                # New home-level target. An unrecognized multi-segment home dir is always
                # rerouted; an explicit single new file (e.g. "create ~/todo.txt") is the
                # user's choice and written in place.
                if _multi_segment or not _explicit_target:
                    res = str(_out / _rel)
            elif len(_rel.parts) == 1 and _first not in _known_home_dirs and not _explicit_target:
                # Existing bare file at the home root reached via a cwd-relative name
                # - reroute so it lands in a servable root.
                # An explicit ~/x or /home/x overwrite happens in place.
                res = str(_out / _rel)
        except ValueError:
            pass  # not under home - keep the resolved path
        except Exception as _guard_err:
            # Log if the home-reroute guard fails instead of swallowing the error,
            # so unexpected failures stay visible.
            import logging
            logging.getLogger(__name__).warning("write_file home-reroute guard skipped: %s", _guard_err)

        import time

        # Retry mechanism for file locking issues (especially on Windows)
        max_retries = 3
        retry_delay = 0.1  # 100ms between retries
        
        for attempt in range(max_retries):
            try:
                # Ensure parent directory exists
                parent_dir = os.path.dirname(res)
                if parent_dir and not os.path.exists(parent_dir):
                    try:
                        os.makedirs(parent_dir, exist_ok=True)
                    except PermissionError as pe:
                        # Desktop might have permission issues, try Documents as fallback (cross-platform)
                        from vaf.core.platform import Platform
                        if "desktop" in res.lower():
                            # NOTE: no local pathlib import here - a function-local
                            # 'from pathlib import Path' shadows the module-level Path
                            # for the WHOLE function scope and killed the home-reroute
                            # guard above with an UnboundLocalError on every call.
                            fallback = Path.home() / "Documents"
                            if fallback.exists():
                                # Replace Desktop with Documents in path
                                filename = os.path.basename(res)
                                res = str(fallback / filename)
                                parent_dir = str(fallback)
                                try:
                                    os.makedirs(parent_dir, exist_ok=True)
                                except:
                                    return f"❌ Permission error: Could not write to Desktop or Documents. Path: {res}"
                        else:
                            # Generic permission error message (OS-independent)
                            return f"❌ Permission error: Access denied to '{parent_dir}'"
                
                # On Windows, files can be locked even after closing
                # Use atomic write pattern: write to temp file, then rename
                import tempfile
                import shutil
                
                # Create temp file in same directory (for atomic rename)
                temp_dir = os.path.dirname(res) or '.'
                temp_fd, temp_path = tempfile.mkstemp(
                    prefix='vaf_',
                    suffix='.tmp',
                    dir=temp_dir
                )
                
                try:
                    # Write to temp file
                    # Bytes were prepared above (text encoded / base64 decoded);
                    # writing bytes avoids platform newline translation breaking
                    # the size verification.
                    data = _data
                    with os.fdopen(temp_fd, "wb") as f:
                        f.write(data)
                        f.flush()  # Ensure data is written
                        os.fsync(f.fileno())  # Force write to disk (OS-independent)
                    
                    # Atomic rename (works on all OS)
                    # On Windows, this will fail if file is locked
                    if os.path.exists(res):
                        # Remove existing file first (on Windows, rename fails if target exists)
                        try:
                            os.remove(res)
                        except PermissionError:
                            # File is locked - wait and retry
                            os.remove(temp_path)  # Clean up temp file
                            if attempt < max_retries - 1:
                                time.sleep(retry_delay * (attempt + 1))  # Exponential backoff
                                continue
                            raise
                    
                    # Atomic rename
                    try:
                        shutil.move(temp_path, res)
                    except PermissionError:
                        # Desktop might not be writable, try Documents as fallback (cross-platform)
                        from vaf.core.platform import Platform
                        if "desktop" in res.lower():
                            fallback = Path.home() / "Documents"
                            if fallback.exists():
                                # Replace Desktop with Documents in path
                                filename = os.path.basename(res)
                                fallback_path = str(fallback / filename)
                                # Move temp file to Documents instead
                                try:
                                    shutil.move(temp_path, fallback_path)
                                    res = fallback_path  # Update res for verification
                                except Exception as e:
                                    os.remove(temp_path)  # Clean up temp file
                                    if attempt < max_retries - 1:
                                        time.sleep(retry_delay * (attempt + 1))
                                        continue
                                    raise
                        else:
                            # Not a Desktop path, re-raise
                            os.remove(temp_path)  # Clean up temp file
                            raise
                    
                    # Verify file was written correctly
                    # Check if we used Documents fallback (original path had Desktop but res now has Documents)
                    used_fallback = "desktop" in path.lower() and "documents" in res.lower()
                    success = False
                    if os.path.exists(res) and os.path.getsize(res) == len(data):
                        success = True
                    else:
                        try:
                            if os.path.exists(res) and os.path.getsize(res) > 0:
                                success = True
                        except Exception:
                            pass
                    if success:
                        # Emit file_created for all written files so Web UI shows a download/open link.
                        # Session resolution order matters (emit-site scoping invariant): the
                        # session injected for THIS call wins; the env var / process-global
                        # fallback is only for legacy sub-agent processes, where it is
                        # per-process anyway. On a multi-user server the global fallback could
                        # attribute the file to another user's session.
                        try:
                            # One resolver: context first, process boundary second.
                            from vaf.core.subagent_ipc import get_current_session_id
                            _sid = kwargs.get('session_id') or get_current_session_id()
                            if _sid:
                                from vaf.core.agent_events import announce_file
                                announce_file(_sid, res, title=os.path.basename(res))
                        except Exception:
                            pass
                        # When a document file is saved, also open it in the Document Editor.
                        # HTML files are NOT opened in the doc editor — they get the blue download chip instead.
                        _doc_extensions = (".md", ".txt", ".docx")
                        if res.lower().endswith(_doc_extensions):
                            try:
                                from vaf.core.subagent_ipc import get_current_session_id
                                _sid2 = kwargs.get('session_id') or get_current_session_id()
                                if _sid2:
                                    from vaf.core.agent_events import announce_document
                                    announce_document(
                                        _sid2, res,
                                        title=os.path.basename(res)
                                    )
                            except Exception:
                                pass
                        # Main-agent calls (workspace injected): flag writes that land
                        # OUTSIDE the chat workspace in the same turn - the UI file
                        # browser only shows the workspace, so the model can correct
                        # itself before telling the user "the file is ready" (live
                        # case: deliverable copied to the VAF_Projects root, invisible
                        # to LAN clients). Informational only - explicit absolute
                        # targets stay allowed for the admin.
                        _ws_note = ""
                        try:
                            if _ws:
                                _res_r = Path(res).resolve()
                                _ws_r = Path(str(_ws)).resolve()
                                if not (_res_r == _ws_r or _res_r.is_relative_to(_ws_r)):
                                    _ws_note = (
                                        " (WARNING: this file is OUTSIDE the chat workspace and "
                                        "will NOT appear in the user's UI file browser. If it is "
                                        "the user's deliverable, save it AGAIN now with just the "
                                        "filename as a relative path so it lands in the workspace, "
                                        "and report THAT path to the user)"
                                    )
                        except Exception:
                            _ws_note = ""
                        if used_fallback:
                            return f"File written successfully to {res} (Desktop not writable, saved to Documents instead){_ws_note}"
                        return f"File written successfully to {res}{_ws_note}"
                    return f"⚠️ File written but size verification failed: {res}"
                        
                except Exception as e:
                    # Clean up temp file on error
                    try:
                        if os.path.exists(temp_path):
                            os.remove(temp_path)
                    except:
                        pass
                    raise
                    
            except PermissionError as e:
                if attempt < max_retries - 1:
                    time.sleep(retry_delay * (attempt + 1))
                    continue
                # Final attempt failed - return detailed error
                error_msg = str(e).lower()
                if 'denied' in error_msg or 'permission' in error_msg:
                    return (
                        f"❌ Permission denied: Cannot write to {res}\n"
                        f"Possible causes:\n"
                        f"- File is open in another program (editor, browser, etc.)\n"
                        f"- Insufficient file permissions\n"
                        f"- File is read-only\n"
                        f"Solution: Close any programs using this file and try again."
                    )
                return f"❌ Permission error: {e}"
            except OSError as e:
                if attempt < max_retries - 1:
                    time.sleep(retry_delay * (attempt + 1))
                    continue
                # Final attempt failed - return detailed error
                error_msg = str(e).lower()
                if 'locked' in error_msg or 'in use' in error_msg or 'being used' in error_msg:
                    return (
                        f"❌ File is locked: {res}\n"
                        f"The file is currently being used by another program.\n"
                        f"Please close any programs that have this file open and try again."
                    )
                elif 'no space' in error_msg or 'disk full' in error_msg:
                    return f"❌ Disk full: Cannot write to {res}. Free up disk space and try again."
                elif 'path too long' in error_msg:
                    return f"❌ Path too long: {res}. Use a shorter path."
                return f"❌ OS error: {e}"
            except Exception as e:
                # Generic error with clear message
                error_type = type(e).__name__
                return f"❌ Error writing file ({error_type}): {e}\nFile: {res}"


class EditFileTool(BaseTool):
    """Surgical search/replace edit of an EXISTING file - the alternative to rewriting the
    whole file with write_file. Modeled on Claude Code's exact old->new string replacement:
    each edit's `search` must match the file EXACTLY and UNIQUELY. All edits are applied
    all-or-nothing against the original buffer, then written once via WriteFileTool (so the
    home-reroute and atomic write are inherited). The per-user jail is installed by run()
    around the whole body - it cannot be left to the inner WriteFileTool call, which is
    handed no scope and would run unconfined."""


    identity_kwargs = ("user_role", "user_scope_id")
    file_access = "write"
    name = "edit_file"
    category    = "files"
    permission_level = "write"
    side_effect_class = "reversible"
    description = (
        "Change ONLY specific parts of an EXISTING file via search/replace, instead of "
        "rewriting the whole file. For each edit give the exact `search` text (with enough "
        "surrounding context that it is UNIQUE in the file) and its `replace`. PREFERRED over "
        "write_file for editing an existing file - it preserves everything you do not touch."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path to the EXISTING file to edit."},
            "edits": {
                "type": "array",
                "description": "One or more search/replace edits, applied together (all-or-nothing).",
                "items": {
                    "type": "object",
                    "properties": {
                        "search": {"type": "string", "description": "Exact text to find - must be unique in the file."},
                        "replace": {"type": "string", "description": "Text to replace it with."},
                    },
                    "required": ["search", "replace"],
                },
            },
        },
        "required": ["path", "edits"],
    }

    @staticmethod
    def _nearby(text: str, needle_first_line: str) -> str:
        """A few lines around the closest line to help the model retarget on a miss."""
        lines = text.splitlines()
        key = (needle_first_line or "").strip()
        for i, ln in enumerate(lines):
            if key and key in ln:
                lo, hi = max(0, i - 3), min(len(lines), i + 4)
                return "\n".join(lines[lo:hi])
        return "\n".join(lines[:6])

    @staticmethod
    def _locate(original: str, search: str):
        """Byte span (start, end) of `search` in `original`, or 'not_found' / 'ambiguous'.

        Exact match first; then a line-based fallback tolerant of carriage returns and
        trailing whitespace. The fallback only LOCATES the span - the original bytes are what
        get replaced, so nothing is silently normalized."""
        count = original.count(search)
        if count == 1:
            s = original.index(search)
            return (s, s + len(search))
        if count > 1:
            return "ambiguous"
        # Fallback: match line-by-line ignoring CR and trailing whitespace.
        def _n(line: str) -> str:
            return line.replace("\r", "").rstrip()
        o_lines = original.splitlines(keepends=True)
        s_norm = [_n(l) for l in search.splitlines()]
        if not s_norm:
            return "not_found"
        hits = []
        for i in range(len(o_lines) - len(s_norm) + 1):
            if [_n(o_lines[i + j]) for j in range(len(s_norm))] == s_norm:
                start = sum(len(o_lines[k]) for k in range(i))
                end = start + sum(len(o_lines[i + j]) for j in range(len(s_norm)))
                hits.append((start, end))
        if len(hits) == 1:
            return hits[0]
        return "ambiguous" if len(hits) > 1 else "not_found"


    def run(self, **kwargs) -> str:
        path = kwargs.get("path", "")
        edits = kwargs.get("edits")
        # Weak models sometimes pass a single {search,replace} or flat search/replace.
        if isinstance(edits, dict):
            edits = [edits]
        if not edits and ("search" in kwargs and "replace" in kwargs):
            edits = [{"search": kwargs.get("search", ""), "replace": kwargs.get("replace", "")}]
        if not path:
            return "Error: edit_file needs a 'path'."
        if not edits or not isinstance(edits, list):
            return "Error: edit_file needs 'edits' - a list of {search, replace} objects."

        safe, res = is_safe_path(path)
        if not safe:
            return res
        if not os.path.isfile(res):
            return (f"Error: edit_file target does not exist: {path}. "
                    "edit_file changes an EXISTING file; use write_file to create a new one.")
        try:
            with open(res, "r", encoding="utf-8") as f:
                original = f.read()
        except Exception as e:
            return f"Error: could not read {path}: {e}"

        # Phase 1 - locate every edit as a UNIQUE byte span in the ORIGINAL (all-or-nothing).
        spans = []  # (start, end, replace, edit_number)
        for i, ed in enumerate(edits, 1):
            if not isinstance(ed, dict) or "search" not in ed or "replace" not in ed:
                return f"Error: edit {i} must be an object with 'search' and 'replace'."
            search, replace = ed.get("search", ""), ed.get("replace", "")
            if not search:
                return f"Error: edit {i} has an empty 'search'."
            if search == replace:
                continue  # no-op edit
            loc = self._locate(original, search)
            if loc == "not_found":
                # Idempotency: old anchor gone AND the replacement already present -> already
                # applied (e.g. a retry). Skip rather than fail the whole call.
                _sfirst = (search.splitlines()[0].strip() if search.splitlines() else search.strip())
                if replace and replace in original and _sfirst and _sfirst not in original:
                    continue
                # Whole-file rewrite disguised as an edit: a weaker model "edits" by pasting the
                # entire old file as `search` and the entire new file as `replace`; a few chars of
                # drift then break the exact match. When the search covers essentially the WHOLE
                # file, `replace` IS the intended new file, so rescue the work as a write_file
                # rather than trashing it. Gated to the sole edit covering ~the whole file — a
                # partial huge chunk's `replace` is only a fragment and writing it would destroy
                # the rest of the file (there is nothing safe to rescue there).
                if len(edits) == 1 and replace.strip() and len(search) >= 0.9 * max(1, len(original)):
                    write_res = WriteFileTool().run(path=res, content=replace)
                    _wr = str(write_res)
                    if _wr.startswith("❌") or _wr.startswith("Error"):
                        return write_res
                    return (f"Edited {os.path.basename(res)}: the search covered essentially the whole "
                            f"file, so this was a full rewrite - applied via write_file. For a rewrite, "
                            f"call write_file directly; keep edit_file for small, surgical changes.")
                _hint = ""
                if len(search) > 2000:
                    _hint = ("\nThis search block is very large. To rewrite the whole file use write_file "
                             "with the new content; for a targeted change use a smaller, exact search.")
                return (f"EDIT FAILED: edit {i}'s search block was not found - read_file the region "
                        f"and copy the EXACT text (including indentation). Nothing was written.{_hint}\n"
                        f"--- nearest region ---\n{self._nearby(original, _sfirst)}")
            if loc == "ambiguous":
                return (f"EDIT FAILED: edit {i}'s search block is not unique - add more surrounding "
                        f"context so it matches exactly once. Nothing was written.")
            spans.append((loc[0], loc[1], replace, i))

        if not spans:
            return "Error: edit_file made no change (nothing to apply, or every edit was already applied)."

        # Reject overlapping edits - a sequential replace would corrupt them.
        spans.sort()
        for a, b in zip(spans, spans[1:]):
            if a[1] > b[0]:
                return (f"EDIT FAILED: edits {a[3]} and {b[3]} target overlapping regions - "
                        f"combine them into one edit. Nothing was written.")

        # Apply span-based (order-independent, atomic), then ONE write via WriteFileTool.
        parts, last = [], 0
        for start, end, replace, _ in spans:
            parts.append(original[last:start])
            parts.append(replace)
            last = end
        parts.append(original[last:])
        new_content = "".join(parts)
        if new_content == original:
            return "Error: edit_file produced no change."

        write_res = WriteFileTool().run(path=res, content=new_content)
        _wr = str(write_res)
        if _wr.startswith("❌") or _wr.startswith("Error"):
            return write_res
        return f"Edited {os.path.basename(res)}: applied {len(spans)} change(s), everything else preserved."


class MoveFileTool(BaseTool):
    name = "move_file"
    category    = "files"
    # "write" for the source too: a move takes the file away from where it lies, so reading
    # it is not enough. The jail around run() then holds for every path asked below.
    identity_kwargs = ("user_role", "user_scope_id")
    file_access = "write"
    permission_level = "write"
    side_effect_class = "reversible"
    description = "Moves or renames a file. Use for renaming: src=current_path, dst=same_folder/new_name.ext"

    parameters = {
        "type": "object",
        "properties": {
            "src": {"type": "string"},
            "dst": {"type": "string"}
        },
        "required": ["src", "dst"]
    }

    def run(self, **kwargs) -> str:
        src = kwargs.get('src', '')
        dst = kwargs.get('dst', '')
        
        safe_src, res_src = is_safe_path(src)
        if not safe_src: return f"Source Error: {res_src}"
        
        safe_dst, res_dst = is_safe_path(dst)
        if not safe_dst: return f"Dest Error: {res_dst}"
        # Into an existing folder shutil.move puts the entry BELOW it, under its own name:
        # moving a folder named "vaf" into the data directory's parent creates the data
        # directory. That is the path the move writes, so it is the one asked about.
        landing = res_dst
        if os.path.isdir(res_dst):
            landing = os.path.join(res_dst, os.path.basename(os.path.normpath(res_src)))
            safe_in, res_in = is_safe_path(landing)
            if not safe_in: return f"Dest Error: {res_in}"
        # A FOLDER that lands where a missing parent of VAF's state belongs brings that state
        # with it (Documents/cfg holding vaf/trust/ moved to where the config folder's parent
        # belongs), and one that lands where a missing parent of the home directory's
        # configuration belongs brings that (Documents/Library holding LaunchAgents/ moved to
        # a missing ~/Library). A link that lands there counts as the folder it leads to, and a
        # folder that holds one of them now is not moved either.
        if os.path.isdir(res_src) or os.path.islink(res_src):
            from vaf.core.path_jail import _protected_below
            what = _protected_below(res_src)
            if what:
                return f"Source Error: Access denied: {res_src} is not moved, it holds {what}"
            what = _protected_below(landing)
            if what:
                return (f"Dest Error: Access denied: the folder would become {landing}, which "
                        f"holds {what}; move it somewhere else")

        try:
            shutil.move(res_src, res_dst)
            return f"Moved {res_src} to {res_dst}"
        except Exception as e: return str(e)

class TreeTool(BaseTool):
    name = "tree"
    category    = "files"
    identity_kwargs = ("user_role", "user_scope_id")
    file_access = "read"
    permission_level = "read"
    side_effect_class = "none"
    description = "Generates an ASCII tree view of a directory structure."

    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Root path (default: current dir)"},
            "depth": {"type": "integer", "description": "Max depth (default: 2)"}
        },
        "required": []
    }


    def run(self, **kwargs) -> str:
        path = kwargs.get('path', '.')
        try:
            depth = int(kwargs.get('depth', 2))
        except: depth = 2
        
        safe, res = is_safe_path(path, read_only=True)
        if not safe: return res
        
        if not os.path.exists(res): return "Error: Path not found."
        if not os.path.isdir(res): return "Error: Path is not a directory."
        
        tree_str = f"{os.path.basename(res)}/\n"
        
        walk = walk_allowed(res)
        for root, found_dirs, found_files in walk:
            level = root.replace(res, '').count(os.sep)
            dirs, files = [d.name for d in found_dirs], [f.name for f in found_files]
            if level + 1 >= depth:
                found_dirs.clear() # Stop recursing
            if level >= depth:
                continue
            
            indent = "│   " * (level)
            subindent = "├── "
            
            # Limited output for sanity
            if len(files) + len(dirs) > 50:
                 files = files[:40]
                 files.append(f"... (+{len(files)-40} more)")
            
            for d in dirs:
                tree_str += f"{indent}{subindent}{d}/\n"
            for f in files:
                tree_str += f"{indent}{subindent}{f}\n"
        
        if walk.left_out:
            tree_str += left_out_note(walk.left_out) + "\n"
        return tree_str

class FinderTool(BaseTool):
    name = "find_files"
    category    = "files"
    identity_kwargs = ("user_role", "user_scope_id")
    file_access = "read"
    permission_level = "read"
    side_effect_class = "none"
    description = "Finds files matching a glob pattern (e.g. *.py) recursively."
    
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Root path to search in"},
            "pattern": {"type": "string", "description": "Glob pattern (e.g. *.json, app.py, *test*)"}
        },
        "required": ["pattern"]
    }


    def run(self, **kwargs) -> str:
        import fnmatch
        path = kwargs.get('path', '.')
        pattern = kwargs.get('pattern', '*')
        
        safe, res = is_safe_path(path, read_only=True)
        if not safe: return res
        
        matches = []
        try:
            walk = walk_allowed(res, wanted=lambda name: fnmatch.fnmatch(name, pattern))
            for _here, _dirs, files in walk:
                # Relative to the search root for readability, or absolute?
                # Absolute is clearer for tools.
                matches.extend(entry.path for entry in files)
                        
                if len(matches) > 100:
                    break # Safety limit
            
            note = left_out_note(walk.left_out, "searched")
            if not matches:
                return "No files found matching pattern." + (f"\n{note}" if note else "")
            
            # Limit output
            count = len(matches)
            output = f"Found {count} files:\n" + "\n".join(matches[:50])
            if count > 50: output += f"\n... ({count-50} more)"
            return output + (f"\n{note}" if note else "")
            
        except Exception as e: return str(e)
