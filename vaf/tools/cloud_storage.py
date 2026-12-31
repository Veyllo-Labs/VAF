# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Cloud Storage agent tool — allows the VAF agent to save/list/retrieve files
from the user's connected cloud storage.
"""

import logging
import os
import shutil
import stat
from pathlib import Path
from typing import Any, Dict, Optional

from vaf.core.config import Config
from vaf.core.outgoing_file import OutgoingFile
from vaf.core.path_jail import (PathEscape, WriteRefused, contained_path, describe_error,
                                safe_entry_name)
from vaf.core.platform import Platform
from vaf.core.work_folder import in_work_folder
from vaf.tools.base import BaseTool
from vaf.tools.filesystem import is_missing, user_jail, walk_allowed

logger = logging.getLogger("vaf.tools.cloud_storage")

TOOL_NAME = "cloud_storage"
TOOL_DESCRIPTION = (
    "Cloud storage for Google Drive, OneDrive. PREFER 'search_all' to search ALL connected clouds at once (like the UI). "
    "search_all: Find files across every cloud in one call. search: Single provider. browse: List folder. read/download: Use file_id (+ provider or account_id from results). "
    "show_in_viewer: Open a cloud file (e.g. PDF) in the Document Viewer (Anhänge). save/list/retrieve: VAF Sync. status: connection. "
    "Accounts may have labels (e.g. 'Privat', 'Arbeit'); search_all returns them."
)

TOOL_PARAMETERS = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "enum": ["save", "list", "retrieve", "status", "browse", "download", "read", "search", "search_all", "show_in_viewer"],
            "description": "Action. search_all: Search all clouds at once. search: Single provider. show_in_viewer: Open PDF/doc in Document Viewer (Anhänge). read/download: Use file_id.",
        },
        "provider": {
            "type": "string",
            "description": "Cloud provider: google_drive, onedrive, dropbox, nextcloud, icloud. For read/download: use when multiple accounts; omit for first. Ignored for search_all.",
        },
        "account_id": {
            "type": "string",
            "description": "For read/download: use when multiple accounts for same provider (from search_all results).",
        },
        "query": {
            "type": "string",
            "description": "For 'search': filename or pattern (e.g. 'report', 'Bewilligung'). Searches entire cloud at once.",
        },
        "mime_type": {
            "type": "string",
            "description": "For 'search': optional filter, e.g. 'application/pdf' for PDFs only.",
        },
        "file_id": {
            "type": "string",
            "description": "For 'download', 'read', 'show_in_viewer': cloud file ID (from search or search_all).",
        },
        "folder_id": {
            "type": "string",
            "description": "For 'browse': folder ID to list (use 'root' for Drive root). Omit for root.",
        },
        "file_path": {
            "type": "string",
            "description": "For 'save': local file path to upload. For 'retrieve': remote filename in sync folder.",
        },
        "remote_path": {
            "type": "string",
            "description": "Destination path within VAF Sync folder (e.g., 'reports/analysis.pdf'). Defaults to file name.",
        },
    },
    "required": ["action"],
}


def _caller(kwargs: dict) -> tuple:
    """Who is calling, from the DECLARATION rather than from process-global state.

    This replaced a read of `VAF_USERNAME`, an environment variable that is SET NOWHERE in
    the repository - the only occurrence was the read itself. So the fallback was not the
    exceptional case, it was the only one: every call resolved to the machine owner's name,
    for every user, on every lane. `_get_cloud_accounts` branches on exactly that name, so
    its per-user arm (`cloud_config_by_user`) could not be reached at all, and a tenant got
    the OWNER's connected accounts - and, through them, the owner's cloud credentials.

    `resolve_caller_username` rather than the raw kwarg because a direct `.run()` caller -
    the coder, the workflow engine's legacy arm, an automation - passes no identity at all,
    and "no name" must not silently mean "the owner" for anyone carrying a foreign scope.
    Asking the shared rule keeps that one decision in one place instead of two.
    """
    from vaf.core.config import resolve_caller_username

    scope = kwargs.get("user_scope_id")
    return resolve_caller_username(kwargs.get("username"), scope), scope, kwargs.get("user_role")


def _get_sync_dir(username: str, account_id: str) -> Path:
    """Local sync dir must match cloud_routes._local_sync_dir (uses account_id, not provider)."""
    base = Platform.data_dir() / "users" / username / "cloud_sync" / account_id
    base.mkdir(parents=True, exist_ok=True)
    return base


def _download_dir(user_scope_id: Optional[str]) -> Path:
    """Where a cloud download lands, for THIS caller.

    Both download actions wrote to `Platform.downloads_dir()`, which is `Path.home()/
    'Downloads'` - process global, no name and no scope. Every tenant's download therefore
    landed in the machine OWNER's home, and that directory is one of the four roots
    `GET /api/file` serves, so the file became readable through the API as well as written
    to the wrong home. Frozen as a receipt in cloud step A because the scope had not
    arrived yet; it has now, so the receipt is redeemed rather than re-parked.

    The owner keeps `~/Downloads` unchanged - it is their machine, and their scope collapses
    to "no identity" in the credential key builder for the same reason. A tenant gets a
    Downloads folder inside their OWN project root, the tree `/api/file` already isolates
    per user, so delivery and isolation agree instead of contradicting each other.

    ONE helper for both actions on purpose: two hand-written copies of this decision is the
    shape CLAUDE.md Rule 0b warns about, and it is exactly how `_action_save` came to be
    guarded while `_action_retrieve` was not.

    The tenant's folder is `get_user_downloads_dir`, which raises `PathEscape` when it or
    the tenant's root is a link (or Downloads is no folder): the tenant can write their own
    root, and a download written through such a link lands in someone else's files. The
    owner's `~/Downloads` is not checked: it is their own home, where a linked Downloads
    folder is an ordinary setup.
    """
    from vaf.core.session import get_user_downloads_dir

    scope = _tenant_scope(user_scope_id)
    if scope:
        dest = get_user_downloads_dir(scope)
        if dest is not None:
            return dest
    return Platform.downloads_dir()


def _downloads_still_own(user_scope_id: Optional[str]) -> bool:
    """After a refused write: False when the Downloads folder is no longer an ordinary one
    (swapped for a link meanwhile), so the answer can say that instead of naming paths."""
    try:
        _download_dir(user_scope_id)
        return True
    except PathEscape:
        return False


def _tenant_scope(user_scope_id: Optional[str]) -> str:
    """The caller's scope when it is not the owner's, else "": whose Downloads lies in a
    project root the account itself can write."""
    from vaf.core.config import get_local_admin_scope_id
    scope = str(user_scope_id or "").strip()
    return scope if scope and scope != get_local_admin_scope_id() else ""


_DOWNLOADS_NOT_OWN = (
    "Refused: the Downloads folder in your files is not an ordinary folder (it is a link or "
    "a file), so nothing was saved. Replace it with an ordinary folder named Downloads, then "
    "try again.")


def _get_cloud_accounts(username: str) -> list:
    """Return list of connected cloud accounts (dict with provider, account_id, label, etc.)."""
    admin_user = Config.get("local_admin_username", "admin")
    if username == admin_user:
        cloud_config = Config.get("cloud_config") or {}
        accounts = cloud_config.get("accounts", [])
    else:
        by_user = Config.get("cloud_config_by_user") or {}
        user_cfg = by_user.get(username, {})
        accounts = user_cfg.get("accounts", [])
    return [a for a in accounts if a.get("sync_enabled", True) and a.get("provider") and a.get("account_id")]


def _get_first_connected_account(username: str) -> Optional[tuple[str, str]]:
    """Return (provider, account_id) for the first connected account, or None."""
    accounts = _get_cloud_accounts(username)
    for acct in accounts:
        return (acct["provider"], acct["account_id"])
    return None


from vaf.cloud.base import create_cloud_provider


def run_cloud_storage(action: str, provider: Optional[str] = None,
                      folder_id: Optional[str] = None, file_path: Optional[str] = None,
                      remote_path: Optional[str] = None, file_id: Optional[str] = None,
                      query: Optional[str] = None, mime_type: Optional[str] = None,
                      **kwargs: Any) -> str:
    """Execute the cloud_storage tool action."""
    username, user_scope_id, user_role = _caller(kwargs)
    first = _get_first_connected_account(username)
    if not first and action not in ("search_all", "status"):
        return "No cloud storage connected. Go to Settings → Connections to connect a cloud provider."
    default_provider, default_account_id = first or ("", "")

    account_id_param = kwargs.get("account_id")
    if account_id_param:
        acct = _get_account_by_id(username, account_id_param)
        if not acct:
            return f"Account {account_id_param} not found. Use 'status' or 'search_all' to see accounts."
        account_id = acct["account_id"]
        effective_provider = acct["provider"]
    elif provider:
        acct = _get_account_by_provider(username, provider)
        if not acct:
            return f"No {provider} account connected. Use 'status' to see connected providers."
        account_id = acct["account_id"]
        effective_provider = provider
    else:
        account_id = default_account_id
        effective_provider = default_provider

    file_id = file_id or kwargs.get("file_id")
    if action == "search_all":
        return _action_search_all(username, query or kwargs.get("query"), kwargs.get("mime_type") or mime_type, user_scope_id=user_scope_id)
    if action == "show_in_viewer":
        return _action_show_in_viewer(username, account_id, effective_provider, file_id, user_scope_id=user_scope_id)
    if action == "save":
        return _action_save(username, account_id, effective_provider, file_path, remote_path,
                            user_scope_id=user_scope_id, user_role=user_role)
    elif action == "list":
        return _action_list(username, account_id, effective_provider, user_scope_id=user_scope_id)
    elif action == "retrieve":
        return _action_retrieve(username, account_id, file_path, user_scope_id=user_scope_id)
    elif action == "status":
        return _action_status(username, effective_provider, user_scope_id=user_scope_id)
    elif action == "browse":
        return _action_browse(username, account_id, effective_provider, folder_id or "root", user_scope_id=user_scope_id)
    elif action == "download":
        return _action_download(username, account_id, effective_provider, file_id, user_scope_id=user_scope_id)
    elif action == "read":
        return _action_read(username, account_id, effective_provider, file_id, user_scope_id=user_scope_id)
    elif action == "search":
        return _action_search(username, account_id, effective_provider, query or kwargs.get("query"), mime_type or kwargs.get("mime_type"), user_scope_id=user_scope_id)
    else:
        return f"Unknown action: {action}. Use: search_all, search, browse, download, read, show_in_viewer, save, list, retrieve, status."


def _get_account_by_provider(username: str, provider: str) -> Optional[dict]:
    """Return first account matching provider."""
    for acct in _get_cloud_accounts(username):
        if acct.get("provider") == provider:
            return acct
    return None


def _get_account_by_id(username: str, account_id: str) -> Optional[dict]:
    """Return account by account_id."""
    for acct in _get_cloud_accounts(username):
        if acct.get("account_id") == account_id:
            return acct
    return None


def _action_save(username: str, account_id: str, provider: str, file_path: Optional[str],
                 remote_path: Optional[str], user_scope_id: Optional[str] = None,
                 user_role: Optional[str] = None) -> str:
    """Copy a local file into the sync directory for upload on next sync cycle.

    THE ONE PLACE A MODEL-CHOSEN LOCAL PATH ENTERS THIS TOOL. The copy is uploaded and lands
    under `Platform.data_dir()`, so the source is judged and opened as one file
    (`walk_allowed`) and the copy is made from the open file. It keeps the permissions
    and the modification time, which the sync compares.

    THE JAIL IS HELD NARROW, DELIBERATELY, and the measurement says why. `file_access` on
    the class would wrap the whole of `run()` - but `read` and `show_in_viewer` download a
    cloud file into a TEMPORARY file and hand it to `LibrarianTool._read_file`, which asks
    `is_safe_path` itself. Measured: inside a tenant jail a path in the system temp
    directory is refused, so a class-wide declaration would break those two actions on the
    tool's OWN scratch file, which no tenant boundary has any business containing. The
    boundary belongs where untrusted input arrives, not around everything the tool touches.

    Access is decided BEFORE existence, so the refusal cannot be read as an oracle for
    which files are there.
    """
    if not file_path:
        return "file_path is required for 'save' action."

    try:
        with user_jail(user_scope_id, user_role, mode="read"):
            entry = walk_allowed(in_work_folder(file_path)).start()
        source = OutgoingFile.judged(entry)
    except PathEscape as e:
        return f"Access denied: {e}"
    except OSError as e:
        return f"Failed to save file: {describe_error(e)}"
    if source is None:
        return f"{'File not found' if is_missing(entry) else 'Not a file'}: {file_path}"
    from vaf.cloud.sync_engine import sync_settings
    limit = sync_settings()[0]
    with source:
        # The sync skips a larger file, so it would lie in the folder and never be uploaded.
        if source.size > limit:
            return (f"Nothing was saved: {source.name} is larger than {limit // 1024 // 1024} MB, "
                    "the most the cloud sync uploads. Send a link instead, or an admin can raise "
                    "cloud_sync_max_file_size_mb.")
        return _save_into_sync_folder(source, Path(entry.real).name, remote_path,
                                      _get_sync_dir(username, account_id))


def _save_into_sync_folder(source: OutgoingFile, own_name: str, remote_path: Optional[str],
                           sync_dir: Path) -> str:
    """The open file as ``remote_path`` (a folder there takes it under ``own_name``), with its
    permissions and its modification time. Readable by this user only until it is complete."""
    # The model names the destination too. Held inside the sync folder, like `retrieve`.
    dest_name = remote_path or own_name
    try:
        dest = contained_path(sync_dir, dest_name)
        if dest.is_dir():
            dest = contained_path(dest, own_name)
    except PathEscape:
        return "Access denied: 'remote_path' is a name inside the sync folder, not a path."
    dest.parent.mkdir(parents=True, exist_ok=True)

    try:
        fh = source.from_start()
        original = os.fstat(fh.fileno())

        def like_the_source(target):
            os.utime(target, ns=(original.st_atime_ns, original.st_mtime_ns))
            os.chmod(target, stat.S_IMODE(original.st_mode))

        # Opened without emptying it: a second name of the source is the source itself. And
        # without waiting: a pipe there has nobody who reads.
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | getattr(os, "O_BINARY", 0)
                     | getattr(os, "O_NONBLOCK", 0), 0o600)
        by_handle = {os.chmod, os.utime} <= os.supports_fd
        with os.fdopen(fd, "wb") as copy:
            there = os.fstat(fd)
            if not stat.S_ISREG(there.st_mode):
                return f"Failed to save file: {dest_name} in the cloud sync folder is not a file."
            if os.path.samestat(original, there):
                return f"Nothing was saved: {dest_name} in the cloud sync folder already is this file."
            os.chmod(fd if by_handle else dest, 0o600)
            copy.truncate()
            shutil.copyfileobj(fh, copy)
            copy.flush()                            # a later write would set the time again
            if by_handle:
                like_the_source(fd)
        if not by_handle:
            like_the_source(dest)
        return f"File saved to cloud sync folder: {dest_name}. It will be uploaded on the next sync cycle."
    except Exception as e:
        logger.error("[CloudStorage] Save failed: %s", e)
        return f"Failed to save file: {e}"


def _action_browse(username: str, account_id: str, provider: str, folder_id: str, user_scope_id: Optional[str] = None) -> str:
    """Browse cloud contents at a folder (cloud-only, no local storage)."""
    try:
        prov = create_cloud_provider(provider, username, account_id, user_scope_id=user_scope_id)
        if not prov.authenticate():
            return f"Authentication failed for {provider}. Reconnect the account in Settings."
        items = prov.list_folder_by_id(folder_id, "/")
    except NotImplementedError:
        return f"{provider} does not support cloud browsing yet. Use 'list' for synced files."
    except ValueError as e:
        return str(e)
    except Exception as e:
        logger.error("[CloudStorage] Browse failed: %s", e)
        return f"Browse failed: {e}"

    folders = [f for f in items if f.is_folder]
    files = [f for f in items if not f.is_folder]
    lines = []

    def _fmt_size(b: int) -> str:
        if b < 1024:
            return f"{b} B"
        if b < 1024 * 1024:
            return f"{b / 1024:.1f} KB"
        return f"{b / (1024 * 1024):.1f} MB"

    if folders:
        lines.append("Folders (use browse with folder_id=<id> to enter):")
        for f in sorted(folders, key=lambda x: x.name.lower()):
            lines.append(f"  [F] {f.name}  (id={f.file_id})")
    if files:
        lines.append("Files:")
        for f in sorted(files, key=lambda x: x.name.lower()):
            lines.append(f"  [ ] {f.name}  ({_fmt_size(f.size)})")

    if not lines:
        return f"Folder is empty."
    return "\n".join(lines)


def _action_list(username: str, account_id: str, provider: str, user_scope_id: Optional[str] = None) -> str:
    """List files in the local sync directory."""
    sync_dir = _get_sync_dir(username, account_id)
    files = []
    try:
        for p in sorted(sync_dir.rglob("*")):
            if p.is_file() and not p.name.startswith("."):
                rel = p.relative_to(sync_dir)
                size_kb = p.stat().st_size / 1024
                files.append(f"  {rel} ({size_kb:.1f} KB)")
    except Exception as e:
        return f"Error listing files: {e}"

    if not files:
        return f"No files in {provider} sync folder."

    return f"Files in {provider} sync folder ({len(files)}):\n" + "\n".join(files)


def _action_search_all(username: str, query: Optional[str], mime_type: Optional[str] = None, user_scope_id: Optional[str] = None) -> str:
    """Search all connected clouds at once (like the UI). Returns combined results with provider/label."""
    if not query or not str(query).strip():
        return "query is required for 'search_all' (e.g. 'report.pdf', 'Bewilligung')."

    accounts = _get_cloud_accounts(username)
    if not accounts:
        return "No cloud storage connected. Go to Settings → Connections to connect a cloud provider."

    def _fmt_size(b: int) -> str:
        if b < 1024:
            return f"{b} B"
        if b < 1024 * 1024:
            return f"{b / 1024:.1f} KB"
        return f"{b / (1024 * 1024):.1f} MB"

    all_items: list = []  # (account_id, provider, label, file_item)
    for acct in accounts:
        prov_name = acct.get("provider", "")
        acc_id = acct.get("account_id", "")
        label = acct.get("label") or None
        try:
            prov = create_cloud_provider(prov_name, username, acc_id, user_scope_id=user_scope_id)
            if not prov.authenticate():
                continue
            items = prov.search_files(query.strip(), mime_type=mime_type, limit=30)
            for f in items:
                all_items.append((acc_id, prov_name, label, f))
        except (NotImplementedError, Exception) as e:
            logger.debug("search_all skipped %s: %s", prov_name, e)
            continue

    if not all_items:
        return f"No files matching '{query}' found across any cloud."

    lines = []
    for acc_id, prov_name, label, f in all_items[:50]:
        kind = "[F]" if f.is_folder else "[ ]"
        size = _fmt_size(f.size) if not f.is_folder else "Folder"
        label_str = f" label={label}" if label else ""
        lines.append(f"  {kind} {f.name}  id={f.file_id}  provider={prov_name} account_id={acc_id}{label_str}  ({size})")
    if len(all_items) > 50:
        lines.append(f"  ... and {len(all_items) - 50} more. Refine query to narrow results.")
    return (
        f"Found {len(all_items)} item(s) across all clouds matching '{query}':\n"
        + "\n".join(lines)
        + "\n\nUse read(file_id=..., provider=... or account_id=...) or show_in_viewer(file_id=..., provider=... or account_id=...) with id and provider/account_id from above."
    )


def _action_search(username: str, account_id: str, provider: str, query: Optional[str], mime_type: Optional[str] = None, user_scope_id: Optional[str] = None) -> str:
    """Search entire cloud by filename. Returns matching files with file_id for read/download."""
    if not query or not str(query).strip():
        return "query is required for 'search' action (e.g. 'report.pdf', 'Bewilligung', '*.pdf')."

    try:
        prov = create_cloud_provider(provider, username, account_id, user_scope_id=user_scope_id)
        if not prov.authenticate():
            return f"Authentication failed for {provider}. Reconnect the account in Settings."
        items = prov.search_files(query.strip(), mime_type=mime_type, limit=50)
    except NotImplementedError:
        return f"{provider} does not support cloud search. Use browse with folder_id to navigate."
    except Exception as e:
        logger.error("[CloudStorage] Search failed: %s", e)
        return f"Search failed: {e}"

    if not items:
        return f"No files matching '{query}' found in cloud."

    def _fmt_size(b: int) -> str:
        if b < 1024:
            return f"{b} B"
        if b < 1024 * 1024:
            return f"{b / 1024:.1f} KB"
        return f"{b / (1024 * 1024):.1f} MB"

    lines = []
    for f in items[:30]:
        kind = "[F]" if f.is_folder else "[ ]"
        size = _fmt_size(f.size) if not f.is_folder else "Folder"
        lines.append(f"  {kind} {f.name}  id={f.file_id}  ({size})")
    if len(items) > 30:
        lines.append(f"  ... and {len(items) - 30} more. Refine query to narrow results.")
    return f"Found {len(items)} item(s) matching '{query}':\n" + "\n".join(lines) + "\n\nUse read(file_id=...) or download(file_id=...) with the id above."


def _action_download(username: str, account_id: str, provider: str, file_id: Optional[str], user_scope_id: Optional[str] = None) -> str:
    """Download a file from cloud by file_id to user's Downloads folder."""
    if not file_id:
        return "file_id is required for 'download' action. Get it from browse (e.g. id=xxx)."

    try:
        prov = create_cloud_provider(provider, username, account_id, user_scope_id=user_scope_id)
        if not prov.authenticate():
            return f"Authentication failed for {provider}. Reconnect the account in Settings."

        meta = prov.get_file_metadata(file_id)
        if not meta:
            return f"File not found: {file_id}"
        if meta.is_folder:
            return "Cannot download a folder. Use browse to list folder contents."

        try:
            downloads = _download_dir(user_scope_id)
        except PathEscape:
            return _DOWNLOADS_NOT_OWN + " Use read(file_id=...) to see the content meanwhile."
        # The name is the remote file's, chosen by whoever owns or shared it: Drive allows a
        # "/" in a name, so `downloads / meta.name` walked out of Downloads ("../" or a
        # leading "/") into any folder, VAF's own data included.
        # contained_path answers with the RESOLVED path, so it is the check only: the write
        # goes to the name itself, where open_for_write refuses a link instead of following it.
        try:
            name = safe_entry_name(meta.name)
        except PathEscape:
            return (f"Refused: the cloud file's name {meta.name!r} is not a plain file name, so "
                    "it was not saved. Use read(file_id=...) to see its content.")
        try:
            contained_path(downloads, name)
        except PathEscape:
            return (f"Refused: {downloads / name} points outside the Downloads folder; nothing "
                    "was saved. Remove that entry or use read(file_id=...) for the content.")
        dest = downloads / name
        # The provider fetches into a private folder; the one write into Downloads is the
        # copy below.
        import tempfile
        staging = Path(tempfile.mkdtemp(prefix="vaf_cloud_"))
        try:
            fetched = staging / "download"
            prov.download_file(file_id, fetched)
            # Asked again after the fetch, whose length the file's owner decides: a folder
            # swapped for a link meanwhile is refused here, and one swapped after this answer
            # by the open itself (expect_folder).
            try:
                downloads = _download_dir(user_scope_id)
            except PathEscape:
                return _DOWNLOADS_NOT_OWN + " Use read(file_id=...) to see the content meanwhile."
            dest = downloads / name
            try:
                _copy_into(fetched, dest,
                           expect_folder=downloads if _tenant_scope(user_scope_id) else None)
            except WriteRefused as e:
                # The destination is fixed to Downloads, so the write refusal's own hint
                # ("choose another folder") names nothing the model can do here.
                logger.warning("[CloudStorage] Download refused: %s", e)
                if not _downloads_still_own(user_scope_id):
                    return _DOWNLOADS_NOT_OWN + " Use read(file_id=...) to see the content meanwhile."
                return (f"Download failed: {dest} is not a plain file VAF may write (a link, "
                        "for example), so nothing was saved. Remove or rename that entry in "
                        "Downloads, or use read(file_id=...) to see the content.")
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        return f"Downloaded '{meta.name}' to {dest}"
    except NotImplementedError:
        return f"{provider} does not support download by file_id."
    except Exception as e:
        logger.error("[CloudStorage] Download failed: %s", e)
        return f"Download failed: {e}"


