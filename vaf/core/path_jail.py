# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Keeping a caller-supplied path inside the directory it is allowed to touch.

Every surface that takes a path fragment from outside - an HTTP body, a tool
argument, a peer's frame - has to answer the same question: does this name stay
inside the root I opened it against? The answer is only correct when it is
decided on RESOLVED paths. A check built from string prefixes accepts a symlink
that lives inside the root and points anywhere on the host, and the write then
lands at the link's target while every lexical test still says "inside".

That is not hypothetical here: the workspace endpoints compared normalized
strings, so a link planted inside a chat's workspace by any shell-capable tool
run carried mkdir, upload and delete straight out of the jail.

Two helpers, because the same two decisions were being hand-rolled side by side:
one for a path fragment that may address folders (`contained_path`), one for a
single entry name that may not address anything but itself (`safe_entry_name`).

Deliberately free of any web or tool dependency: the callers are an HTTP layer,
an agent-to-agent store and file tools, so the primitive raises `PathEscape` and
lets each surface translate that into its own refusal.

Scope of the conversion so far: the workspace lane and the room workspace, the
two places whose own copies were WRONG. Several correct hand-rolled copies of
the same comparison remain (the coder's documentation write, the threat list,
the skill scanner). Converting them deletes a few lines each and is mechanical,
but each sits in a different subsystem with its own design doc, and none of them
is broken - so they are a follow-up, not a silent drive-by inside this one.

