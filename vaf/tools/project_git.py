# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Project history and rollback — owned by the Coding Agent.

Every coder run ends with a final commit, so each project folder carries a
usable version history. The coder exposes it in two ways:

1. Delegation fast path: the Main Agent calls coding_agent with a task like
   "zeig die History" or "rollback auf <id>" and the coder answers directly
   (deterministic, no agentic loop) — see _detect_history_rollback_intent and
   the fast path in CodingAgentTool.run().
2. Own discretion: inside the agentic loop the coder has project_history and
   project_rollback as local tools (base_dir-wrapped), e.g. to restore a
   known-good state after breaking the project.

These tools are coder_only — the Main Agent never gets them directly; it talks
to the coder instead.

Rollback design: nothing is ever deleted. Uncommitted changes are committed as
a backup first, then the target state is restored via `git revert` as a NEW
commit — so a rollback can itself be rolled back.
"""
import os
import re
import subprocess

from vaf.core.git_runner import project_repo_problem, resolve_commit, run_project_git
from vaf.core.work_folder import in_work_folder
from vaf.tools.base import BaseTool


_HISTORY_INTENT = re.compile(
    r'\b(history|historie|verlauf|versionen|versionshistorie|git[\s-]?log)\b', re.IGNORECASE
)
_ROLLBACK_INTENT = re.compile(
    r'\b(rollback|roll[\s-]?back|zur[üu]cksetzen|zur[üu]ck\s+(?:auf|zu)|wiederherstellen|'
    r'stelle?\s+.{0,40}\s+wieder\s*her|restore\s+(?:the\s+)?(?:version|state|commit))\b',
    re.IGNORECASE,
)
_CREATE_INTENT = re.compile(
    r'\b(erstelle|erstell|schreibe?|baue?|implementiere?|f[üu]ge?|create|build|write|implement|add|generate|generiere?)\b',
    re.IGNORECASE,
)
_COMMIT_REF = re.compile(r'\b[0-9a-f]{7,40}\b')


def _detect_history_rollback_intent(task: str) -> "tuple[str, str]":
    """Classify a coding_agent task as a history/rollback delegation.

    Returns (kind, commit) with kind in {"", "history", "rollback"}.
    Creation verbs always win ("Erstelle eine Seite über die History von Rom"
    runs the normal agentic loop). A rollback request that names a concrete
    commit id matches regardless of task length — the main agent often wraps
    the delegation in long explanatory text, and sending it into the agentic
    loop made a small model plan "check git status" tasks instead of simply
    rolling back. Without a commit id the conservative 200-char limit applies.
    """
    t = (task or "").strip()
    if not t or _CREATE_INTENT.search(t):
        return "", ""
    if _ROLLBACK_INTENT.search(t):
        m = _COMMIT_REF.search(t.lower())
        if m:
            return "rollback", m.group(0)
        if len(t) <= 200:
            return "rollback", ""
        return "", ""
    if len(t) > 200:
        return "", ""
    if _HISTORY_INTENT.search(t):
        return "history", ""
    return "", ""


def commit_project_state(path: str, message: str, *, expect_folder) -> subprocess.CompletedProcess:
    """Commit what is staged in a project folder, as VAF, with the co-author trailer.

    The coder's final commit and the rollback's own commits go through here. With no git
    identity configured on the machine the commit is retried once with a one-off VAF identity
    (`-c` only, the person's git config is never touched). ``expect_folder`` is the real path
    the caller judged for ``path`` (`run_project_git`); required, so a caller cannot forget
    it."""
    # verbatim keeps the two blank lines before the co-author trailer block;
    # the message is fully programmatic, so there is nothing to clean up.
    message = apply_coauthor_trailer(message)
    result = run_project_git(["commit", "--cleanup=verbatim", "-m", message], cwd=path,
                             expect_folder=expect_folder)
    if result.returncode != 0:
        err = (result.stderr or "") + (result.stdout or "")
        if any(s in err for s in ("user.name", "user.email", "identity")):
            result = run_project_git(
                ["-c", "user.name=VAF Coder", "-c", "user.email=coder@vaf.local",
                 "commit", "--cleanup=verbatim", "-m", message],
                cwd=path, expect_folder=expect_folder,
            )
    return result


def apply_coauthor_trailer(message: str) -> str:
    """Append the configured Co-authored-by trailer to a VAF-authored commit message.

    Applied only where VAF itself authored the committed changes — project
    versioning commits here, the coder's final commit, and GitHub file commits.
    Never applied to user-initiated commits (`vaf git commit`) or to the
    internal `[VAF]` snapshot bookkeeping commits, whose content may be the
    user's own uncommitted work.

    The trailer block is separated by two blank lines; commit with
    `--cleanup=verbatim`, the default cleanup collapses consecutive blank
    lines. Idempotent. Disabled via git_coauthor_enabled=False or an empty
    git_coauthor_identity (the set_git_coauthor tool flips this from chat).
    """
    try:
        from vaf.core.config import Config
        if not Config.get("git_coauthor_enabled"):
            return message
        identity = (Config.get("git_coauthor_identity") or "").strip()
    except Exception:
        return message
    if not identity:
        return message
    trailer = f"Co-authored-by: {identity}"
    if trailer.lower() in (message or "").lower():
        return message
    return f"{(message or '').rstrip()}\n\n\n{trailer}"


def _session_project_path() -> str:
    """Project path of the current chat (workspace first, then last project)."""
    try:
        from vaf.core.subagent_ipc import get_current_session_id
        sid = get_current_session_id()
        if not sid:
            return ""
        from vaf.core.session import SessionManager
        sess = SessionManager().load(sid)
        workspace = getattr(sess, "project_path", "") or ""
        last = (getattr(sess, "runtime_state", None) or {}).get("last_project_path", "")
        for candidate in (last, workspace):
            if candidate and os.path.isdir(candidate):
                return candidate
    except Exception:
        pass
    return ""


def _resolve_project(provided: str, *, user_scope_id=None, user_role=None) -> "tuple[str, str]":
    """Resolve and validate the project directory. Returns (path, error).

    The caller's identity decides whose folders are reachable: a folder this account may
    not write is refused BEFORE the existence and repository checks, so "does not exist"
    and "not a git repository" never tell a caller anything about another account's tree.
    No identity (a direct consumer, the machine owner) keeps the unsafe check alone. The path
    that comes back is resolved (no links on the way)."""
    path = in_work_folder(provided) if provided else _session_project_path()
    if not path:
        return "", (
            "No project found. This chat has no session workspace yet — "
            "pass project_path explicitly."
        )
    from vaf.core.workspace_guard import (OUTSIDE_ACCOUNT, REMOTE_PROJECT_DIR, WEB_UI_PROJECT_DIR,
                                          project_dir_refusal)
    refusal = project_dir_refusal(path, user_scope_id=user_scope_id, user_role=user_role)
    # Every refusal before the existence probe: on Windows probing a share path already
    # contacts that host.
    if refusal == OUTSIDE_ACCOUNT:
        return "", f"Refused: {path} is outside the folders this account may write."
    if refusal in (REMOTE_PROJECT_DIR, WEB_UI_PROJECT_DIR):
        return "", f"Refused: {path}: {refusal}."
    if refusal:
        return "", f"Refused: {path} is not a valid project directory."
    # Resolved once and judged again on that text, which is what every git call of the tool
    # then passes as expect_folder: a folder swapped for a link between the first answer and
    # the resolution resolves elsewhere and meets the rule again, and one swapped later is
    # refused by the runner.
    real = os.path.realpath(path)
    refusal = project_dir_refusal(real, user_scope_id=user_scope_id, user_role=user_role)
    if refusal == OUTSIDE_ACCOUNT:
        return "", f"Refused: {path} is outside the folders this account may write."
    if refusal:
        return "", f"Refused: {path} is not a valid project directory."
    path = real
    if not os.path.isdir(path):
        return "", f"Project directory does not exist: {path}"
    if not os.path.lexists(os.path.join(path, ".git")):
        return "", (
            f"No version history: {path} is not a git repository. "
            "Projects created by the coding agent get one automatically."
        )
    # A .git that is a file or a link, or leads into another repository, would make the
    # history and the rollback read and move that other repository.
    problem = project_repo_problem(path)
    if problem:
        return "", f"Refused: {problem}."
    return path, ""


class ProjectHistoryTool(BaseTool):
    """Show the version history of a project folder (coder-owned)."""

    name = "project_history"
    category    = "git"
    coder_only = True  # Main Agent delegates via coding_agent task instead
    # The caller decides which project folders are reachable (_resolve_project). No
    # file_access: the work is git subprocesses, which the in-process jail cannot see.
    identity_kwargs = ("user_scope_id", "user_role")
    description = (
        "Show the version history of the project (one entry per saved state, "
        "newest first, with commit id, date, description and changed files). "
        "Use when the task asks for the history or before a project_rollback."
    )
    permission_level = "read"
    side_effect_class = "none"
    input_examples = [
        {},
        {"limit": 10},
    ]
    parameters = {
        "type": "object",
        "properties": {
            "project_path": {
                "type": "string",
                "description": "Optional: absolute path to the project. Defaults to the current project directory.",
            },
            "limit": {
                "type": "integer",
                "description": "Maximum number of versions to show (default 15).",
            },
        },
        "required": [],
    }

    def run(self, **kwargs) -> str:
        path, err = _resolve_project(kwargs.get("project_path") or kwargs.get("base_dir", ""),
                                     user_scope_id=kwargs.get("user_scope_id"),
                                     user_role=kwargs.get("user_role"))
        if err:
            return f"Error: {err}"
        limit = max(1, min(int(kwargs.get("limit") or 15), 50))

        log = run_project_git(
            ["log", f"-n{limit}", "--date=format:%Y-%m-%d %H:%M",
             "--pretty=format:@@%h|%ad|%s", "--name-only"],
            cwd=path, expect_folder=path,
        )
        if log.returncode != 0:
            return f"Error reading history: {(log.stderr or '').strip()[:200]}"
        if not (log.stdout or "").strip():
            return f"No versions yet in {path}."

        lines = [f"Version history of {os.path.basename(path)} ({path}):", ""]
        for block in log.stdout.split("@@"):
            block = block.strip()
            if not block:
                continue
            head, *files = [ln for ln in block.splitlines() if ln.strip()]
            sha, date, subject = (head.split("|", 2) + ["", ""])[:3]
            files = [f for f in files if not f.startswith(".vaf/")]
            files_note = ", ".join(files[:6]) + (" ..." if len(files) > 6 else "")
            lines.append(f"- {sha}  {date}  {subject}")
            if files_note:
                lines.append(f"    files: {files_note}")
        lines.append("")
        lines.append('To restore an earlier version, request a rollback with its id, e.g. "rollback auf <id>".')
        return "\n".join(lines)


class ProjectRollbackTool(BaseTool):
    """Restore a project folder to an earlier version (coder-owned, undoable)."""

    name = "project_rollback"
    category    = "git"
    coder_only = True  # Main Agent delegates via coding_agent task instead
    # Same identity as project_history, for the same reason.
    identity_kwargs = ("user_scope_id", "user_role")
    description = (
        "Restore the project to an earlier version from project_history. "
        "Safe by design: uncommitted work is saved as a backup first and the "
        "rollback is recorded as a NEW history entry, so it can itself be undone "
        "by rolling back again. Use ONLY when the task explicitly asks for a "
        "rollback, or when you broke the project and need to return to a "
        "known-good state. Never use it as a shortcut to skip work."
    )
    permission_level = "write"
    side_effect_class = "reversible"
    input_examples = [
        {"commit": "a2200c1"},
    ]
    parameters = {
        "type": "object",
        "properties": {
            "commit": {
                "type": "string",
                "description": "Commit id of the version to restore (from project_history).",
            },
            "project_path": {
                "type": "string",
                "description": "Optional: absolute path to the project. Defaults to the current project directory.",
            },
        },
        "required": ["commit"],
    }

    def run(self, **kwargs) -> str:
        commit = (kwargs.get("commit") or "").strip()
        if not commit:
            return "Error: commit is required (get it from project_history)."
        path, err = _resolve_project(kwargs.get("project_path") or kwargs.get("base_dir", ""),
                                     user_scope_id=kwargs.get("user_scope_id"),
                                     user_role=kwargs.get("user_role"))
        if err:
            return f"Error: {err}"

        target = resolve_commit(commit, path, expect_folder=path)
        if not target:
            return f"Error: version '{commit}' not found in {path}. Use project_history to list valid ids."

        head = run_project_git(["rev-parse", "HEAD"], cwd=path, expect_folder=path)
        previous_head = (head.stdout or "").strip()[:7]

        # 1) Never lose uncommitted work: back it up as its own history entry.
        backup_note = ""
        status = run_project_git(["status", "--porcelain"], cwd=path, expect_folder=path)
        if (status.stdout or "").strip():
            run_project_git(["add", "-A"], cwd=path, expect_folder=path)
            backup = self._commit(path, "Backup before rollback (VAF)")
            if backup.returncode != 0:
                return f"Error: could not back up current state: {(backup.stderr or '').strip()[:200]}"
            backup_note = "Uncommitted changes were saved as 'Backup before rollback (VAF)'.\n"
            previous_head = run_project_git(["rev-parse", "HEAD"], cwd=path, expect_folder=path).stdout.strip()[:7]

        if target.startswith(previous_head) or previous_head.startswith(target[:7]):
            return f"{backup_note}Project is already at version {commit}. Nothing to do."

        # 2) Restore the target state as a NEW commit (history preserved).
        revert = run_project_git(["revert", "--no-commit", f"{target}..HEAD"], cwd=path, expect_folder=path)
        if revert.returncode != 0:
            run_project_git(["revert", "--abort"], cwd=path, expect_folder=path)
            return (
                f"Error: rollback to {commit} failed (history is not linear or has conflicts): "
                f"{(revert.stderr or '').strip()[:200]}. The project was left unchanged."
            )

        staged = run_project_git(["diff", "--cached", "--quiet"], cwd=path, expect_folder=path)
        if staged.returncode == 0:
            run_project_git(["revert", "--quit"], cwd=path, expect_folder=path)
            return f"{backup_note}Project content is already identical to version {commit}. Nothing to do."

        subject = run_project_git(["log", "-1", "--pretty=%s", target], cwd=path, expect_folder=path).stdout.strip()
        result = self._commit(path, f"Rollback to {target[:7]}: {subject}"[:120])
        if result.returncode != 0:
            run_project_git(["revert", "--quit"], cwd=path, expect_folder=path)
            run_project_git(["reset", "--hard", "HEAD"], cwd=path, expect_folder=path)
            return f"Error: rollback commit failed: {(result.stderr or '').strip()[:200]}. The project was left unchanged."

        return (
            f"{backup_note}"
            f"Project restored to version {target[:7]} ('{subject}').\n"
            f"The rollback was recorded as a new history entry — to undo it, "
            f'run project_rollback(commit="{previous_head}").'
        )

    @staticmethod
    def _commit(path: str, message: str) -> subprocess.CompletedProcess:
        return commit_project_state(path, message, expect_folder=path)