def _action_read(username: str, account_id: str, provider: str, file_id: Optional[str], user_scope_id: Optional[str] = None) -> str:
    """Download to temp, extract text with Librarian, return content, then delete temp (no local copy)."""
    if not file_id:
        return "file_id is required for 'read' action. Get it from browse (e.g. id=xxx)."

    import tempfile

    try:
        prov = create_cloud_provider(provider, username, account_id, user_scope_id=user_scope_id)
        if not prov.authenticate():
            return f"Authentication failed for {provider}. Reconnect the account in Settings."

        meta = prov.get_file_metadata(file_id)
        if not meta:
            return f"File not found: {file_id}"
        if meta.is_folder:
            return "Cannot read a folder. Use browse to list folder contents."

        suffix = Path(meta.name).suffix or ".bin"
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp_path = Path(tmp.name)
        try:
            prov.download_file(file_id, tmp_path)
            from vaf.tools.librarian import LibrarianTool
            librarian = LibrarianTool()
            content = librarian._read_file(tmp_path, enable_chunking=True,
                                           queue_key=user_scope_id)
            if not content or not content.strip():
                return f"Could not extract text from '{meta.name}'. File may be binary or empty."
            return f"### Content of {meta.name}\n\n{content}"
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
    except NotImplementedError:
        return f"{provider} does not support read by file_id."
    except Exception as e:
        logger.error("[CloudStorage] Read failed: %s", e)
        return f"Read failed: {e}"