The cost of an answer is bounded by the length of the text, not by its square. A path
fragment reaches these helpers from an HTTP body (up to the server's body cap), and both
resolving it and comparing it with pathlib grow with the square of its length: CPython's
``realpath`` rebuilds the path string once per component, and ``root in target.parents``
builds every parent and compares each one. Measured with ``"a/" * n``: 1.3 s for 32 KB in
one call, on the event loop of every route that asks inline. So the text is refused first,
while it is still text, when it is longer than any file system opens (`is_overlong_path`,
`PATH_CHARS_MAX`; a single name: `NAME_CHARS_MAX`), and the containment comparison asks the
one parent that can equal the root (`_within`) instead of all of them.
"""
import contextlib
import errno
import logging
import os
import shutil
import unicodedata
from pathlib import Path
from typing import Optional, Tuple

__all__ = ["FolderMoved", "JudgedEntry", "JudgedRoot", "JudgedWalk", "NAME_CHARS_MAX",
           "PATH_CHARS_MAX", "PathEscape", "WriteRefused",
           "contained_path", "describe_error", "discard_written", "folder_below", "folder_error",
           "is_overlong_path",
           "is_remote_path", "is_rooted", "links_without_end", "make_folder",
           "move_below", "open_folder", "open_for_read",
           "open_for_write", "place_for_write", "remove_below",
           "replace_below", "replacing_below", "safe_entry_name"]

# Longer than any path a Linux or macOS system call opens: PATH_MAX is 4096 bytes on Linux
# (the terminating NUL included) and 1024 on macOS, and every character is at least one byte
# in the file system encoding (UTF-8, or surrogateescape for undecodable bytes). A text this
# long joined to any root therefore ends in ENAMETOOLONG, whatever it names.
PATH_CHARS_MAX = 4096
# Longer than any single entry name: NAME_MAX is 255 bytes on ext4 and APFS and 255 UTF-16
# units on NTFS, and every code point is at least one of either.
NAME_CHARS_MAX = 255


class PathEscape(ValueError):
    """A caller-supplied path or name did not stay inside its root.

    Rejected rather than sanitised. Trimming an escape into something harmless
    would hand the caller a DIFFERENT path than the one they named, and a
    silently redirected write is harder to reason about than a refusal.
    """


class FolderMoved(PathEscape):
    """`open_folder` opened a folder whose real path is not the one the caller judged: a link
    was swapped in on the way, or the folder was renamed after the caller's check."""


def is_rooted(fragment: str) -> bool:
    """True if the fragment names a root of ANY flavour, whatever the host.

    `os.path.isabs` answers for the host, and it does not answer the same
    thing everywhere: Python 3.13 stopped calling a driveless rooted path
    ("/etc/x") absolute on Windows, where 3.10 to 3.12 called it absolute. A
    check built on that call alone therefore lets exactly that fragment past
    on a Windows 3.13 host. The mirror case is just as real on POSIX, where
    "\\etc\\x" is not absolute either and the separator normalisation below
    then turns it into a plain relative path - measured, both of them.

    A fragment reaches these helpers from a JSON body, a tool argument or a
    peer, so it carries the SENDER's convention rather than the host's, and
    both flavours have to be answered here. `os.path.splitroot` would say it
    in one call and is 3.12+, so it cannot be used while 3.10 is supported.

    The twin of this decision lives in `vaf/workflows/engine.py`
    (`_inject_workflow_paths`), which skips rather than refuses; it is correct
    as it stands, so it is a follow-up conversion and not a drive-by here.
    """
    if not fragment:
        return False
    if os.path.isabs(fragment):
        return True
    if fragment[0] in ("/", "\\"):
        return True
    return len(fragment) > 1 and fragment[1] == ":"


def is_remote_path(spelled: str) -> bool:
    """True if a path names a network share or a Windows device namespace, whatever the host.

    On Windows, merely resolving or testing such a path reaches out: ``Path.resolve()`` (in
    3.13 ``ntpath.realpath`` calls ``nt._getfinalpathname`` first) opens ``\\\\host\\share``,
    which is an SMB connection to that host carrying the Windows account's NTLM login attempt,
    before any root comparison can refuse it. A path a caller hands in (an HTTP query, a tool
    argument) must therefore be refused while it is still text.

    Lexical, in both separator conventions on every host, because the text carries the
    sender's convention: ``\\\\host\\share`` and ``//host/share`` (UNC), ``\\\\?\\`` and
    ``\\\\.\\`` (the Win32 device and long-path namespaces, ``\\\\?\\UNC\\host`` included),
    and ``\\??\\`` (the NT object namespace, which Win32 passes through unchanged). On POSIX a
    leading ``//`` is an implementation-defined spelling of ``/`` that nothing needs, so
    refusing it only ever errs towards refusing.

    Asked first by: the web file routes (``_allowed_file_path``); the file tools' screen
    (``is_safe_path``) and the two tools that touched their path before it (``codesearch``,
    ``download_file``); the project-folder checks (``is_unsafe_project_dir``,
    ``project_dir_refusal``) and the lanes that probed a folder before acting on them (the
    coder's ``project_path``, a folder named in its task text and its stored last project,
    ``run_project_git``'s ``_resolve_project``, ``run_in_workspace``, a sandbox environment's
    mount); ``jail_allows``; and the coding agent's own checks on a file tool's path
    (``_remote_path_refusal``, the duplicate-write check ``_identical_rewrite``) and the
    folder of the six inner tools the main agent has as well, the four git tools,
    ``update_codex`` and ``add_memory`` (``tool_work_folder``), while ``git_add_commit``'s files
    go through ``contained_path``. ``tests/test_remote_path_refused.py`` drives those lanes with share
    paths and records every disk call, and scans every function that screens with one of the
    four screens above (``is_safe_path``, ``project_dir_refusal``, ``is_unsafe_project_dir``,
    ``jail_allows``) for a disk call on the screened argument (by name, directly) before the
    screen's answer is acted on. The scan sees only functions that call one of those four: a
    lane that touches an outside path without calling any of them (the coding agent's own
    checks and ``git_add_commit`` were such lanes) is pinned by the behavioral tests in the
    same file, not by the scan. The host shell (``host_bash``) stays outside: its commands
    reach whatever the machine reaches, which is a question of its own, not a path screen.
    Where nobody confirmed the command (the coding agent, a workflow step), the command
    policy's ``share_path`` category refuses one that names a share or device path, read from
    the raw text (``share_paths`` in vaf/core/command_policy.py, which asks this function).

    NAMED BOUNDARY: ``run_project_git`` opens its ``cwd`` (`open_folder`; on Windows
    ``os.path.isdir``) without asking here, because every caller has refused a share or
    device path for it already: the coder's run folder (``_choose_base_dir``,
    ``_base_dir_tool``), ``project_git``'s
    ``_resolve_project`` (which the code audit tool asks too, before ``jail_allows``), the
    folder a person typed for ``vaf audit``, the snapshots' own working folder, and the git
    tools' folder (``tool_work_folder``, which asks ``project_dir_refusal`` for the caller the
    tools declare, this question first). Measured: no caller hands it a share or device path.

    On the facade as ``vaf.is_remote_path``, because the route recipe in docs/EMBEDDING.md asks
    primitives that resolve the path (``vaf.is_vaf_state``), so a surface built to it would
    reach out as well. A relative fragment through ``vaf.contained_path`` needs no extra
    question: ``is_rooted`` refuses every fragment that starts with a separator.

    NAMED BOUNDARY: a drive letter mapped to a share (``Z:\\x``) and a link or junction
    inside a served root that points at a share are not seen here; both are set up on the
    machine by its owner, not spelled by a caller. The same holds for a home folder that is
    itself a share (a roaming profile whose ``Path.home()`` is ``\\\\server\\...``): its
    Documents and Downloads are then share paths, so the web file routes refuse them (every
    file chip and picture of such an account answers 403) and the file tools refuse a path
    written that way. A path the tools build from a folder name (``Documents``) goes through,
    because the caller did not spell the share. The WSL file shares typed as a path
    (``\\\\wsl$\\...``, ``\\\\wsl.localhost\\...``) are UNC paths as well and are refused on
    Windows; a Linux distribution's files are reached from Linux, not through them.
    """
    text = str(spelled or "").lstrip()
    norm = text.replace("\\", "/")
    return norm.startswith("//") or norm.startswith("/??/")


def is_overlong_path(spelled) -> bool:
    """True if a path text is longer than any file system opens (`PATH_CHARS_MAX` characters,
    every character counted), whatever the host.

    Ask it first, before anything resolves, stats or compares the path, `is_remote_path`
    included. Both of CPython's ways to answer a containment question grow with the square of
    the path's length: ``Path.resolve()`` (``posixpath.realpath`` builds ``path + name`` once
    per component; measured 0.05 s at 32 KB, 0.48 s at 128 KB, 1.85 s at 256 KB) and pathlib's
    ``root in target.parents`` / ``is_relative_to`` (1.27 s at 32 KB; ``jail_allows`` 3.8 s).
    A request body may carry megabytes, and a route that asks inline holds the event loop for
    every other request while it waits. Such a path opens nowhere anyway: Linux refuses more
    than 4096 bytes, macOS more than 1024, with ENAMETOOLONG.

    Lexical and constant-time; it touches no disk. The raw length is measured, whitespace at
    the ends included, because the callers resolve the text they were given and not a
    stripped copy of it: a leading pad of N spaces in front of a path just under the cap is
    one long first component, which realpath copies again for every later part (measured
    14 s for a 10 MB pad on a save route before this counted it). A caller that strips the
    text before it uses it (`contained_path`) asks about the stripped text.

    Asked first by: `contained_path` (so the workspace routes, the room folder routes and
    every other caller of it), `jail_allows`, the file tools' screen ``is_safe_path`` and the
    web file routes (``_allowed_file_path``, whose admin branch never reaches ``jail_allows``).
    On the facade as ``vaf.is_overlong_path`` for a surface built to the route recipe in
    docs/EMBEDDING.md, which has the same admin shape.

    NAMED BOUNDARY, Windows: with long paths enabled Windows opens up to 32 767 characters,
    so a path between 4097 and 32 767 characters is refused there although the OS could open
    it. No caller produces one: every source is a folder the UI shows, a room member, a cloud
    file name, a chat file or a git name.

    NAMED BOUNDARY, the screens a model's text reaches without an account's request:
    ``project_dir_refusal`` and ``is_unsafe_project_dir`` (vaf/core/workspace_guard.py),
    ``run_in_workspace``, ``codesearch``, ``download_file``, the coder's project folder checks
    and a sandbox environment's mount ask `is_remote_path` but not this. Their cost is bounded
    by what a model writes in one call (measured about 5 s for a 64 KB path on the thinking
    workspace lane before `contained_path` asked this), and no account can send them a request
    body. The same holds for the remaining ``parents`` / ``is_relative_to`` comparisons in
    vaf/: every one an account's request reaches sits behind one of the four screens above,
    where a path is at most 4096 characters (``jail_allows`` measured 0.14 s at 4 KB). They
    are candidates for `_within` if a profile ever shows them.
    """
    return len(str(spelled or "")) > PATH_CHARS_MAX


# As many links as a Linux system call follows on one path (MAXSYMLINKS; macOS stops at 32).
LINKS_MAX = 40


def links_without_end(path: str) -> bool:
    """True when an absolute path leads through a loop of links, or through more of them than any system
    call follows: nothing opens it, whatever is at its end. True as well when the links on the
    way are together longer than a path may be (`PATH_CHARS_MAX`). The kernel opens those, but
    each of forty links may hold four thousand characters, and resolving them here took minutes.

    Ask it before anything resolves the path. ``os.path.realpath`` follows every link of a
    chain however long it is, and gives a loop back as a path that is longer than the one it
    was asked for, with the loop still in it: resolving that again never comes to rest.
    Measured with one link ``a -> a/b``: 492 rounds and 5 s until the path was too long for
    any file system.

    The kernel answers first, in one call. It stops at the first missing entry, where realpath
    goes on (``missing/../next``), and says nothing about the length, so the links are followed
    here as well, counting. On Windows the system resolves the path itself, with a limit of its
    own."""
    import errno
    try:
        os.stat(path)
    except OSError as e:
        if e.errno == errno.ELOOP or getattr(e, "winerror", None) == 1921:
            return True                     # 1921: ERROR_CANT_RESOLVE_FILENAME
    except ValueError:                      # a null byte: no path at all
        return False
    if os.name == "nt" or not os.path.isabs(path):
        return False
    rest = [part for part in reversed(path.split(os.sep)) if part]
    here, followed, length = os.sep, 0, 0
    while rest:
        part = rest.pop()
        if part == "..":
            here = os.path.dirname(here)
            continue
        if part in ("", "."):
            continue
        entry = os.path.join(here, part)
        try:
            target = os.readlink(entry)
        except OSError:                     # no link, or nothing there
            here = entry
            continue
        followed += 1
        length += len(target)
        if followed > LINKS_MAX or length > PATH_CHARS_MAX:
            return True
        if os.path.isabs(target):
            here = os.sep
        rest.extend(reversed(target.split(os.sep)))
    return False


def _within(target: Path, root: Path) -> bool:
    """``target == root or root in target.parents``, in time linear in the path's length.

    The membership test builds every parent and compares each one with ``root``, which is
    quadratic in the number of parts. Only one parent can be equal: pathlib's equality
    (case-folded for the Windows flavour, exact for POSIX) holds only between paths with the
    same number of parts, so the candidate is the parent with as many parts as ``root``.
    Comparing that one keeps pathlib's own equality, which a string prefix test would not:
    it compares case-exact where Windows folds case, and ``root + sep`` refuses everything
    below an anchor root (``/``, ``C:\\``, ``\\\\srv\\share\\``) that already ends in one.

    The parent at index ``i`` has ``len(target.parts) - 1 - i`` parts, so when ``depth``
    exceeds the number of parents no parent has as many parts as ``root`` and the answer is
    False: an anchored target against a root with no parts at all (``Path(".")``), which
    the membership test answered False and an unbounded index would raise on.
    """
    if target == root:
        return True
    depth = len(target.parts) - len(root.parts)
    return 0 < depth <= len(target.parents) and target.parents[depth - 1] == root


def contained_path(root, relative: str = "", *, must_exist: bool = False) -> Path:
    """The absolute, resolved path ``relative`` names inside ``root``.

    Raises `PathEscape` if the fragment is rooted (absolute or drive-anchored,
    in either separator convention - see `is_rooted`), names a drive in any later
    part (``a/Z:/x``; all of these are decided as text, before anything is
    resolved), walks upwards, or resolves
    to somewhere outside ``root`` - including by way of a symlink that lives
    inside the root and points out of it, which is exactly the case a prefix
    comparison cannot see.

    Both sides are resolved before they are compared, so a root that itself
    lies under a symlinked parent (a home directory on many systems) does not
    produce a false refusal. Resolution is non-strict, so a path that does not
    exist yet still has a containment answer: callers create entries through
    this (a new folder, an uploaded file) and must be told where the write
    would land BEFORE it happens.

    ``must_exist=True`` additionally requires the resolved path to be an
    existing directory - the shape a listing or a browse needs. A path the OS
    cannot even look at (too long for it, no permission) is "folder not found"
    as well, never a raw `OSError`: it is not a folder a listing can use. Without
    ``must_exist``, a path the OS refuses to resolve at all (on Windows, past
    MAX_PATH without long-path support) is ``PathEscape("path cannot be resolved")``.

    A fragment longer than `PATH_CHARS_MAX` characters (whitespace at its ends
    stripped first, as for every check here) is refused with "path is
    too long" before anything else, the separator and upward-walk checks
    included: no file system opens it, and resolving and comparing it would
    cost time that grows with the square of its length (see `is_overlong_path`).
    The containment comparison itself is linear (`_within`).

    The returned path is the RESOLVED one, which is the location a write
    actually reaches. Callers that keep displaying the unresolved name are
    showing a label, not a target.
    """
    fragment = str(relative or "").strip()
    # First, while it is still text and before any split or Path: the cheapest refusal, and
    # the one that bounds every step below.
    if is_overlong_path(fragment):
        raise PathEscape("path is too long")
    # Both separators, whatever the host: a fragment reaches this from a JSON
    # body or a peer, so it carries the sender's convention, not ours.
    normalized = fragment.replace("\\", "/").strip("/")
    if normalized:
        parts = [p for p in normalized.split("/") if p and p != "."]
        if any(p == ".." for p in parts):
            raise PathEscape("path must not walk upwards")
        if any("\x00" in p for p in parts):
            raise PathEscape("path must not contain a null byte")
    else:
        parts = []
    if is_rooted(fragment):
        raise PathEscape("path must be relative")
    # A drive in a LATER part (`a/Z:/x`, `sub/b:x`): on Windows joining it replaces everything
    # before it with a drive-relative path (`Z:x`), and resolving that probes the drive, which
    # may be mapped to a share. Refused as text, in every part and on every host: a POSIX name
    # whose second character is a colon is refused with it.
    if any(len(p) >= 2 and p[1] == ":" for p in parts):
        raise PathEscape("path must not name a drive")

    try:
        root_resolved = Path(root).resolve()
        target = root_resolved.joinpath(*parts).resolve() if parts else root_resolved
    except OSError:
        # A non-strict resolve still raises an error it does not expect: on Windows
        # ntpath.realpath re-raises winerror 206 (ERROR_FILENAME_EXCED_RANGE, a path past
        # MAX_PATH without long-path support), which is outside its allow list. No folder a
        # listing can use, and no target a write can be told about, so a refusal instead of
        # a raw OSError that a route would answer with a 500.
        if must_exist:
            raise PathEscape("folder not found")
        raise PathEscape("path cannot be resolved")
    if not _within(target, root_resolved):
        raise PathEscape("path must stay inside the root")
    if must_exist:
        # Path.is_dir() swallows only "does not exist"-like errors and re-raises the rest
        # (ENAMETOOLONG, EACCES), which a route would answer with a 500.
        try:
            is_dir = target.is_dir()
        except OSError:
            is_dir = False
        if not is_dir:
            raise PathEscape("folder not found")
    return target


def safe_entry_name(name: str, *, allow_hidden: bool = False) -> str:
    """One entry name, or `PathEscape`.

    For the case where a caller may name a single file or folder and nothing
    about where it sits: the parent comes from the surface, never from the
    name. So a name carrying a separator is refused rather than trimmed to its
    last component, because trimming would quietly accept ``a/b`` as ``b``.

    Control characters are refused too. They are never part of a name anyone
    meant to write, and a null byte in particular reaches the filesystem call
    as a `ValueError` - which a surface then reports as an internal failure
    rather than as the bad input it is.

    Hidden names stay out by default: the surfaces that hand a name straight to
    a filesystem call are the ones that also hide dotfiles when listing, and a
    name that cannot be seen afterwards is not a name the caller can manage.

    A name longer than `NAME_CHARS_MAX` characters is refused with "name is too
    long" before every other check: no file system holds one, and the
    character scan below would otherwise run over all of it.
    """
    raw = str(name or "").strip()
    if len(raw) > NAME_CHARS_MAX:
        raise PathEscape("name is too long")
    if not raw:
        raise PathEscape("name must not be empty")
    if raw in (".", ".."):
        raise PathEscape("name must not be a relative marker")
    if "/" in raw or "\\" in raw:
        raise PathEscape("name must not contain a path separator")
    if os.path.basename(raw) != raw:
        raise PathEscape("name must be a single entry")
    if any(unicodedata.category(ch) == "Cc" for ch in raw):
        raise PathEscape("name must not contain control characters")
    if not allow_hidden and raw.startswith("."):
        raise PathEscape("name must not be hidden")
    return raw


# Windows device names. A file or folder named one of these, with or without an extension
# ("CON.txt"), opens the device instead; the superscript digits count as digits there.
_WINDOWS_DEVICES = frozenset(
    ["con", "prn", "aux", "nul", "conin$", "conout$"]
    + [f"{dev}{digit}" for dev in ("com", "lpt") for digit in "0123456789\u00b9\u00b2\u00b3"])
# Characters Windows refuses in a file name (the separators are refused already).
_WINDOWS_FORBIDDEN = frozenset('<>:"|?*')
_ASCII_DIGITS = frozenset("0123456789")


def portable_entry_name(name: str, *, allow_hidden: bool = False) -> str:
    """One entry name that opens the same entry, and only it, on Linux, Windows and macOS;
    or `PathEscape`.

    `safe_entry_name` first, then what the other two file systems do to a name that Linux
    keeps apart. Windows drops a trailing dot ("alice." opens "alice"), maps the device
    names CON, PRN, AUX, NUL, CONIN$, CONOUT$, COM0-9 and LPT0-9 (also with an extension, and
    with a superscript digit) to devices, and refuses `<>:"|?*`. macOS compares names in one
    Unicode form, so only the composed form (NFC) is taken: a decomposed "josé" is the
    same folder as the composed one there and a different one on Linux. Format characters
    (Unicode category Cf: zero-width spaces, byte-order marks, direction overrides) are
    refused too: they make a name that looks like another one. A `~` followed by a digit is
    refused because it is the shape of a Windows 8.3 short name: "ALEXAN~1" can open the
    folder "alexander", and with short names enabled any long name has such an alias. Only
    that shape, not every `~`: an alias always carries the digit, and "a~b" is no alias.
    A name over 255 UTF-8 bytes is refused: Linux and macOS count bytes, and 255 characters
    can be four times as many. Windows counts UTF-16 code units, never more than the UTF-8
    bytes of the same name, so the byte limit covers it.

    Two portable names can still be one folder on a case-insensitive file system; compare
    them with `portable_name_key`.

    Named boundaries:
    - Not on the facade. It is asked for the account name a directory gives a scope
      (`config.account_name_for_scope`) and for the file or folder name of a new workflow,
      skill or saved workbook. A new account's name is asked through
      `account_names.check_account_name`, which is on the facade and adds its own rules.
    - Default-ignorable characters that are not format characters (U+034F, the Hangul
      fillers U+115F, U+1160, U+3164 and U+FFA0, the variation selectors) are kept. They
      only make two names LOOK alike: each such name is its own folder on every file
      system, so no account opens another's. A NEW account name with one is refused
      (`account_names`); here they stay, for the accounts that have such a name already.
    """
    raw = safe_entry_name(name, allow_hidden=allow_hidden)
    if len(raw.encode("utf-8")) > NAME_CHARS_MAX:
        raise PathEscape("name is too long")
    if raw.endswith("."):
        raise PathEscape("name must not end with a dot")
    if not unicodedata.is_normalized("NFC", raw):
        raise PathEscape("name must be in composed Unicode form")
    if any(unicodedata.category(ch) == "Cf" for ch in raw):
        raise PathEscape("name must not contain format characters")
    if any(ch in _WINDOWS_FORBIDDEN for ch in raw):
        raise PathEscape("name must not contain a character Windows refuses")
    if raw.split(".", 1)[0].rstrip(" ").casefold() in _WINDOWS_DEVICES:
        raise PathEscape("name must not be a device name")
    if any(ch == "~" and raw[i + 1:i + 2] in _ASCII_DIGITS for i, ch in enumerate(raw)):
        raise PathEscape("name must not have the shape of a Windows short name")
    return raw


def portable_name_key(name: str) -> str:
    """The key two names share exactly when a case-insensitive, Unicode-normalizing file
    system (Windows, macOS) may open them as one folder: NFC, casefolded, NFC again.
    Casefolding can leave a composable sequence ("ΐ" folds to iota, diaeresis, acute, while
    "Ϊ́" folds to the precomposed iota with diaeresis and an acute), so the second NFC makes
    two spellings HFS+ treats as one name share the key. Wider than either file system's
    own folding, never narrower, so a comparison on it errs toward "the same"."""
    return unicodedata.normalize(
        "NFC", unicodedata.normalize("NFC", str(name or "")).casefold())


# The reparse tag of a directory junction (`stat.IO_REPARSE_TAG_MOUNT_POINT`, which only
# Windows' `stat` has).
_JUNCTION_TAG = 0xA0000003


def _is_linked_folder(path: str) -> bool:
    """A link, or on Windows a junction, for which `islink` answers False and into which
    `os.walk` went before Python 3.12. The tag and not "any reparse point"
    (`verified_download._is_link_like`): the folders OneDrive syncs are reparse points too,
    and they are the person's own."""
    if os.path.islink(path):
        return True
    try:
        return getattr(os.lstat(path), "st_reparse_tag", 0) == _JUNCTION_TAG
    except (OSError, ValueError):
        return False


def walk_without_links(root, skip=(), *, onerror=None):
    """Every folder and regular file below `root`, as (relative POSIX path, is_folder), in a
    stable order: links are left out (on Windows junctions too), and so is everything below a
    linked folder, and every entry whose name is in `skip` with all below it. The paths are
    separated by "/" on every host. For an upload that must carry this folder's own contents
    and nothing a link points at, and for a cleanup that must delete nothing a link points at. `Path.rglob` is not that: before Python 3.13 its `**` followed
    linked folders, so a file under `site/linked -> ~/.ssh` was neither a link itself nor
    skipped. `onerror` is handed to `os.walk`: called with the OSError of a folder that
    could not be listed, so a caller can tell an incomplete walk from a complete one."""
    out = []
    base = Path(root)
    for here, dirs, files in os.walk(base, followlinks=False, onerror=onerror):
        rel_here = Path(here).relative_to(base)
        keep = []
        for name in sorted(dirs):
            if name in skip or _is_linked_folder(os.path.join(here, name)):
                continue
            keep.append(name)
            out.append(((rel_here / name).as_posix(), True))
        dirs[:] = keep
        for name in sorted(files):
            full = os.path.join(here, name)
            if name in skip or os.path.islink(full) or not os.path.isfile(full):
                continue
            out.append(((rel_here / name).as_posix(), False))
    return sorted(out)



class WriteRefused(PermissionError):
    """`open_for_write` would have written through a link, into something that is not a
    regular file, or into VAF's own state. A PermissionError, so a caller that already turns
    an OSError of its open into a refusal reports this one the same way."""


# The WARNING keeps the withheld detail on the server; a `shutil.Error` with thousands of
# pairs would otherwise write one line of megabytes.
_LOGGED_CHARS = 2000


def _class_name(exc) -> str:
    try:
        name = type(exc).__name__
    except Exception:
        return "Error"
    return name if type(name) is str else "Error"


def _withheld(exc) -> str:
    name = _class_name(exc)
    try:
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None) if response is not None else None
    except Exception:
        status = None
    # Three digits, as HTTP has them: an int of more than 4300 digits does not even format.
    if type(status) is int and 100 <= status <= 999:
        return f"{name} (HTTP {status})"
    return f"{name} (details in the server log)"


def _exact_text(exc):
    """``str(exc)`` as an exact `str`, or None when it cannot be read. A ``__str__`` may
    return a subclass whose own methods raise; ``str.__str__`` copies it into a plain one."""
    try:
        text = str(exc)
        return text if type(text) is str else str.__str__(text)
    except Exception:
        return None


def describe_error(exc: BaseException, *, log: bool = True) -> str:
    """The text of ``exc`` that is safe to send back to whoever made the request.

    An error raised by the operating system quotes the absolute path it failed on
    (``[Errno 36] File name too long: '/home/user/.../workspace/bbb...'``), so an answer built
    from ``str(e)`` hands the caller the outside of the root it was just contained in: the home
    folder, the account name, the data directory's layout. That is the second way a contained
    root leaks, after the path itself, and it is reached by text alone: a name over 255
    characters makes ``is_file()``, ``mkdir`` and ``write_bytes`` raise exactly that on Linux
    and macOS (on Windows ``open`` answers EINVAL, ``Invalid argument``).

    In order:

    (a) Not an `OSError`: ``str(exc)``, the text its raiser wrote, unchanged.
    (b) An `OSError` with an integer ``errno``: ``os.strerror(errno)``, the operating
        system's own words for it ("File name too long", "No space left on device",
        "Connection refused"), which never contain a path. Not the error's ``strerror``: any
        raiser can put text there (``OSError(13, "cannot read /srv/x/key.pem", ...)``). The
        words are the host's, and hosts word one cause differently (an over-long name is
        ENAMETOOLONG on Linux and macOS, EINVAL from the Windows C runtime), so a test
        compares with ``os.strerror`` of the errno it expects, not a literal.
    (c) An `OSError` with an ``errno`` that is not an integer, or without one but with a
        ``strerror``, a ``filename`` or a ``filename2``, or a `WriteRefused` (every one names
        the path it refused): the withheld text.
    (d) Any other `OSError`: ``str(exc)`` when its class comes from ``builtins`` or from VAF
        (``vaf.``), whose own raise sites put an id in the message ("Session not found: <id>",
        "Task not found"); the withheld text for every other module, whose messages quote
        paths: ``shutil.Error`` (the pairs it failed to copy), Pillow's
        ``UnidentifiedImageError`` (the file it could not read), a ``requests`` error (the
        URL and its query).

    The withheld text is ``"<ClassName> (details in the server log)"``, or
    ``"<ClassName> (HTTP <code>)"`` when the error carries a ``response`` with an integer
    ``status_code`` from 100 to 999 (``requests``' and ``huggingface_hub``'s HTTP errors are
    OSErrors): a refused login, a gated download and a missing file stay told apart without
    the URL. With ``log`` true the full ``str(exc)`` (its first `_LOGGED_CHARS` characters)
    goes to this module's logger at WARNING, so the detail stays on the server.
    ``log=False`` is for a caller that logs the exception itself. Nothing is logged when
    nothing was withheld.

    Never raises an `Exception`, whatever the exception class does: a ``str()`` that raises
    or returns a ``str`` subclass, a class whose ``__name__`` raises, a logging handler or
    filter that raises. One ``str()`` and a few attribute reads; no pattern is matched.
    """
    text = _exact_text(exc)
    try:
        answer = _describe(exc, text)
    except Exception:
        answer = _withheld(exc)
    try:
        if log and answer != text:
            shown = text if text is not None else "(its text could not be read)"
            if len(shown) > _LOGGED_CHARS:
                shown = shown[:_LOGGED_CHARS] + f"... ({len(shown)} characters)"
            logging.getLogger(__name__).warning("%s withheld from a reply: %s",
                                                _class_name(exc), shown)
    except Exception:
        pass
    return answer


def _describe(exc, text) -> str:
    if not isinstance(exc, OSError):
        return text if text is not None else _class_name(exc)
    if exc.errno is not None:
        if type(exc.errno) is int:
            try:
                return os.strerror(exc.errno)
            except (ValueError, OverflowError):
                pass
        return _withheld(exc)
    if (exc.strerror is not None or exc.filename is not None or exc.filename2 is not None
            or isinstance(exc, WriteRefused)):
        return _withheld(exc)
    module = str(getattr(type(exc), "__module__", "") or "")
    if text is not None and (module == "builtins" or module.startswith("vaf.")):
        return text
    return _withheld(exc)


# The safe branch needs to open a file relative to a directory handle and refuse a link in
# the last component, both in the kernel. Read at call time, so a test can take the other
# branch on a host that has both.
_DIR_FD = (hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY")
           and os.open in os.supports_dir_fd)


def _fd_path(fd: int, fallback: str) -> str:
    """The path an open directory handle really names: the kernel's answer where there is
    one (/proc on Linux, F_GETPATH on macOS), else ``fallback`` resolved, accepted only when
    it is the same directory as the handle."""
    try:
        return os.readlink(f"/proc/self/fd/{fd}")
    except OSError:
        pass
    try:
        import fcntl
        if hasattr(fcntl, "F_GETPATH"):
            raw = fcntl.fcntl(fd, fcntl.F_GETPATH, b"\0" * 1024)
            return os.fsdecode(raw.split(b"\0", 1)[0])
    except (ImportError, OSError):
        pass
    real = os.path.realpath(fallback)
    if not os.path.samestat(os.fstat(fd), os.stat(real)):
        raise WriteRefused(f"refusing to write into {fallback}: it changed while it was opened")
    return real


def _protected(path) -> str:
    """What ``path`` would write into that no writer of a chosen name may touch, or "":
    VAF's own state (`vaf.core.data_stores.is_vaf_state`, the folder set as VAF's web
    interface included), the home directory's configuration
    (`vaf.core.workspace_guard.is_host_config`), which runs outside every containment at the
    next login, shell or Python start, or VAF's own code (`in_vaf_code` there)."""
    from vaf.core.data_stores import in_state_roots, is_vaf_state
    from vaf.core.workspace_guard import (WEB_UI_FOLDER, WEB_UI_WAY_OUT, in_vaf_code,
                                          is_host_config)
    if is_vaf_state(path):
        return ("VAF's own data" if in_state_roots(path)
                else f"{WEB_UI_FOLDER} ({WEB_UI_WAY_OUT})")
    if is_host_config(path):
        return "the home directory's configuration"
    if in_vaf_code(path):
        return "VAF's own code"
    return ""


def _protected_below(path) -> str:
    """The same question for a folder: what of it lies strictly inside ``path``, or ""."""
    from vaf.core.data_stores import holds_vaf_state, in_state_roots
    from vaf.core.workspace_guard import (WEB_UI_FOLDER, WEB_UI_WAY_OUT, holds_host_config,
                                          in_vaf_code)
    if holds_vaf_state(path):
        return ("VAF's own data" if in_state_roots(path, holds=True)
                else f"{WEB_UI_FOLDER} ({WEB_UI_WAY_OUT})")
    if holds_host_config(path):
        return "the home directory's configuration"
    if in_vaf_code(path, holds=True):
        return "VAF's own code"
    return ""


def open_for_write(path, mode: str = "wb", *, exclusive: bool = False,
                   encoding: Optional[str] = None, newline: Optional[str] = None,
                   expect_folder=None, dir_fd: Optional[int] = None):
    """Open ``path`` to write it, as a file object, or raise `WriteRefused`.

    For a path a model, a request or a peer chose, and for a temporary ``.part`` beside one.
    Checking a path and then calling ``open()`` on it decides one thing and writes another:
    ``open`` follows a link in the last component, and a folder on the way can be swapped for
    a link between the check and the open. A sandbox environment's code can do both in its
    mounted folder, which the host sees as ordinary entries. So the decision is made on what
    is actually opened:

    - The folder is opened first and the file is created relative to that handle, so the
      folder that was checked is the folder that is written, whatever is renamed meanwhile.
    - The last component is opened with ``O_NOFOLLOW``: a link there is refused, never
      followed (an existing link is not replaced either; delete it first).
    - The folder's real path (the kernel's, from the handle) plus the name must not be VAF's
      own state (`vaf.core.data_stores.is_vaf_state`, with the folder set as VAF's web
      interface), the home directory's configuration
      (`vaf.core.workspace_guard.is_host_config`) or VAF's own code (`in_vaf_code` there), and
      neither may the path as given.
    - Only a regular file is written; a pipe or a device is refused without blocking.
    - An existing file is truncated only after all of that, so a refusal changes nothing.

    ``mode`` is "wb" or "w" (then ``encoding``/``newline`` as for ``open``), or "ab" or "a"
    to append: the same checks, the file opened with ``O_APPEND`` and never truncated. ``exclusive``
    refuses an existing file (``O_EXCL``).

    ``expect_folder`` is for a folder somebody else can write: the REAL path (no links on
    the way) the file's folder must have. The opened folder handle's kernel path is compared
    with it, as given and never resolved (resolving it would follow the very link it is
    there to catch), and anything else is refused before the file is opened. That closes
    the window between a caller's check and this open, for every folder on the way: a link
    swapped in for the folder or for any folder above it changes the handle's real path. The
    file is then opened relative to that handle, so later renames cannot redirect it. Without
    a kernel answer (no /proc, no F_GETPATH) the resolved path is accepted only when it is
    the same directory as the handle.

    Without it and without ``dir_fd``, a file below ``VAF_Projects`` is still held to the
    account's and the chat's folder its path names (`vaf.core.session.own_folder_for_write`): a
    link in the place of either is refused, and so is a folder that leads out of the chat's.
    Every writer of a file there has that rule by calling this function.

    ``dir_fd`` is a handle of the file's folder that the caller already holds: the file is
    opened relative to it, and the folder is not opened again by ``path`` (which still names
    the file for the checks and the messages; its folder's kernel path is the handle's). For
    a caller that decided on a folder by its identity: another folder moved to the same name
    has the same real path, and opening by path would truncate that folder's file before any
    later comparison. Only where folder handles exist (`_DIR_FD`); elsewhere it is refused
    (ValueError).

    NAMED BOUNDARY, Windows (no ``O_NOFOLLOW``, no directory handles): a link at the path is
    refused (``islink``), the resolved path is checked before and after the open, and a file
    created in VAF's state through a link that is still in place at the second check is
    removed again, best effort only: an error of that removal is ignored and the write is
    still refused, so an empty file can stay in VAF's state. A link or junction swapped
    in between the check and the open is followed for that one open; with ``expect_folder``
    the folder is checked before the open and the path's resolved folder after it, and a
    file this call created elsewhere is refused and removed again (best effort, as above),
    before anything is written or truncated. What remains is not narrow: the second check resolves the PATH
    again (``realpath``), not the opened handle, so a link that is in place when ``os.open``
    runs and is removed again before that second check is not seen, and the write lands
    behind it; with this branch simulated on Linux, a process swapping in a tight loop got
    3370 of 20000 writes through. The same window opens VAF's own state, with or without
    ``expect_folder``: ``is_vaf_state`` asks the restored path, so a folder link into VAF's
    state that is gone again by the second check lets the write land there, unrefused and
    not removed. A hard link is a second
    name of the same file and is not seen on any platform; making one needs a process on the
    host with access to both folders (a sandbox environment cannot link to a file outside its
    mount)."""
    if "\0" in os.fsdecode(path):
        raise WriteRefused("refusing to write a path with a NUL character in it")
    if expect_folder is None and dir_fd is None:
        from vaf.core.session import own_folder_for_write
        raw = os.path.abspath(os.path.expanduser(os.fspath(path)))
        try:
            expect_folder = own_folder_for_write(os.path.dirname(raw))
        except PathEscape as e:
            raise WriteRefused(f"refusing to write {raw}: {e}") from None
    return _open_checked(path, mode, _protected, exclusive=exclusive, encoding=encoding,
                         newline=newline, expect_folder=expect_folder, dir_fd=dir_fd)