def _copy_into(source: Path, dest: Path, *, expect_folder: Optional[Path] = None) -> None:
    """Copy ``source`` to ``dest`` through `open_for_write`: never through a link at the
    name and never into VAF's own data. A tenant's Downloads folder lies in their project
    root, which a sandbox environment of theirs can mount and plant a link in; shutil.copy2
    followed it. ``expect_folder`` (the folder's real path from `get_user_downloads_dir`)
    makes the open refuse a folder swapped for a link after that answer."""
    from vaf.core.path_jail import open_for_write
    if expect_folder is None:
        dest.parent.mkdir(parents=True, exist_ok=True)
    with open(source, "rb") as src, \
            open_for_write(dest, "wb", expect_folder=expect_folder) as out:
        shutil.copyfileobj(src, out)


def _action_retrieve(username: str, account_id: str, file_path: Optional[str], user_scope_id: Optional[str] = None) -> str:
    """Download a file from cloud to the user's Downloads folder."""
    if not file_path:
        return "file_path is required for 'retrieve' action (the remote filename to download)."

    sync_dir = _get_sync_dir(username, account_id)
    # THE SECOND UNTRUSTED DOOR, and the sharper of the two. `file_path` is documented as
    # "the remote filename in the sync folder", but pathlib SWALLOWS the base when the right
    # operand is absolute - `sync_dir / "/etc/shadow"` is `/etc/shadow` - and `../` walks
    # out. The copy then lands in the Downloads folder, which `GET /api/file` serves, so
    # this was a read-anything primitive with delivery attached. Exactly the class closed in
    # `document_writer`; guarding only `save` and calling the module contained would have
    # been the same half-measure one function higher.
    source = (sync_dir / file_path).resolve()
    if not source.is_relative_to(sync_dir.resolve()):
        return ("Access denied: 'file_path' is a name inside the sync folder, not a path. "
                "Use 'list' to see available files.")
    if not source.exists():
        return f"File not found in sync folder: {file_path}. Use 'list' to see available files."

    try:
        downloads = _download_dir(user_scope_id)
    except PathEscape:
        return _DOWNLOADS_NOT_OWN
    dest = downloads / source.name
    try:
        _copy_into(source, dest,
                   expect_folder=downloads if _tenant_scope(user_scope_id) else None)
        return f"File downloaded to: {dest}"
    except WriteRefused as e:
        if not _downloads_still_own(user_scope_id):
            return _DOWNLOADS_NOT_OWN
        return f"Failed to retrieve file: {e}"
    except Exception as e:
        return f"Failed to retrieve file: {e}"