class JudgedRoot:
    """One folder that was judged as a whole, for writing many files inside it.

    `open_for_write` asks for every file whether it is VAF's own state or the home directory's
    configuration, because its callers write a name somebody else chose, anywhere. A restore
    writes a project's own files back into that project. There the question belongs to the
    project folder and is asked once, here; per file it cost ten times the rest of the
    restore, and it refused a project the person keeps below a dot folder of the home folder
    (``~/.dotfiles``, ``~/.config/app``).

    ``root`` is a REAL path. `WriteRefused` when it is one of VAF's state roots, lies in one
    or holds one, or when it holds the home directory's configuration: the home folder, a
    folder above it, ``~/.local``. The caller then keeps to `open_for_write`. A root BELOW a
    dot folder is taken: that is the difference to `open_for_write`, and it is why the
    folder has to be the person's own choice, never a name from a model, a request or a peer.

    The folder set as VAF's web interface is no reason to refuse here (`in_state_roots`): the
    project is the person's own, and so is the undo in it.

    Every other check of `open_for_write` stays (links, the kind of file, the opened folder),
    and ``expect_folder`` is required and must lie inside the root. The opened folder is
    compared with it, so the file lies inside the root as well.

    NAMED BOUNDARY: not on the facade, and `open_for_write` itself has no parameter for it, so
    no caller gets around its question by accident. The one user is `vaf.core.snapshot`,
    pinned by a test."""

    def __init__(self, root):
        from vaf.core.data_stores import in_state_roots
        from vaf.core.workspace_guard import holds_host_config
        self.root = os.path.abspath(os.fspath(root))
        if os.path.normcase(os.path.realpath(self.root)) != os.path.normcase(self.root):
            raise WriteRefused(f"{self.root} is not its own real path (a link on the way)")
        if (in_state_roots(self.root) or in_state_roots(self.root, holds=True)
                or holds_host_config(self.root)):
            raise WriteRefused(f"{self.root} is or holds VAF's own data or the home directory's "
                               "configuration")

    def open_for_write(self, path, mode: str = "wb", *, expect_folder,
                       encoding: Optional[str] = None):
        """`open_for_write` for a file in ``expect_folder``, a judged REAL path in the root."""
        folder = os.path.abspath(os.fspath(expect_folder))
        if not _within(Path(folder), Path(self.root)):
            raise WriteRefused(f"refusing to write {path}: {folder} is not inside {self.root}")
        return _open_checked(path, mode, lambda _path: "", encoding=encoding,
                             expect_folder=folder)


def _open_checked(path, mode: str, protected, *, exclusive: bool = False,
                  encoding: Optional[str] = None, newline: Optional[str] = None,
                  expect_folder=None, dir_fd: Optional[int] = None, perm: int = 0o666):
    """The open of `open_for_write`; ``protected(path)`` names what a path must not be, ``perm``
    is what a file this call creates may be used for (less the umask)."""
    if mode not in ("w", "wb", "a", "ab"):
        raise ValueError(f"open_for_write writes ('w', 'wb', 'a' or 'ab'), not {mode!r}")
    append = mode.startswith("a")
    raw = os.path.abspath(os.path.expanduser(os.fspath(path)))
    parent, name = os.path.split(raw)
    if not name:
        raise WriteRefused(f"refusing to write {raw}: it names a folder, not a file")
    what = protected(raw)
    if what:
        raise WriteRefused(f"refusing to write {raw}: it is {what}; choose another folder")
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0)
    if exclusive:
        flags |= os.O_EXCL
    if append:
        flags |= os.O_APPEND
    expected = (os.path.normcase(os.path.abspath(os.fspath(expect_folder)))
                if expect_folder is not None else None)
    if dir_fd is not None and not _DIR_FD:
        raise ValueError("open_for_write(dir_fd=) needs folder handles")
    if _DIR_FD:
        fd = _open_in_folder(parent, name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, raw, expected,
                             dir_fd=dir_fd, protected=protected, perm=perm)
    else:
        fd = _open_without_dir_fd(raw, flags, expected, protected, perm)
    try:
        info = os.fstat(fd)
        import stat as _stat
        if not _stat.S_ISREG(info.st_mode):
            raise WriteRefused(f"refusing to write {raw}: it is not a regular file")
        if not exclusive and not append:
            os.ftruncate(fd, 0)
        if _DIR_FD and hasattr(os, "set_blocking"):
            os.set_blocking(fd, True)
        if mode.endswith("b"):
            return os.fdopen(fd, mode)
        return os.fdopen(fd, mode, encoding=encoding, newline=newline)
    except BaseException:
        os.close(fd)
        raise


def _folder_moved(raw: str, real: str, expected: str) -> "WriteRefused":
    return WriteRefused(f"refusing to write {raw}: its folder is {real}, not {expected} "
                        "(a link on the way)")


def open_folder(path, *, dir_fd: Optional[int] = None, expect_folder=None,
                follow: bool = True, create: bool = False,
                path_hint=None) -> Tuple[int, str]:
    """``path`` opened as a folder handle: ``(fd, real)``, ``real`` being the kernel's path
    for the handle. The caller closes ``fd``.

    For work on a folder that somebody else can rename or replace with a link: everything
    that is done relative to the handle (``dir_fd=``, ``/proc/self/fd/<fd>``) reaches the
    folder that was opened, whatever is swapped in under its name afterwards.

    - ``dir_fd``: ``path`` is opened relative to that folder handle (a single name, ``..``).
    - ``expect_folder``: the REAL path the opened folder must have. Compared with ``real``
      as given and never resolved (resolving it would follow the very link it is there to
      catch); anything else closes the handle and raises `FolderMoved`, a `PathEscape` ("a
      link on the way"). A link swapped in for the folder or any folder above it changes ``real``.
    - ``follow=False``: a link as the last part is refused (`PathEscape`), never followed;
      so is an entry that is not a folder.
    - ``create=True`` (only with ``dir_fd`` and ``follow=False``): a missing folder is made
      first, relative to ``dir_fd`` (``mkdir`` with ``dir_fd``), never by path, so a folder
      above it swapped for a link at that moment gets nothing; an entry already there is
      opened as above (a link refused).

    - ``path_hint``: where the opened folder is believed to be, for a host without a kernel
      answer for a handle (no /proc, no F_GETPATH): ``real`` is then that path resolved,
      accepted only when it is the same folder as the handle (``samestat``). Needed with
      ``dir_fd`` and no ``expect_folder``, where ``path`` alone ("." or "..") says nothing.

    Any other ``OSError`` (missing, not a folder, no permission) is raised as it is. Only
    where `_DIR_FD` holds (no folder handles on Windows): callers branch on it.

    NAMED BOUNDARY, the facade: not on ``vaf/__init__.py``. Measured: no module outside
    ``vaf/core`` needs a raw folder handle, and the two public lanes that carry one are
    ``vaf.open_for_write(expect_folder=)`` and ``vaf.run_project_git(expect_folder=)``. Its
    users are `open_for_write`, `open_for_read`, the project git runner
    (`vaf.core.git_runner`), the project notes (`vaf.core.persistence.PersistenceManager`),
    the code audit's state (`vaf.core.code_audit`) and `folder_below`."""
    import errno
    spelled = os.fspath(path)
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0)
    if not follow:
        flags |= os.O_NOFOLLOW
    if create:
        if dir_fd is None or follow:
            raise ValueError("open_folder(create=True) makes a folder relative to dir_fd, "
                             "with follow=False")
        try:
            os.mkdir(spelled, dir_fd=dir_fd)
        except FileExistsError:
            pass
    try:
        if dir_fd is None:
            fd = os.open(spelled, flags)
        else:
            fd = os.open(spelled, flags, dir_fd=dir_fd)
    except OSError as e:
        # ELOOP: a link under O_NOFOLLOW (EMLINK on FreeBSD); ENOTDIR: no folder at all.
        if not follow and e.errno in (errno.ELOOP, errno.EMLINK, errno.ENOTDIR):
            raise PathEscape(f"{spelled} is a link or not a folder") from None
        raise
    try:
        fallback = (os.fspath(path_hint) if path_hint is not None
                    else spelled if dir_fd is None or expect_folder is None
                    else os.fspath(expect_folder))
        try:
            real = _fd_path(fd, fallback)
        except WriteRefused as e:
            raise PathEscape(str(e)) from None
        if expect_folder is not None:
            expected = os.path.normcase(os.path.abspath(os.fspath(expect_folder)))
            if os.path.normcase(real) != expected:
                raise FolderMoved(f"its folder is {real}, not {expected} (a link on the way)")
        return fd, real
    except BaseException:
        os.close(fd)
        raise


def _entry_name(part) -> str:
    """``part`` when it names one entry of a folder on this system. Joined or opened as they are,
    ".." and a rooted name would leave the folder. Not `safe_entry_name`, which also refuses
    hidden names and control characters: a project's own folders may have both. A drive or a
    backslash leads elsewhere on Windows alone; on the other systems ``A: Plan`` and ``a\\b`` are
    names like any other."""
    from vaf.core.secure_store import _on_windows
    name = os.fspath(part)
    if name in ("", ".", "..") or "/" in name or (
            _on_windows() and ("\\" in name or is_rooted(name))):
        raise PathEscape(f"{name!r} is not a name one file or folder can have here")
    return name


def remove_below(folder, name, *, file: bool = False, keep_going: bool = False,
                 dir_fd: Optional[int] = None, copied: Optional[dict] = None) -> None:
    """Delete the folder ``name`` in ``folder`` (a REAL path) with everything in it, or raise
    `PathEscape` (either one is a link) or ``OSError``. Links inside are removed, not followed.
    With ``file``, ``name`` is a file or a link instead, and that entry alone is removed, never
    what a link leads to. With ``keep_going`` an entry that cannot be removed is left and
    everything else goes; the first reason is raised at the end.

    ``dir_fd`` is a handle of ``folder`` the caller holds: the entry is removed from that very
    folder, whatever is at its path by now. ``copied`` is what `_copy_entry` noted: only what is
    in it unchanged is removed, anything else is a `PathEscape` and stays. Both are for hosts with
    folder handles.

    For a cleanup in a folder somebody else can change while it runs: every entry is removed
    relative to the handle of the folder it lies in, starting at the handle of ``folder``,
    whose kernel path must be ``folder``. A walk of its own: the ``dir_fd`` of
    ``shutil.rmtree`` arrived in Python 3.11, and ``os.fwalk`` opens what a link points at
    before it compares, so a link to a folder this account cannot read ended the cleanup
    (measured with 3.10, 3.12 and 3.13). A loop and not a recursion, so a deep tree is no
    `RecursionError`.

    NAMED BOUNDARY, Windows (no folder handles): ``name``, or ``folder`` with ``file``, is
    judged by `folder_below` and then deleted by its path, so only what is swapped in between
    the two is not seen."""
    entry = _entry_name(name)
    if not _DIR_FD and file:
        # `os.unlink` removes a linked folder and a junction as well: on Windows CPython asks
        # `RemoveDirectoryW` for those two (Py_DeleteFileW, Modules/posixmodule.c).
        os.unlink(os.path.join(folder_below(folder, ()), entry))
        return
    if not _DIR_FD:
        failed = []
        shutil.rmtree(folder_below(folder, (entry,)), **({"onerror": (
            lambda _call, _path, info: failed.append(info[1]))} if keep_going else {}))
        if failed:
            raise failed[0]
        return

    import errno

    def _reason(e):
        # What a link, or a file, in a folder's place answers (see `open_folder`).
        if e.errno in (errno.ELOOP, errno.EMLINK, errno.ENOTDIR):
            return PathEscape(f"{entry} is or holds a link where a folder was")
        return e

    def _asked(name):
        if copied is None:
            return
        info = os.stat(name, dir_fd=handles[-1], follow_symlinks=False)
        if copied.get((info.st_dev, info.st_ino), "new") != _version(info):
            raise PathEscape(f"{name} is new or changed while it was moved, and stays")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    fd = os.dup(dir_fd) if dir_fd is not None else open_folder(folder, expect_folder=folder)[0]
    # One handle per level, the entries of it still to remove, and the names of the levels.
    handles, todo, names = [fd], [[(entry, not file)]], []
    first = None
    try:
        while todo[-1] or names:
            try:
                if not todo[-1]:                    # done with this level: remove it
                    todo.pop()
                    os.close(handles.pop())
                    os.rmdir(names.pop(), dir_fd=handles[-1])
                    continue
                inner, is_folder = todo[-1].pop()
                _asked(inner)
                if not is_folder:
                    os.unlink(inner, dir_fd=handles[-1])
                    continue
                handles.append(os.open(inner, flags, dir_fd=handles[-1]))
                names.append(inner)
                todo.append([])
                with os.scandir(handles[-1]) as entries:
                    todo[-1] = [(e.name, e.is_dir(follow_symlinks=False)) for e in entries]
            except (OSError, PathEscape) as e:
                first = first or (_reason(e) if isinstance(e, OSError) else e)
                if not keep_going:
                    raise first from None
    finally:
        for handle in handles:
            os.close(handle)
    if first is not None:
        raise first


def _version(info: os.stat_result):
    """What says that an entry's content is still the same; None for a folder, whose entries are
    asked one by one."""
    return None if _is_folder(info) else (info.st_size, info.st_mtime_ns)


def _from_nearest(folder: str, ask):
    """``ask(there, missing)``: ``there`` the nearest folder above or at ``folder`` (absolute) that
    exists, ``missing`` the names of the levels below it.

    The depth of a path is the caller's to choose, and what is asked costs time that grows with
    it. So the place is found with plain system calls, a dozen for the deepest path, and asked
    about once. A link that leads nowhere exists as an entry and is asked about too; when it, or a
    folder that is gone by now, answers ``FileNotFoundError``, the search goes on above it, twice
    at most."""
    below: list = []
    for left in (2, 1, 0):
        parts = Path(folder).parts

        def gone(count: int) -> bool:
            try:
                os.lstat(os.path.join(*parts[:count]))
            except (FileNotFoundError, NotADirectoryError):
                return True
            except OSError as e:        # too long to be there; no permission: whoever asks finds out
                # 123 is ERROR_INVALID_NAME, Windows' answer to a name no folder can hold.
                return e.errno == errno.ENAMETOOLONG or getattr(e, "winerror", None) == 123
            return False
        there, first_gone = len(parts), len(parts) + 1
        if gone(there):
            there, first_gone = 1, there
        while first_gone - there > 1:
            middle = (there + first_gone) // 2
            if gone(middle):
                first_gone = middle
            else:
                there = middle
        nearest = os.path.join(*parts[:there])
        missing = [*parts[there:], *below]
        try:
            return ask(nearest, missing)
        except FileNotFoundError:
            folder, last = os.path.split(nearest)
            if not left or not last:
                raise
            below = [last, *missing]


def place_for_write(path) -> Tuple[str, str]:
    """Where the file ``path`` is written: ``(folder, name)``, ``folder`` a REAL path (no links
    on the way, spelled as the disk spells it), without making anything. Folders that do not
    exist yet are part of the answer. ``name`` is kept as it is: a link there is not followed.

    For a caller that judges a path and has the file put there by `replace_below`: judge
    ``os.path.join(folder, name)`` and hand on the same ``folder``. A folder replaced by a link
    at any moment then either changes the text that is judged, or is refused by the comparison
    with the folder that is opened.

    Raises `WriteRefused` with the reason where `open_for_write` refuses the folder: below
    ``VAF_Projects`` the account's and the chat's folder must be ordinary ones
    (`vaf.core.session.own_folder_for_write`). ``OSError`` for a folder that cannot be opened.

    NAMED BOUNDARY, the facade: not on ``vaf/__init__.py``. Measured: one caller outside the
    core and the tools, the web server's file routes, as for `open_folder` and `open_for_read`.
    An application passes its own folder's real path to ``vaf.open_for_write(expect_folder=)``."""
    from vaf.core.session import own_folder_for_write
    raw = os.path.abspath(os.path.expanduser(os.fspath(path)))
    here, name = os.path.split(raw)
    if "\0" in raw or not name:
        raise WriteRefused("refusing to write a path that names no file")
    try:
        return _from_nearest(here, lambda there, missing: os.path.join(
            own_folder_for_write(there) or real_folder(there), *missing)), name
    except PathEscape as e:
        raise WriteRefused(f"refusing to write {raw}: {e}") from None


def make_folder(folder: str) -> list:
    """Make the missing levels of ``folder`` (a REAL path, `place_for_write`) with `folder_below`,
    starting at the nearest one that exists, so nothing is made behind a link. `PathEscape` where
    a link stands on the way, ``OSError`` for a file there or a missing right; what was made on
    the way there is gone again then. The answer has an entry for every level that was missing,
    from the top: the identity of the folder made there, for `_drop_empty`.

    NAMED BOUNDARY, the facade: not on ``vaf/__init__.py``. Measured: its callers are the writers
    of this module and the coder's project folder. An application makes its own folders and passes
    their real path to ``vaf.open_for_write(expect_folder=)``."""
    levels, made = 0, []

    def make(there: str, missing) -> None:
        nonlocal levels
        levels = len(missing)
        made.clear()
        folder_below(there, missing, create=True, found=made)
    try:
        _from_nearest(os.path.abspath(folder), make)
    except BaseException:
        _drop_empty(folder, made + [None] * (levels - len(made)))
        raise
    return made


def _drop_empty(folder: str, made: list) -> None:
    """Remove the last levels of ``folder`` again, as far as they are there and empty: what
    `make_folder` answered, for a write that then failed. A level somebody put something in stays,
    another folder that is at its place by now does, and so do the ones above either. Best effort,
    never behind a link."""
    def drop(there: str, missing) -> None:
        left = len(made) - len(missing)
        if left <= 0:
            return

        def ours(info: os.stat_result) -> bool:
            return made[left - 1] == (info.st_dev, info.st_ino)
        if not _DIR_FD:
            there = folder_below(there, ())
            while left and ours(os.lstat(there)):
                os.rmdir(there)
                there = os.path.dirname(there)
                left -= 1
            return
        above, name = os.path.split(there)
        fd, _real = open_folder(above, expect_folder=above)
        try:
            while ours(os.stat(name, dir_fd=fd, follow_symlinks=False)):
                os.rmdir(name, dir_fd=fd)
                left -= 1
                if not left:
                    return
                above, name = os.path.split(above)
                higher, _real = open_folder("..", dir_fd=fd, expect_folder=above)
                os.close(fd)
                fd = higher
        finally:
            os.close(fd)
    try:
        _from_nearest(os.path.abspath(folder), drop)
    except (OSError, PathEscape):
        pass


def folder_error(exc: BaseException, path) -> str:
    """`describe_error` for a write to ``path`` in the folder that was judged for it. A folder
    that was replaced gets words of its own, without the one that was found in its place: that
    may be somebody else's."""
    if isinstance(exc, (FolderMoved, WriteRefused)):
        return f"the folder of {path} was replaced by a link or another folder"
    return describe_error(exc)


# What the writers of a finished entry share. ``fd`` is the folder's handle, or None on a host
# without folder handles, where each of these goes by the path of a folder judged right before.

@contextlib.contextmanager
def _held(folder: str):
    """``folder`` (a REAL path) held open for the block, and refused when it is another one."""
    if not _DIR_FD:
        folder_below(folder, ())
        yield None
        return
    fd, _real = open_folder(folder, expect_folder=folder)
    try:
        yield fd
    finally:
        os.close(fd)


def _still_held(folder: str, fd: Optional[int]) -> None:
    """`FolderMoved` when another folder is at the path by now. What is put in place would be in
    the judged one, and nobody would find it where the caller says it is."""
    if fd is None:
        return
    with _held(folder) as now:
        if not os.path.samestat(os.fstat(now), os.fstat(fd)):
            raise FolderMoved(f"{folder} is another folder now")


def _temporary_name() -> str:
    # Not hidden: in the home folder a dot name counts as its configuration.
    import secrets
    return f"vaf_{secrets.token_hex(8)}.tmp"


def _entry_stat(folder: str, fd: Optional[int], name: str) -> os.stat_result:
    if fd is None:
        return os.lstat(os.path.join(folder, name))
    return os.stat(name, dir_fd=fd, follow_symlinks=False)


def _put_entry(folder: str, fd: Optional[int], name: str,
               to_folder: str, to_fd: Optional[int], to_name: str) -> None:
    """Rename one entry, replacing a file or link that is there. A folder replaces neither: that
    is a ``NotADirectoryError``. At an empty folder it takes the place (rename(2)); on Windows a
    folder replaces no folder either, a ``FileExistsError``."""
    from vaf.core.secure_store import _retry_sharing_violation

    def put() -> None:
        if fd is not None:
            os.replace(name, to_name, src_dir_fd=fd, dst_dir_fd=to_fd)
            return
        source = os.path.join(folder_below(folder, ()), name)
        target = os.path.join(folder_below(to_folder, ()), to_name)
        if not _is_folder(os.lstat(source)):
            os.replace(source, target)
            return
        # On Windows `os.replace` puts the folder there and the file is gone. `os.rename` refuses
        # whatever is there, in one step, and still changes the case of a name.
        try:
            os.rename(source, target)
        except FileExistsError:
            if os.path.isdir(target) and not os.path.islink(target):
                raise
            raise NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR)) from None
    _retry_sharing_violation(put)


def _respell_entry(folder: str, fd: Optional[int], name: str, to_name: str) -> None:
    """After ``name`` was renamed to ``to_name`` in one folder: give the entry that spelling when
    the folder still holds the old one. Linux renames "Notes" to "notes" without an error and
    without a change where a folder ignores case. It is then renamed twice, by a free name.

    What the folder lists decides, not the kind of disk. An entry that appears at ``to_name``
    between the look and the rename is replaced, as in `move_below`."""
    def nfd(text):
        return unicodedata.normalize("NFD", text)

    def names():
        return os.listdir(folder_below(folder, ()) if fd is None else fd)

    def spelled(found) -> bool:                 # HFS+ keeps every name in NFD
        return any(n == to_name or (n != name and nfd(n) == nfd(to_name)) for n in found)

    def rename(old: str, new: str) -> None:
        try:
            _entry_stat(folder, fd, new)
        except FileNotFoundError:
            _put_entry(folder, fd, old, folder, fd, new)
        else:
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST))

    try:
        _entry_stat(folder, fd, name)
        found = names()
    except (OSError, PathEscape):               # gone from the old name, or nothing to compare
        return
    if spelled(found):
        return
    old = name if name in found else next((n for n in found if _same_entry(n, name)), name)
    between = _temporary_name()
    rename(name, between)
    try:
        rename(between, to_name)
    except BaseException:
        try:
            rename(between, old)
        except (OSError, PathEscape):
            raise OSError(f"{old} is called {between} in its folder now, and could get neither "
                          "the new name nor its old one back") from None
        raise
    try:
        found = names()
    except (OSError, PathEscape):
        return
    if not spelled(found):
        raise OSError("the folder keeps its own spelling of this name")


def _discard_entry(folder: str, fd: Optional[int], name: str) -> None:
    """Remove a temporary file, link or folder tree from the folder it was made in. Best effort."""
    try:
        remove_below(folder, name, file=not _is_folder(_entry_stat(folder, fd, name)),
                     keep_going=True, dir_fd=fd)
    except (OSError, PathEscape):
        pass


def _is_folder(info: os.stat_result) -> bool:
    import stat as _stat
    return _stat.S_ISDIR(info.st_mode)