def _action_show_in_viewer(username: str, account_id: str, provider: str, file_id: Optional[str], user_scope_id: Optional[str] = None) -> str:
    """Download a cloud file and open it in the Document Viewer (Anhänge) so the user can see the PDF/doc."""
    if not file_id:
        return "file_id is required for 'show_in_viewer'. Get it from search or search_all."

    import tempfile

    try:
        prov = create_cloud_provider(provider, username, account_id, user_scope_id=user_scope_id)
        if not prov.authenticate():
            return f"Authentication failed for {provider}. Reconnect the account in Settings."
        meta = prov.get_file_metadata(file_id)
        if not meta:
            return f"File not found: {file_id}"
        if meta.is_folder:
            return "Cannot open a folder in the viewer. Use a file (PDF, DOCX, etc.)."

        from vaf.core.session import MAX_ATTACHMENT_BYTES
        too_large = (f"'{meta.name}' is over {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB, too large "
                     "for the Document Viewer. Use 'download' to save it instead.")
        if (meta.size or 0) > MAX_ATTACHMENT_BYTES:
            return too_large

        suffix = Path(meta.name).suffix or ".bin"
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp_path = Path(tmp.name)
        try:
            prov.download_file(file_id, tmp_path)
            # What the cloud says about the size can be missing or wrong.
            if tmp_path.stat().st_size > MAX_ATTACHMENT_BYTES:
                return too_large
            raw = tmp_path.read_bytes()
            # As for an upload: before a reader opens it and before it is saved.
            from vaf.core.threat_db import refuse_known_bad
            if refuse_known_bad(raw, filename=meta.name, origin="cloud", username=username):
                return (f"'{meta.name}' was not opened: it is on the list of files known to be "
                        "dangerous. Nothing was saved.")
            content = ""
            try:
                from vaf.tools.librarian import LibrarianTool
                librarian = LibrarianTool()
                content = librarian._read_file(tmp_path, enable_chunking=True,
                                               queue_key=user_scope_id) or ""
            except Exception:
                pass
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

        if not content and not raw:
            return f"Could not read file {meta.name}."

        import base64
        import mimetypes
        mime_type = meta.mime_type or mimetypes.guess_type(meta.name)[0] or "application/octet-stream"
        from vaf.core.attachment_list import as_stored, document_id, with_ids
        new_doc = {
            "id": document_id(f"cloud:{provider}:{account_id}:{file_id}"),
            "name": meta.name,
            "content": content,
            "data": base64.b64encode(raw).decode("ascii"),
            "mimeType": mime_type,
        }
        # The `path` of an entry stored before this file was saved with the chat, and of one
        # that could not be saved: not a path, and an interface shows the text then.
        label = f"Cloud ({provider}): {meta.name}"

        try:
            from vaf.core.agent_events import publish
            from vaf.core.subagent_ipc import get_current_session_id
            from vaf.core.session import (SessionManager, attachments_on_disk, discard_attachments,
                                          save_chat_attachment)
        except ImportError as e:
            return f"Error: Could not load dependencies: {e}"

        session_id = get_current_session_id()
        if not session_id:
            return "Error: Document Viewer is only available in the Web UI with an active chat session."

        written = []
        try:
            session_mgr = SessionManager()
            # A chat with no file yet is created owned by the tool's account (see
            # document_viewer), never as the machine owner's.
            session = session_mgr.load_or_new(session_id, user_scope_id=user_scope_id,
                                              name=f"Session {session_id}")
            if not getattr(session, "runtime_state", None):
                session.runtime_state = {}
            sidebar = with_ids(session.runtime_state.get("sidebar_documents"))
            # The label names only the provider and the file's name, so it decides only for an
            # entry stored before documents had ids. `with_ids` made its `old-` id of that
            # label, so the id still tells it once its bytes are saved and `path` is a file.
            old = with_ids([{"name": meta.name, "path": label}])[0]["id"]
            if any(d["id"] in (new_doc["id"], old) or (d["id"].startswith("old-")
                                                       and d.get("path") == label)
                   for d in sidebar):
                return f'Document "{meta.name}" is already open in the Document Viewer (Anhänge).'
            others, written = attachments_on_disk(sidebar, session_id, user_scope_id)
            saved = None
            try:
                saved = save_chat_attachment(raw, Path(meta.name).stem, suffix, session_id,
                                             user_scope_id)
            except (PathEscape, OSError) as e:
                logger.warning("[CloudStorage] the shown file was not saved: %s", e)
            written += [saved] if saved else []
            new_doc["path"] = saved or label
            session.runtime_state["sidebar_documents"] = [*others, as_stored(new_doc)]
            session_mgr.save(session, sync_state=False)
        except Exception as e:
            discard_attachments(written)
            return f"Error: Could not save to session: {e}"

        # The chat's attachment list as stored, the new document with its bytes; the event's
        # copy is masked, the stored one not.
        publish(None, "sidebar_documents_set", {
            "contents": [*map(as_stored, others), new_doc]}, session_id=session_id)

        return f"Document '{meta.name}' has been opened in the Document Viewer (Anhänge). The user can see it in the right panel."
    except NotImplementedError:
        return f"{provider} does not support show_in_viewer."
    except Exception as e:
        logger.error("[CloudStorage] show_in_viewer failed: %s", e)
        return f"Failed to open in viewer: {e}"


def _action_status(username: str, provider: str, user_scope_id: Optional[str] = None) -> str:
    """Return sync status for the provider."""
    admin_user = Config.get("local_admin_username", "admin")
    if username == admin_user:
        cloud_config = Config.get("cloud_config") or {}
        accounts = cloud_config.get("accounts", [])
    else:
        by_user = Config.get("cloud_config_by_user") or {}
        user_cfg = by_user.get(username, {})
        accounts = user_cfg.get("accounts", [])

    for acct in accounts:
        if acct.get("provider") == provider:
            last = acct.get("last_synced_at")
            if last:
                import time
                ago = int(time.time() - last)
                if ago < 60:
                    ago_str = f"{ago}s ago"
                elif ago < 3600:
                    ago_str = f"{ago // 60}m ago"
                else:
                    ago_str = f"{ago // 3600}h ago"
            else:
                ago_str = "never"
            enabled = "enabled" if acct.get("sync_enabled", True) else "disabled"
            disp = acct.get("display_name", acct.get("account_id", "?"))
            label = acct.get("label")
            if label:
                return f"{provider}: {enabled}, last sync: {ago_str}, account: {disp}, label: {label}"
            return f"{provider}: {enabled}, last sync: {ago_str}, account: {disp}"

    return f"No {provider} account connected."