@contextlib.contextmanager
def replacing_below(folder, name, *, create: bool = False, new_mode: Optional[int] = None,
                    judged: bool = False):
    """The file ``name`` in ``folder`` (a REAL path, `place_for_write`), written in one step:
    ``with replacing_below(folder, name) as f`` gives a binary file to write into, and the file
    is put in place when the block ends. Whoever reads ``name`` finds the old content or the new
    one, never a part. When the block raises, or the end of it fails (`PathEscape`, ``OSError``,
    `WriteRefused` is one), ``name`` is as it was, the temporary file is gone and so are the
    folders made for it. A link at ``name`` is replaced, never followed.

    For a file in a folder somebody else can change while it is written, a download of minutes
    included: the write and the replace are both relative to one handle of ``folder``, whose
    kernel path must be ``folder``.

    - ``create`` makes the missing levels of ``folder`` first, never behind a link.
    - ``new_mode``: a file that is replaced keeps its permissions and a new one gets these. The
      temporary file can be read by this account alone until its content is complete.
      Without it the file gets the permissions the system gives a new one.
    - The place is asked for as in `open_for_write` (VAF's own state and code, the home
      directory's configuration). ``judged`` is for a caller that asked a rule of its own about
      the same folder and name: the web editors, where an administrator may save into VAF's
      data directory (`vaf.core.file_revision.write_if_revision`).

    A process that is killed inside the block leaves its ``vaf_<16 hex>.tmp`` behind.

    NAMED BOUNDARY, Windows (no folder handles): the folder is judged by `folder_below` before
    the write and again right before every attempt to replace, which goes by path, so only what
    is swapped in between those two is not seen. A replace refused because another program holds
    the file is tried again for half a second. Permissions are the folder's there.

    NAMED BOUNDARY, the facade: not on ``vaf/__init__.py``, and neither is `replace_below`.
    Measured: their callers are all in ``vaf/core`` (`vaf.core.session.write_workspace_label`,
    `write_if_revision`, `vaf.core.ftp.download`) and ``vaf/tools`` (``write_file``,
    ``download_file``, ``ssh``). An application has ``vaf.open_for_write(expect_folder=)``
    for the same containment; only the replace in one step is missing there. The code audit's
    state (`vaf.core.code_audit`) keeps its own form: it holds its folder's handle across a
    comparison of the folder's identity, which a path cannot carry."""
    import stat as _stat
    from vaf.core.secure_store import _on_windows
    entry = _entry_name(name)
    folder = os.path.abspath(os.fspath(folder))
    target = os.path.join(folder, entry)
    what = "" if judged else _protected(target)
    if what:
        raise WriteRefused(f"refusing to write {target}: it is {what}; choose another folder")
    temporary = _temporary_name()
    made = make_folder(folder) if create else []
    try:
        with _held(folder) as fd:
            try:
                mode = None
                if new_mode is not None and not _on_windows():
                    try:
                        old = _entry_stat(folder, fd, entry)
                        mode = old.st_mode & 0o777 if _stat.S_ISREG(old.st_mode) else new_mode
                    except FileNotFoundError:
                        mode = new_mode
                # The folder was asked for above, with the name that counts.
                with _open_checked(os.path.join(folder, temporary), "wb", lambda _path: "",
                                   exclusive=True, expect_folder=folder, dir_fd=fd,
                                   perm=0o666 if new_mode is None else 0o600) as f:
                    yield f
                    f.flush()
                    os.fsync(f.fileno())
                    if mode is not None:
                        try:
                            os.fchmod(f.fileno(), mode)
                        except OSError:         # a file system without permissions
                            pass
                _still_held(folder, fd)
                _put_entry(folder, fd, temporary, folder, fd, entry)
            except BaseException:
                _discard_entry(folder, fd, temporary)
                raise
    except BaseException:
        _drop_empty(folder, made)
        raise


def replace_below(folder, name, data: bytes, *, create: bool = False,
                  new_mode: Optional[int] = None, judged: bool = False) -> None:
    """`replacing_below` for content that is complete already: ``data`` is the file."""
    with replacing_below(folder, name, create=create, new_mode=new_mode, judged=judged) as f:
        f.write(data)


def move_below(src_folder, src_name, dst_folder, dst_name, *, replace: bool = True) -> None:
    """Move the file, link or folder ``src_name`` in ``src_folder`` to ``dst_name`` in
    ``dst_folder``, both folders REAL paths (`place_for_write`) that the caller judged. Missing
    levels of ``dst_folder`` are made. Raises ``OSError`` or `PathEscape`; the source is then whole
    and nothing is at the target that was not there before, but for the one case that says so
    itself (a copy that is complete and an original that could not be removed, or not all of it).

    For folders somebody else can change meanwhile: everything goes relative to one handle of each
    folder, whose kernel path must be the one given. A link is moved as a link, never followed. A
    file or a link that is at ``dst_name`` is replaced, but never by a folder
    (``NotADirectoryError``); with ``replace=False`` whatever is there is a ``FileExistsError``. A
    name can change its case only, also in a folder that ignores case (`_respell_entry`); if neither the new name nor the old one can be given to the entry, the
    error says what it is called.

    To another file system the entry is copied under a temporary name in ``dst_folder`` first
    (`_copy_entry`: links as links, permissions and times kept), put in place, and only then is the
    source removed. What cannot be removed afterwards, a folder with entries but without the right
    to write in it, is refused before anything is put in place. A pipe or a device is not copied.

    NAMED BOUNDARIES. A file, a link or an empty folder that appears at ``dst_name`` between the
    look and the rename is replaced in spite of ``replace=False``, by a folder only an empty folder:
    Python has no rename that refuses it (for a folder on Windows it has). What somebody adds
    to a folder, or changes in it, while it is copied to another file system stays at the source
    (`remove_below`, ``copied``; size and time of change decide), and the error says so. The
    copy is not forced to the disk file by file, as in ``shutil.move``. A tree is copied down to
    about five hundred levels, two handles each, which the whole process shares meanwhile; a deeper
    one is an error like any other. On a mount whose file numbers change between two looks (some
    FUSE mounts) the copy arrives, the original stays, and the error says so. A link is noted by its
    name, right before its text is read.
    Windows (no folder handles): both folders are judged by `folder_below` right before every
    attempt, which goes by path, so only what is swapped in between those two is not seen, and a
    tree for another drive is copied and removed by its path, with what somebody adds or changes in it
    meanwhile.

    NAMED BOUNDARY, the facade: not on ``vaf/__init__.py``. Measured: one caller, ``move_file`` in
    ``vaf/tools``. An application moves on an account's behalf by calling that tool through
    ``ToolCaller``."""
    entry, target = _entry_name(src_name), _entry_name(dst_name)
    src_folder = os.path.abspath(os.fspath(src_folder))
    dst_folder = os.path.abspath(os.fspath(dst_folder))
    with _held(src_folder) as src:
        source, copied = _entry_stat(src_folder, src, entry), None
        made = make_folder(dst_folder)
        try:
            with _held(dst_folder) as dst:
                if not replace:
                    try:
                        _entry_stat(dst_folder, dst, target)
                    except FileNotFoundError:
                        pass
                    else:
                        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST))
                try:
                    _put_entry(src_folder, src, entry, dst_folder, dst, target)
                except OSError as e:
                    if e.errno != errno.EXDEV:
                        raise
                else:
                    if entry != target and os.path.samefile(
                            *((src_folder, dst_folder) if src is None else (src, dst))):
                        _respell_entry(src_folder, src, entry, target)
                    return
                temporary = _temporary_name()
                try:
                    if dst is None:
                        _copy_by_path(os.path.join(src_folder, entry),
                                      os.path.join(dst_folder, temporary))
                    else:
                        if not os.access(".", os.W_OK | os.X_OK, dir_fd=src):
                            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))
                        copied = _copy_entry(src, entry, dst, temporary)
                        if (source.st_dev, source.st_ino) not in copied:
                            raise PathEscape(f"{entry} changed while it was moved; try again")
                    _still_held(dst_folder, dst)
                    _put_entry(dst_folder, dst, temporary, dst_folder, dst, target)
                except BaseException:
                    _discard_entry(dst_folder, dst, temporary)
                    raise
        except BaseException:
            _drop_empty(dst_folder, made)
            raise
        try:
            _still_held(src_folder, src)
            now = _entry_stat(src_folder, src, entry)
            if not os.path.samestat(source, now):
                raise PathEscape("another file or folder is at that name now")
            if not _is_folder(source):
                _unchanged(entry, source, now)
            remove_below(src_folder, entry, file=not _is_folder(source), keep_going=True,
                         dir_fd=src, copied=copied)
        except (OSError, PathEscape) as e:
            raise OSError("the copy is complete, but the original could not be removed: "
                          + folder_error(e, os.path.join(src_folder, entry))) from None


def _copy_entry(src: int, name: str, dst: int, to_name: str) -> dict:
    """Copy ``name`` in the folder handle ``src`` to ``to_name`` in ``dst``, with everything in it.
    The answer is what was copied, `_version` by identity: what may be removed afterwards. A file
    and a folder are noted from the handle they were read through, not from their name.
    Every level is reached through the handle of the one above it and no link is followed. A loop
    and not a recursion, so a deep tree is no `RecursionError`."""
    import stat as _stat
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    # One row per open folder: its two handles, what its source is, and the names still to copy.
    levels, copied = [(src, dst, None, [(name, to_name)])], {}
    try:
        while levels:
            here, there, info, names = levels[-1]
            if not names:
                if info is not None:            # after its content: writing in it sets its time
                    _copy_attributes(here, there, info)
                    os.close(here)
                    os.close(there)
                levels.pop()
                continue
            inner, inner_to = names.pop()
            info = os.stat(inner, dir_fd=here, follow_symlinks=False)
            if _stat.S_ISLNK(info.st_mode):
                os.symlink(os.readlink(inner, dir_fd=here), inner_to, dir_fd=there)
                try:
                    os.utime(inner_to, ns=(info.st_atime_ns, info.st_mtime_ns), dir_fd=there,
                             follow_symlinks=False)
                except NotImplementedError:
                    pass
                except OSError as e:
                    _only_unsupported(e)
            elif _stat.S_ISREG(info.st_mode):
                info = _copy_file(here, inner, there, inner_to)
            elif _stat.S_ISDIR(info.st_mode):
                opened = os.open(inner, flags, dir_fd=here)
                try:
                    info, below = os.fstat(opened), sorted(os.listdir(opened))
                    if below and not os.access(".", os.W_OK | os.X_OK, dir_fd=opened):
                        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))
                    os.mkdir(inner_to, 0o700, dir_fd=there)
                    copy = os.open(inner_to, flags, dir_fd=there)
                except BaseException:
                    os.close(opened)
                    raise
                levels.append((opened, copy, info, [(n, n) for n in below]))
            else:
                raise PathEscape(f"{inner} is a pipe or a device and stays on its file system")
            copied[info.st_dev, info.st_ino] = _version(info)
    finally:
        for here, there, info, _names in levels:
            if info is not None:
                os.close(here)
                os.close(there)
    return copied


def _copy_file(src: int, name: str, dst: int, to_name: str) -> os.stat_result:
    """Copy one file; the answer is what the file that was read is."""
    import stat as _stat
    cloexec = getattr(os, "O_CLOEXEC", 0)
    # O_NONBLOCK: a pipe put in the file's place does not hold the call.
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | cloexec, dir_fd=src)
    with os.fdopen(fd, "rb") as old:
        before = os.fstat(fd)
        if not _stat.S_ISREG(before.st_mode):
            raise PathEscape(f"{name} changed while it was moved; try again")
        with os.fdopen(os.open(to_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                               | cloexec, 0o600, dir_fd=dst), "wb") as new:
            shutil.copyfileobj(old, new, 1024 * 1024)
            new.flush()
            _unchanged(name, before, os.fstat(fd))
            _copy_attributes(fd, new.fileno(), before)
        return before


def _unchanged(name: str, before: os.stat_result, now: os.stat_result) -> None:
    """A file somebody still writes into is not removed for a copy of its beginning."""
    if ((before.st_size, before.st_mtime_ns) != (now.st_size, now.st_mtime_ns)
            or not os.path.samestat(before, now)):
        raise PathEscape(f"{name} changed while it was moved; try again")


def _only_unsupported(e: OSError) -> None:
    """Pass over what the file system there does not have or this user may not set; a full disk or
    a broken one is raised, so the original stays."""
    if e.errno not in (errno.EPERM, errno.EACCES, errno.EINVAL, errno.ENOSYS, errno.ENOTSUP,
                       errno.EOPNOTSUPP, getattr(errno, "ENODATA", errno.ENOTSUP)):
        raise e


def _copy_attributes(src: int, dst: int, info: os.stat_result) -> None:
    """What ``shutil.copystat`` keeps, from handle to handle: extended attributes, permissions and
    times, as far as the file system there has them. The set-user and set-group bits only for a
    file of this very user: the copy belongs to it, and the original's owner did not grant that."""
    import stat as _stat
    if hasattr(os, "listxattr"):
        try:
            names = os.listxattr(src)
        except OSError as e:
            _only_unsupported(e)
            names = []
        for name in names:
            try:
                os.setxattr(dst, name, os.getxattr(src, name))
            except OSError as e:
                _only_unsupported(e)
    mode = _stat.S_IMODE(info.st_mode)
    try:
        os.fchmod(dst, mode if info.st_uid == os.geteuid() else mode & 0o1777)
    except OSError as e:                        # a file system without permissions
        _only_unsupported(e)
    try:
        os.utime(dst, ns=(info.st_atime_ns, info.st_mtime_ns))
    except OSError as e:
        _only_unsupported(e)


def _copy_by_path(src: str, dst: str) -> None:
    """The Windows branch (see the named boundary in `move_below`)."""
    if os.path.islink(src):
        os.symlink(os.readlink(src), dst, target_is_directory=os.path.isdir(src))
    elif os.path.isdir(src):
        shutil.copytree(src, dst, symlinks=True)
    else:
        before = os.lstat(src)
        shutil.copy2(src, dst, follow_symlinks=False)
        _unchanged(os.path.basename(src), before, os.lstat(src))


def real_folder(path) -> str:
    """The REAL path of the folder ``path`` as the disk spells it: ``os.path.realpath`` keeps
    another case or Unicode form as it was typed, the kernel's answer for the open folder does
    not. ``OSError`` for a missing folder."""
    if not _DIR_FD:
        return os.path.realpath(path, strict=True)
    fd, real = open_folder(path)
    os.close(fd)
    return real


def _same_entry(found: str, name: str) -> bool:
    """Whether the disk's ``found`` is the entry opened as ``name``, on a volume that ignores
    case and Unicode form too."""
    def fold(text):
        return unicodedata.normalize("NFD", unicodedata.normalize("NFD", text).casefold())
    return found == name or fold(found) == fold(name)


def folder_below(root, parts, *, create: bool = False, found: Optional[list] = None) -> str:
    """The REAL path of the folder ``parts`` (entry names, one per level) names below
    ``root``, itself a REAL path (no links on the way); with ``create`` every missing level
    is made. ``found`` is filled with the identity ``(st_dev, st_ino)`` of every level's folder.

    For a folder inside one that somebody else can fill with links, before a file in it is
    opened: hand the answer to `open_for_write` or `open_for_read` as ``expect_folder``, which
    compares again, so a folder swapped for a link in between is refused.

    Every level is opened relative to the handle of the one above it (`open_folder` with
    ``follow=False``), and its kernel path must be the level's own name below the one before
    (`_same_entry`; the answer spells it as the disk does). So a link at any level is refused, and nothing is ever made behind one. Raises
    `PathEscape` for a link, for an entry that is no folder and for a part that is not one
    entry name; `FolderMoved` when ``root`` is not the real path it was given as;
    ``FileNotFoundError`` for a missing level without ``create``; any other ``OSError`` as it is.

    NAMED BOUNDARY, Windows (no folder handles): each level is made by path and resolved
    afterwards, and must resolve to itself, which refuses a link, a junction and a short name
    (``git~1`` for ``.git``). A level swapped for a link at that moment can get one empty
    folder; no file, because the open compares the folder again.

    NAMED BOUNDARY, the facade: not on ``vaf/__init__.py``. Measured: its callers are the
    snapshots (`vaf.core.snapshot`), the project notes (`vaf.core.persistence`) and the chat
    folders (`vaf.core.session.chat_folder_for_write`), all in ``vaf/core``. It joins the
    facade with its first caller outside the core, as `open_folder` does. The remaining walks of this kind (``PersistenceManager._open_base``,
    the code audit's state folder) keep a handle or the folder's identity across the step,
    which a path cannot carry."""
    base = os.fspath(root)
    names = [_entry_name(part) for part in parts]
    if not _DIR_FD:
        return _folder_below_by_path(base, names, create, found)
    fd, real = open_folder(base, expect_folder=base)
    try:
        for name in names:
            child, child_real = open_folder(name, dir_fd=fd, follow=False, create=create,
                                            path_hint=os.path.join(real, name))
            above, spelled = os.path.split(child_real)
            if above != real or not _same_entry(spelled, name):
                os.close(child)
                raise FolderMoved(f"its folder is {child_real}, not {os.path.join(real, name)} "
                                  "(a link on the way)")
            os.close(fd)
            fd, real = child, child_real
            if found is not None:
                info = os.fstat(fd)
                found.append((info.st_dev, info.st_ino))
        return real
    finally:
        os.close(fd)


def _folder_below_by_path(base: str, names, create: bool, found: Optional[list] = None) -> str:
    """The Windows branch (see the named boundary in `folder_below`)."""
    def _judge(path: str) -> None:
        if (os.path.islink(path)
                or os.path.normcase(os.path.realpath(path)) != os.path.normcase(path)):
            raise FolderMoved(f"{path} is not its own real path (a link on the way)")
        if not os.path.isdir(path):
            os.lstat(path)                      # a missing level: FileNotFoundError
            raise PathEscape(f"{path} is not a folder")

    real = os.path.abspath(base)
    _judge(real)
    for name in names:
        real = os.path.join(real, name)
        if create:
            try:
                os.mkdir(real)
            except FileExistsError:
                pass
        _judge(real)
        if found is not None:
            info = os.lstat(real)
            found.append((info.st_dev, info.st_ino))
    return real