class CloudStorageTool(BaseTool):
    """Tool for browsing and managing connected cloud storage (Google Drive, OneDrive, etc.)."""

    name = TOOL_NAME
    category    = "cloud"
    permission_level = "write"
    side_effect_class = "reversible"
    description = TOOL_DESCRIPTION
    parameters = TOOL_PARAMETERS
    # Scope AND role: the role half is what keeps a SECOND admin - one with the DB role but
    # not the configured local-admin scope - from being treated as a tenant in their own
    # cloud accounts. `file_access` is deliberately NOT declared; the reason is measured and
    # written out in `_action_save`, where the boundary is applied narrowly instead.
    identity_kwargs = ("user_scope_id", "username", "user_role")

    #: The actions that only read: from the cloud, into the reply or the open document viewer.
    _READ_ACTIONS = ("browse", "list", "read", "search", "search_all", "show_in_viewer",
                     "status")

    def agent_request_for(self, args: Dict[str, Any]) -> str:
        """On another agent's request, a call that writes files is refused: ``save`` copies a
        file to a destination the call names, ``download`` and ``retrieve`` write into the
        user's Downloads folder. Read by the action as `run` dispatches it (the exact value, so
        an unknown one is refused too); the read actions stay offered."""
        action = (args or {}).get("action", "browse")
        return self.agent_request if action in self._READ_ACTIONS else "refuse_write"

    def run(self, **kwargs) -> str:
        return run_cloud_storage(
            action=kwargs.get("action", "browse"),
            provider=kwargs.get("provider"),
            folder_id=kwargs.get("folder_id"),
            file_path=kwargs.get("file_path"),
            remote_path=kwargs.get("remote_path"),
            file_id=kwargs.get("file_id"),
            query=kwargs.get("query"),
            mime_type=kwargs.get("mime_type"),
            **{k: v for k, v in kwargs.items() if k not in ("action", "provider", "folder_id", "file_path", "remote_path", "file_id", "query", "mime_type")},
        )