def open_for_read(path, *, expect_folder=None):
    """Open ``path`` to read it, as a binary file object, or raise `PathEscape` (`FolderMoved`
    for a folder that is not ``expect_folder``) or ``OSError`` (missing, no permission).

    The read twin of `open_for_write`, for a file in a folder somebody else can fill with
    links (a project a sandbox environment mounts) whose text goes somewhere that matters, a
    model's prompt above all. Reading by path decides on one thing and reads another: ``open``
    follows a link in the last component, and a folder on the way can be swapped for a link
    between the caller's check and the read. So:

    - The file's folder is opened first (`open_folder`) and, with ``expect_folder``, its
      handle's kernel path must be that REAL path (compared as given, never resolved). A link
      swapped in for the folder or any folder above it is refused (`FolderMoved`).
    - The file is opened relative to that handle with ``O_NOFOLLOW``: a link as the last
      component is refused, never followed.
    - Only a regular file is read; a pipe or a device is refused without blocking
      (``O_NONBLOCK`` for the open, blocking again before the file object is returned).

    NAMED BOUNDARY, Windows (no folder handles, no ``O_NOFOLLOW``): a link at the name is
    refused (``lstat``), the opened file must be the very file checked before the open
    (``samestat``: a file or folder link swapped in only for the moment of the open opens
    another file and is refused), and with ``expect_folder`` the file's resolved folder is
    compared after the open. A folder link in place over both the check and the open, and gone
    again before that comparison, is still read; simulated on Linux with this branch forced
    and a racer exchanging the folder and a link in one step, 635 of 20000 reads of the
    project notes (7053 without the ``samestat``). Closing it means comparing the opened
    handle's final path (``GetFinalPathNameByHandleW``), which needs a Windows host to verify.
    NAMED BOUNDARY: a hard link is the same file under a second name and passes, as for every
    writer.

    NAMED BOUNDARY, the facade: not on ``vaf/__init__.py``. An application reads a file somebody
    else named through ``vaf.walk_allowed``, whose entries open with this and which also decides
    whether the file may be read; this function decides nothing, and its two callers outside
    the core (`JudgedEntry.open` for the file tools, the workspace search of the web server)
    have decided before. The other public lane is ``vaf.code_audit(expect_folder=)``. Its users
    in the core are the project notes (`vaf.core.persistence`), the project's
    VAF.md (`vaf.core.project_context`), the code audit (`vaf.core.code_audit`), the office
    reader (`vaf.core.office_package`), the editors' saves (`vaf.core.file_revision`) and the
    snapshots (`vaf.core.snapshot`)."""
    import errno
    import stat as _stat
    raw = os.path.abspath(os.fspath(path))
    parent, name = os.path.split(raw)
    if not name:
        raise PathEscape(f"{raw} names a folder, not a file")
    if _DIR_FD:
        dfd, _real = open_folder(parent, expect_folder=expect_folder)
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                         | getattr(os, "O_CLOEXEC", 0), dir_fd=dfd)
        except OSError as e:
            if e.errno in (errno.ELOOP, errno.EMLINK):   # EMLINK: FreeBSD's O_NOFOLLOW
                raise PathEscape(f"{raw} is a link") from None
            raise
        finally:
            os.close(dfd)
    else:
        checked = os.lstat(raw)
        if not _stat.S_ISREG(checked.st_mode):
            raise PathEscape(f"{raw} is a link or not a regular file")
        fd = os.open(raw, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    try:
        info = os.fstat(fd)
        if not _stat.S_ISREG(info.st_mode):
            raise PathEscape(f"{raw} is not a regular file")
        if not _DIR_FD:
            # The file that was opened must be the one just checked: a link swapped in for the
            # file, or for the folder, for the moment of the open opens another file, even
            # when the name is restored before the comparison below.
            if not os.path.samestat(info, checked):
                raise PathEscape(f"{raw} changed while it was opened")
            if expect_folder is not None:
                expected = os.path.normcase(os.path.abspath(os.fspath(expect_folder)))
                real = os.path.normcase(os.path.dirname(os.path.realpath(raw)))
                if real != expected:
                    raise FolderMoved(f"its folder is {real}, not {expected} (a link on the way)")
        elif hasattr(os, "set_blocking"):
            os.set_blocking(fd, True)
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


_ENTRY_CHANGED = "the file or its folder changed while it was being opened; try again"


class JudgedEntry:
    """One entry of a `JudgedWalk`: judged, and reached by what was judged.

    ``path`` is the spelling below the folder the walk was asked for, for showing. ``real`` is
    the path without links the judgement was made on; `open`, `stat` and `add_to_tar` go to that
    one through its folder's handle, so an entry or a folder swapped for a link after the
    judgement is refused and never followed. ``is_link`` says the entry itself is a link;
    ``is_dir`` and ``is_file`` then speak of its target. A pipe, a device or a link to nothing
    is neither."""

    __slots__ = ("path", "real", "name", "is_link", "is_dir", "is_file", "_stat")

    def __init__(self, path, real, name, is_link, is_dir, is_file, stat=None):
        self.path, self.real, self.name = path, real, name
        self.is_link, self.is_dir, self.is_file, self._stat = is_link, is_dir, is_file, stat

    def open(self):
        """The file to read, binary (`open_for_read`): `PathEscape` or ``OSError`` otherwise.
        Either can be shown to whoever asked for the file: `open_for_read` says which folder it
        found in the judged one's place, and that may be somebody else's, so its `PathEscape`
        gets words without a path here, and an ``OSError`` names `path` as it was spelled."""
        try:
            return open_for_read(self.real, expect_folder=os.path.dirname(self.real))
        except PathEscape as e:
            raise type(e)(_ENTRY_CHANGED if self.is_file
                          else f"{self.path} is not a file") from None
        except OSError as e:
            e.filename = self.path
            raise

    def stat(self) -> os.stat_result:
        """What `real` is, never through a link."""
        if self._stat is None:
            try:
                self._stat = _stat_judged(self.real)
            except PathEscape as e:
                raise type(e)(_ENTRY_CHANGED) from None
        return self._stat

    def add_to_tar(self, tar, arcname: str) -> int:
        """This file or folder into an open `tarfile.TarFile`, owned by nobody in particular. A
        file's bytes come from the handle `open` gives, its size from the same handle, and that
        size is the answer (0 for a folder)."""
        import tarfile
        if self.is_file:
            with self.open() as fh:
                info = tar.gettarinfo(arcname=arcname, fileobj=fh)
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                tar.addfile(info, fh if info.isreg() else None)
            return info.size
        if not self.is_dir:
            raise PathEscape(f"{self.path} is not a file or a folder")
        st = self.stat()
        info = tarfile.TarInfo(arcname)
        info.type, info.mode, info.mtime = tarfile.DIRTYPE, st.st_mode & 0o7777, int(st.st_mtime)
        tar.addfile(info)
        return 0


def _stat_judged(real: str) -> os.stat_result:
    parent, name = os.path.split(real)
    if not _DIR_FD or not name:
        return os.lstat(real)
    fd, _real = open_folder(parent, expect_folder=parent)
    try:
        return os.stat(name, dir_fd=fd, follow_symlinks=False)
    finally:
        os.close(fd)


class JudgedWalk:
    """`os.walk` for a folder on somebody's behalf: ``judge`` decides on every single entry.

    Asking about the folder a walk starts in says nothing about what lies below it: a link
    leads out of it, and a folder below it can be one that a read of its own is refused for.
    So, for every tool that searches, lists, copies or sends a folder:

    - ``judge(path)`` gives the refusal for a path, or "" when it may be read. It is asked for
      the start (`PathEscape` with its text on a refusal, the one thing iterating raises) and
      for every entry, on the entry's path and on its path without links; for the start and
      for a link, whose path is resolved in between, always both.
    - A refused entry is left out and counted (``left_out``, complete once the walk is). A
      refused folder is not opened. A refused link counts when ``wanted`` takes its name, also
      where it leads to a folder: the count does not tell what is behind it.
    - A link is judged by its target too. One to a file is an entry like any other; a linked
      folder is named among ``dirs`` and never descended into. A link to nothing, or one that
      never ends, is left out like a refused one: the kernel is asked first, so neither is
      followed any further.
    - Each folder is listed through a handle whose kernel path must be the path that was
      judged, and `JudgedEntry` opens files the same way: judging and reading are about one
      file, whatever is renamed or swapped in between.

    Iterating yields ``(folder, dirs, files)`` like `os.walk` from the top down: ``folder`` the
    path as spelled, the lists `JudgedEntry` in the folder's own order (``files`` holds
    everything that is no folder). Taking entries out of ``dirs``, or reordering it, steers the
    walk. A start that is a file yields that one file, so a caller needs no second code path.

    ``skip(name)`` leaves a folder out before anything is asked about it, ``wanted(name)`` does
    it for everything else; neither counts as left out. ``stats=True`` keeps each entry's stat
    from the listing (a caller that needs them all saves opening each folder again).
    ``onerror(exc)`` gets the ``OSError`` of a folder that could not be read; without it that
    folder is passed over.

    The two shortcuts keep a large tree affordable. ``clear(real)`` says that no place the
    judge treats specially lies inside a folder; then below it only names can matter, and an
    entry whose name ``plain(name)`` calls harmless takes its folder's answer. A judge without
    such shortcuts is asked every time.

    NAMED BOUNDARY, Windows (no folder handles): a folder is listed by its path after that path
    was resolved again and compared, so what is swapped in between those two calls is not seen.
    NAMED BOUNDARY: a hard link is the same file under a second name, as for `open_for_read`.
    NAMED BOUNDARY, the facade: ``vaf.walk_allowed`` is the public form, with the file tools'
    own rule as the judge. A judge of one's own is used by three places in VAF: the web server's
    lists of a workspace, whose rule is "inside this folder", a sandbox environment's
    ``copy_in`` without a walk, and `vaf.tools.filesystem.open_stored`. An application that
    needs one has not come up; the rule a tool must follow is the file tools'."""

    def __init__(self, root, judge, *, clear=None, plain=None, skip=None, wanted=None,
                 stats: bool = False, onerror=None):
        self.root = os.path.abspath(os.fspath(root))
        self.left_out = 0
        self._judge, self._clear, self._plain = judge, clear, plain
        self._skip = skip or (lambda _name: False)
        self._wanted, self._stats, self._onerror = wanted, stats, onerror
        self._clear_folders: dict = {}

    def _refused(self, path: str, real: str) -> str:
        return self._judge(path) or (self._judge(real) if real != path else "")

    def _follow(self, path: str) -> Tuple[str, Optional[os.stat_result]]:
        """Where ``path`` leads: the path without links as the kernel names its folder, and what
        is there (None: nothing)."""
        real = os.path.realpath(path)
        parent, name = os.path.split(real)
        if not name:
            return real, os.lstat(real)
        try:
            if not _DIR_FD:
                return real, os.lstat(real)
            try:
                # Asked of the folder itself: a file system that ignores letter case opens it
                # under a name that is not the one the kernel gives, and `_list` compares. Not
                # through the folder above it, which may be one that cannot be listed.
                fd, real = open_folder(real)
            except OSError:
                fd, parent = open_folder(parent)
                real = os.path.join(parent, name)
                try:
                    return real, os.stat(name, dir_fd=fd, follow_symlinks=False)
                finally:
                    os.close(fd)
            try:
                return real, os.fstat(fd)
            finally:
                os.close(fd)
        except (FileNotFoundError, NotADirectoryError):     # or below something that is a file
            return real, None

    def _is_clear(self, real: str) -> bool:
        return bool(self._clear and self._plain and self._clear(real))

    def _judge_target(self, real: str) -> str:
        """The refusal for the end of a link. Many links lead into one folder, so its answer is
        kept for the walk: where it is allowed and `clear`, a plain name takes it over, as below
        any other clear folder."""
        parent, name = os.path.split(real)
        if parent not in self._clear_folders:
            self._clear_folders[parent] = self._is_clear(parent) and not self._judge(parent)
        if self._clear_folders[parent] and name and self._plain(name) and not is_overlong_path(real):
            return ""
        return self._judge(real)

    def _entry(self, path: str, name: str, is_link: bool, clear: bool = False) -> JudgedEntry:
        """The entry at the end of ``path``, judged; `PathEscape` with the refusal. Below a
        ``clear`` folder a link's own path has only its name to be refused for."""
        import stat as _stat
        refusal = ("" if clear and self._plain(name) and not is_overlong_path(path)
                   else self._judge(path))
        if refusal:
            raise PathEscape(refusal)
        try:
            real, st = self._follow(path)
        except PermissionError as e:
            raise PathEscape(f"{path} cannot be read: its folder, or one above it, gives no "
                             "permission to open it. Check the folder's permissions.") from e
        except (OSError, ValueError) as e:
            if getattr(e, "errno", None) == errno.ENAMETOOLONG:
                raise PathEscape(f"{path} cannot be read: the file name is too long") from e
            raise PathEscape(f"{path} cannot be resolved") from e
        # Also where the two are spelled alike: a link that stood on the way when ``path`` was
        # judged may be the folder itself by now.
        refusal = self._judge_target(real)
        if refusal:
            raise PathEscape(refusal)
        if st is not None and _stat.S_ISLNK(st.st_mode):
            raise PathEscape(f"{path} changed while it was read")
        mode = st.st_mode if st is not None else 0
        return JudgedEntry(path, real, name, is_link, _stat.S_ISDIR(mode), _stat.S_ISREG(mode), st)

    def _list(self, here: str, real: str, clear: bool):
        """The judged entries of one folder: ``(dirs, files)``."""
        dirs, files = [], []
        if _DIR_FD:
            fd, _real = open_folder(real, expect_folder=real, follow=False)
        else:
            fd = None
            if os.path.normcase(os.path.realpath(real)) != os.path.normcase(real):
                raise FolderMoved(f"{real} is not its own real path (a link on the way)")
        try:
            with os.scandir(real if fd is None else fd) as entries:
                for item in entries:
                    try:
                        entry = self._listed(item, here, real, clear, fd)
                    except OSError:                 # gone since it was listed
                        continue
                    if entry is not None:
                        (dirs if entry.is_dir else files).append(entry)
        finally:
            if fd is not None:
                os.close(fd)
        return dirs, files

    def _listed(self, item, here: str, real: str, clear: bool, fd) -> Optional[JudgedEntry]:
        """One entry of the folder being listed, or None when it is left out."""
        name = item.name
        path = os.path.join(here, name)
        is_dir = item.is_dir(follow_symlinks=False)
        if item.is_symlink() or (fd is None and is_dir and _is_linked_folder(path)):
            # Reached through a link the spelled path is judged by more than its last name.
            return self._linked(path, name, clear and here == real)
        if (self._skip if is_dir else self._not_wanted)(name):
            return None
        target = path if here == real else os.path.join(real, name)
        if not (clear and self._plain(name) and not is_overlong_path(path)
                ) and self._refused(path, target):
            self.left_out += 1
            return None
        return JudgedEntry(path, target, name, False, is_dir, item.is_file(follow_symlinks=False),
                           item.stat(follow_symlinks=False) if self._stats and fd is not None else None)

    def _linked(self, path: str, name: str, clear: bool) -> Optional[JudgedEntry]:
        unwanted = self._not_wanted(name)
        if unwanted and self._skip(name):
            return None                             # neither a folder nor a file of that name
        # Judged before its kind matters, and counted by its own name alone: what is behind a
        # refused link, a folder, a file or nothing, is not this caller's to know.
        try:
            if links_without_end(path):
                raise PathEscape(f"{path} leads nowhere")
            os.stat(path)
            entry = self._entry(path, name, True, clear)
        except (OSError, ValueError):               # PathEscape is a ValueError
            self.left_out += not unwanted
            return None
        return None if (self._skip(name) if entry.is_dir else unwanted) else entry

    def _not_wanted(self, name: str) -> bool:
        return self._wanted is not None and not self._wanted(name)

    def start(self) -> JudgedEntry:
        """The folder or file the walk is about, judged; `PathEscape` with the refusal. Neither
        a folder nor a file when there is nothing."""
        return self._entry(self.root, os.path.basename(self.root), os.path.islink(self.root))

    def __iter__(self):
        self.left_out = 0
        self._clear_folders = {}
        start = self.start()
        if not start.is_dir:
            if start.is_file and not self._not_wanted(start.name):
                yield os.path.dirname(self.root), [], [start]
            return
        todo = [(start.path, start.real, False)]
        while todo:
            here, real, clear = todo.pop()
            clear = clear or self._is_clear(real)
            try:
                dirs, files = self._list(here, real, clear)
            except PathEscape:                      # swapped for a link since it was judged
                self.left_out += 1
                continue
            except OSError as e:
                if self._onerror is not None:
                    self._onerror(e)
                continue
            yield here, dirs, files
            todo.extend((d.path, d.real, clear) for d in reversed(dirs) if not d.is_link)

    def tree(self, *, links: bool = False) -> list:
        """The whole walk as ``(relative POSIX path, JudgedEntry)`` in a stable order, a folder
        before what lies in it: for a copy of the folder. Links are left out like
        `walk_without_links` leaves them out, unless ``links``."""
        out = []
        for here, dirs, files in self:
            # A start that is a file is listed under the folder above it.
            above = here == os.path.dirname(self.root) and here != self.root
            below = () if above else Path(here).relative_to(self.root).parts
            out += [("/".join((*below, e.name)), e) for e in dirs + files if links or not e.is_link]
        return sorted(out, key=lambda pair: pair[0].split("/"))


def _open_in_folder(parent: str, name: str, flags: int, raw: str,
                    expected: Optional[str] = None, dir_fd: Optional[int] = None,
                    protected=_protected, perm: int = 0o666) -> int:
    import errno
    try:
        # With the caller's handle the folder is reopened through it ("."), never by its path:
        # the same folder, whatever is at its name now, compared like any other.
        dfd, real_dir = (open_folder(parent, expect_folder=expected) if dir_fd is None
                         else open_folder(".", dir_fd=dir_fd, expect_folder=expected,
                                          path_hint=parent))
    except NotADirectoryError:
        raise WriteRefused(f"refusing to write {raw}: {parent} is not a folder") from None
    except PathEscape as e:
        raise WriteRefused(f"refusing to write {raw}: {e}") from None
    try:
        real = os.path.join(real_dir, name)
        what = protected(real)
        if what:
            raise WriteRefused(f"refusing to write {raw}: it lands in {what} ({real}); "
                               "choose another folder")
        try:
            return os.open(name, flags, perm, dir_fd=dfd)
        except OSError as e:
            if e.errno in (errno.ELOOP, errno.EMLINK):  # EMLINK: FreeBSD's O_NOFOLLOW
                raise WriteRefused(f"refusing to write {raw}: it is a link") from None
            if e.errno == errno.ENXIO:
                raise WriteRefused(f"refusing to write {raw}: it is not a regular file") from None
            raise
    finally:
        os.close(dfd)


def discard_written(path, fileobj) -> bool:
    """Remove the file ``fileobj`` (from `open_for_write`) holds at ``path`` after a write
    into it failed, so no partial file stays behind. Call it before closing ``fileobj``.

    Only ever the open file itself: the entry at ``path`` is removed when it is the same
    file (device and inode) as ``fileobj``, so a folder swapped for a link meanwhile can
    never cost another folder its file of the same name. The look and the removal are made
    relative to one folder handle, so nothing is swapped in between them. True if it was
    removed. NAMED BOUNDARY, Windows (no folder handles): the look and the removal are two
    calls by path, and ``fileobj`` is closed between them, because Windows refuses to
    remove a file that is still open (Python's ``open`` does not share delete access);
    closing it again afterwards is harmless. Never raises."""
    try:
        raw = os.path.abspath(os.fspath(path))
        parent, name = os.path.split(raw)
        mine = os.fstat(fileobj.fileno())
        if not _DIR_FD:
            if os.path.samestat(os.lstat(raw), mine):
                fileobj.close()
                os.unlink(raw)
                return True
            return False
        dfd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0))
        try:
            if not os.path.samestat(os.stat(name, dir_fd=dfd, follow_symlinks=False), mine):
                return False
            os.unlink(name, dir_fd=dfd)
            return True
        finally:
            os.close(dfd)
    except (OSError, ValueError):
        return False


def _open_without_dir_fd(raw: str, flags: int, expected: Optional[str] = None,
                         protected=_protected, perm: int = 0o666) -> int:
    """The Windows branch (see the named boundary in `open_for_write`)."""
    if os.path.islink(raw):
        raise WriteRefused(f"refusing to write {raw}: it is a link")
    if expected is not None:
        before = os.path.normcase(os.path.realpath(os.path.dirname(raw)))
        if before != expected:
            raise _folder_moved(raw, before, expected)
    # Created by THIS call or not: only a file this call created may be removed again below.
    try:
        fd, created = os.open(raw, flags | os.O_EXCL, perm), True
    except FileExistsError:
        if flags & os.O_EXCL:
            raise
        fd, created = os.open(raw, flags & ~os.O_CREAT, perm), False
    real = os.path.realpath(raw)
    moved = (expected is not None
             and os.path.normcase(os.path.dirname(real)) != expected)
    if os.path.islink(raw) or protected(real) or moved:
        try:
            if created and os.path.samestat(os.fstat(fd), os.stat(real)):
                os.close(fd)
                fd = -1
                os.unlink(real)
        except OSError:
            pass
        finally:
            if fd >= 0:
                os.close(fd)
        raise WriteRefused(f"refusing to write {raw}: it lands in VAF's own data or code, the folder "
                           "set as VAF's web interface or the home directory's configuration, "
                           "or is a link; choose another folder")
    return fd
