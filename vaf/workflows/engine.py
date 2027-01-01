# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
VAF Workflow Engine - Core execution logic for multi-step pipelines

The engine executes a sequence of tool calls, automatically passing
outputs from one step as inputs to the next.
"""

import logging
import os
import re
import time
import uuid
from pathlib import Path
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, Any, List, Optional, Callable
from enum import Enum

from vaf.core.narration import Narration as UI
from vaf.core.channels import ALL_SEND_TOOLS
from vaf.core.helper_answer import HelperAnswer, person_text
from vaf.core.terminal_text import own_links_as_labels

_log = logging.getLogger(__name__)


# Steps whose output is a content deliverable that can meaningfully be re-generated with a
# correction hint. Only these are eligible for the opt-in per-step output validation — a
# correction-retry on a deterministic tool (write_file, web_search, …) would just repeat itself.
VALIDATABLE_TOOLS = frozenset({
    "document_agent", "document_writer", "research_agent",
    "coding_agent", "browser_agent", "librarian_agent",
})


# Relative NEW-artifact path args per step tool, resolved against the shared
# workflow project dir. move_file's src usually points at an existing file (handled
# by the existing-file guard below); dst is the new location. send_to_user's
# file_path references a file an earlier step wrote into the project dir, so a
# bare filename must resolve the same way write_file's did.
_WORKFLOW_REL_PATH_ARGS = {"write_file": ("path",), "move_file": ("src", "dst"), "send_to_user": ("file_path",)}
# Folder aliases the filesystem tools resolve themselves (Desktop/Documents/...);
# joining them onto the project dir would defeat that convention.
_WORKFLOW_FOLDER_ALIASES = {
    "desktop", "documents", "downloads", "pictures", "videos", "music",
    "dokumente", "bilder", "musik", "herunterladen",
}


def _inject_workflow_paths(step_tool: str, args: Dict[str, Any],
                           workflow_project_path: Optional[str]) -> bool:
    """Route file-producing steps into the shared per-run project directory (in place).
    False for a step that cannot run without that directory.

    - coding_agent / document_writer get it as project_path (unless the step set one).
      NOTE: document_writer's run() does not read project_path today - it writes into
      the session workspace via resolve_agent_output_dir; the injected arg is inert.
    - write_file / move_file relative NEW-artifact paths are resolved against it, so a
      bare filename does not resolve against the backend process cwd (observed live
      2026-07-03: a workflow draft written to the user's home root, where the file
      endpoint rightly refuses to serve it).

    Left untouched: absolute / ~-anchored paths (explicit choice); a folder-alias
    first segment (Desktop/Documents/...) the filesystem tool resolves itself; and a
    relative path that ALREADY points at an existing file - that is an in-place update
    of a real user file (e.g. a code_review step that read the same relative path),
    which must stay cwd-relative so the read and the write agree.

    - bash runs in the run's project directory. The key is ASSIGNED, never defaulted, and a
      step's own `base_dir` is dropped first, with or without a project directory: BashTool
      takes `base_dir` as its workspace, so a model-written value would choose where the
      jailed shell may write. Without a project directory bash keeps its own refusal.

    A run without a project directory refuses a relative NEW-artifact path: it would resolve
    against the backend process cwd, which is no folder of this run.
    """
    if step_tool == "bash":
        args.pop("base_dir", None)
        if workflow_project_path:
            args["base_dir"] = workflow_project_path
        return True
    if step_tool in ("coding_agent", "document_writer"):
        if workflow_project_path and "project_path" not in args:
            args["project_path"] = workflow_project_path
        return True
    for _arg in _WORKFLOW_REL_PATH_ARGS.get(step_tool, ()):
        p = args.get(_arg)
        if not (isinstance(p, str) and p.strip()):
            continue
        _expanded = os.path.expanduser(p)
        # A leading separator is checked SEPARATELY, because `ntpath.isabs`
        # stopped recognising a driveless rooted path ("/etc/x") in Python
        # 3.13 - it now requires a drive or a UNC prefix. Without this a user
        # who names an explicit rooted target on Windows/3.13 gets it silently
        # joined onto the workflow's project directory instead. Portable back
        # to 3.10 (`os.path.splitroot` is 3.12+, so it cannot be used here).
        if os.path.isabs(_expanded) or _expanded[:1] in ("/", "\\"):
            continue  # explicit absolute/~ target
        if p.split("/", 1)[0].split("\\", 1)[0].lower() in _WORKFLOW_FOLDER_ALIASES:
            continue  # tool resolves the folder alias itself
        if os.path.exists(p):
            continue  # in-place update of an existing file (read/write must agree)
        if not workflow_project_path:
            return False
        args[_arg] = os.path.join(workflow_project_path, p)
    return True


# Primary instruction parameter per tool - shared by input-only steps and the
# input-into-args merge (steps with input + PARTIAL args), both in build_step_args.
_PRIMARY_ARG_BY_TOOL = {
    "web_search": "query",
    "webfetch": "url",
    "coding_agent": "task",
    "librarian_agent": "task",
    "document_agent": "task",
    "document_writer": "task",
    "browser_agent": "task",
    "research_agent": "topic",
    "read_file": "path",
    "write_file": "content",  # Usually needs path too
    "bash": "command",
    "list_files": "path",
    "move_file": "source",
}


def _infer_step_args(tool_name: str, value: str) -> Dict[str, Any]:
    """The args of an input-only step: the text goes into the tool's primary parameter."""
    args = {_PRIMARY_ARG_BY_TOOL.get(tool_name, "input"): value}
    # In workflow context, disable per-result LLM synthesis for web_search.
    # deep=True triggers a query_llm() call per result which blocks on DeepSeek latency.
    if tool_name == "web_search":
        args["deep"] = False
    return args


# A `{placeholder}` as `WorkflowEngine._resolve_template` finds it.
_PLACEHOLDER_RE = re.compile(r"\{([^}]+)\}")


def template_may_substitute(template: str) -> bool:
    """Whether resolving `template` can change it, by the rules of `_resolve_template`.

    A match whose text holds a double quote is the inside of a JSON object (`{"a": 1}`), which
    the resolver passes through unchanged, unless it holds `|` (a default) or `.` (a nested
    lookup), which the resolver acts on. Any other match may name a variable or a step's
    output. A planner checking a step before it runs leaves such input to the engine, which
    sees it resolved.

    Named boundary: the resolver also replaces a quoted match whose whole text is the name
    of a variable or a step's output, which only a name holding a double quote can be.
    Such a template is called literal here, so a planner refuses a step the engine might
    run: the error is on the strict side, and the engine is never handed less than it
    would check itself.
    """
    for match in _PLACEHOLDER_RE.finditer(template or ""):
        key = match.group(1)
        if "|" in key or "." in key or '"' not in key:
            return True
    return False


class StepArgsRefused(Exception):
    """A step's resolved input is a JSON object nested too deeply to be its arguments.

    ``str()`` is the refusal text (`tool_dispatch.too_deep_refusal`). The engine fails that
    step on it, and a planner refuses the step before it runs. Deliberately not a
    ``ValueError``, so no existing ``except ValueError`` catches it on the way.
    """


def build_step_args(tool_name: str, input_template: str, args_template: Optional[Dict[str, Any]],
                    resolve: Callable[[str], str],
                    trace: Optional[Callable[[str, str, str], None]] = None) -> Dict[str, Any]:
    """The call args of one workflow step: the one place they are built.

    `resolve` fills the `{placeholders}` of one string (the engine passes its template
    resolver, which may raise KeyError; a planner checking a step before it runs passes the
    identity, so the placeholders stay literal). `trace(key, before, after)` sees every
    resolved string value of `args_template`.

    - `args_template` given: its string values resolved, other values as they are, and the
      step's `input` merged into the tool's primary parameter when the args lack it. A step
      with input + PARTIAL args (web_search with only max_results) used to silently DROP its
      input, and web_search ran query-less ("Error: No query provided", live incident)
      although the author had supplied the query as input, in exactly the shape the tool
      schema teaches. Steps whose args already carry the primary parameter (every saved
      template) are unchanged; their input stays what it always was, a display label.
    - otherwise the resolved input: a JSON object is the args, any other text goes into
      the tool's primary parameter.

    The resolved input is decoded with `tool_dispatch.decode_arguments`, the funnel's own
    decoder. An object nested deeper than `MAX_ARGUMENT_DEPTH` levels, text too deep for the
    decoder at all included, raises `StepArgsRefused` with the funnel's depth refusal; text
    that is not valid JSON, an integer past Python's active digit limit included, is the
    single argument. The depth is measured only once the text decodes, so an over-deep object
    that also holds such an integer is text. The input usually arrives through a
    `{placeholder}` holding a fetched page or an API answer, and such text used to raise
    `RecursionError` or `ValueError` out of `WorkflowEngine.execute`, which ended the whole
    run with no result and no `optional`/`on_failure` handling.
    """
    if args_template is not None:
        args: Dict[str, Any] = {}
        for k, v in args_template.items():
            if isinstance(v, str):
                resolved = resolve(v)
                if trace is not None:
                    trace(k, v, resolved)
                args[k] = resolved
            else:
                args[k] = v
        primary = _PRIMARY_ARG_BY_TOOL.get(tool_name, "input")
        if str(input_template or "").strip() and primary not in args:
            args[primary] = resolve(input_template)
            if tool_name == "web_search":
                # Parity with an input-only step: no per-result LLM synthesis inside workflows.
                args.setdefault("deep", False)
        return args
    resolved_input = resolve(input_template)
    text = resolved_input.strip()
    if text.startswith("{") and text.endswith("}"):
        from vaf.core.tool_dispatch import decode_arguments, too_deep_refusal
        parsed, refusal = decode_arguments(tool_name, text)
        if refusal is None:
            return parsed
        if refusal == too_deep_refusal(tool_name):
            raise StepArgsRefused(refusal)
        # Not valid JSON (an integer past the decoder's digit limit included): the text is
        # the step's single argument.
    return _infer_step_args(tool_name, resolved_input)


def summarize_run_steps(steps) -> str:
    """One bounded line per step (tool, status, result head) for the workflow
    completion message. The completion used to show ONLY the LAST step's
    output - when a template's final step produced garbage ("No files found
    matching '*was*'", a filesystem agent misreading a prose prompt), the
    model read that next to "completed successfully", concluded the workflow
    produced nothing, and redid all the work manually (live incident). With
    every step's real result in view, one weird step can no longer hide the
    actual deliverables. Each head is also cut from the step's version for a person."""
    lines, shown = [], []
    try:
        for i, s in enumerate(steps or [], 1):
            status = getattr(getattr(s, "status", None), "value", None) or str(getattr(s, "status", "?"))
            result = getattr(s, "result", "") or ""
            for out, text in ((lines, str(result)), (shown, person_text(result))):
                head = _strip_rich_links(text).replace("\n", " ").strip()[:120]
                out.append(f"{i}. {getattr(s, 'tool', '?')} [{status}] {head}")
    except Exception:
        return ""
    return HelperAnswer("\n".join(lines), "\n".join(shown))


# Step tools that get the sub-agent environment (VAF_AGENT_TYPE / VAF_TASK_ID / the
# in-terminal guard) forced around their step, and step tools that can run as a killable
# CHILD PROCESS in wait-mode. The two sets are NOT identical and must not be quietly
# merged: document_agent and browser_agent spawn without the env forcing, and forcing
# VAF_IN_SUBAGENT_TERMINAL on document_agent silences its output entirely (UI.event
# short-circuits to the web log), which would starve the workflow executor's own
# silence watchdog and abort healthy runs. The asymmetry is deliberate; it is named here
# and pinned by tests/test_workflow_paused_not_failed.py so it cannot drift by accident.
SUBAGENT_STEP_TOOLS = ("coding_agent", "librarian_agent", "research_agent")
SPAWNABLE_STEP_TOOLS = (
    "coding_agent", "librarian_agent", "research_agent", "document_agent", "browser_agent",
)


def paused_tool_message(
    workflow_name: str,
    step_no: int,
    total_steps: int,
    agent_type: str,
    task_id: str,
) -> str:
    """The ONE wording every consumer returns when a workflow pauses on an async sub-agent.

    A pause is NOT a failure: the run is alive and its result will be delivered by the
    drain. Consumers used to fall through to their failure branch and emit
    "Workflow '<name>' failed: None" (the error field is None precisely because nothing
    failed), which made the agent apologize to the user for a crash that never happened.

    The wording is imperative because a weak local model skims status banners: it must not
    declare failure, must not redo the work, and must not sit and wait for a result that
    arrives on its own. It also avoids the words "failed" and "error" entirely - both the
    repo's own result classifier (context.tool_result_is_error) and a skimming model key on
    them, and this text is the opposite of a failure.
    """
    return (
        f"[PAUSED] Workflow '{workflow_name}' is STILL RUNNING.\n"
        f"Step {step_no}/{total_steps} handed off to {agent_type} "
        f"[Task: {task_id}] and that helper is working in the background.\n"
        f"NOTHING WENT WRONG. Do NOT report a problem, do NOT redo any step, do NOT re-run "
        f"the workflow, and do NOT wait for it here. Tell the user briefly that the work is "
        f"running and continue. The result is delivered automatically when the helper is "
        f"done, and the remaining steps continue by themselves."
    )


def _identity_mode() -> str:
    """How identity works in the workflow lane: ``"declared"`` (default), ``"legacy"``, ``"off"``.

    One key governs both halves of the same question - whether the four consumers that never
    passed an identity now pass one, AND whether the engine distributes it by each tool's
    declaration instead of by a hardcoded name list. Splitting them into two keys would allow
    a combination nobody designed (real identity, old distribution).

    The fallback follows the DEFAULT, and it changed when the default did. It used to be
    "legacy", which was the cautious direction while that was also the default. It no longer
    is: under "legacy" a second administrator's workflow acts as the machine owner, and the
    steps of these runs meet no policy, which a config that cannot be read must not choose.
    Falling back to "declared" costs nothing in the case where identity resolution is
    failing too - unresolved identity is falsy, and a falsy scope takes the same no-jail
    exemption a direct caller does - and it refuses to leak in the case where it is not.
    """
    try:
        from vaf.core.config import Config
        return str(Config.get("workflow_identity_injection") or "declared").strip().lower()
    except Exception:
        return "declared"


ROLLBACK_MODES = ("legacy", "off")


def _identity_is_declared() -> bool:
    """True unless the setting explicitly names one of the two rollback modes.

    Anything else - a typo, a value from a newer version, whitespace - means "declared". That
    polarity flipped with the default. While "legacy" was the default, an unrecognised value
    could safely mean "as before"; now "as before" is the leaky state, and a mistyped
    "declaered" would silently hand a non-admin's workflow the machine owner's files and
    tokens. A mistyped ROLLBACK, by contrast, fails visibly: the person sees the strict
    behaviour they were trying to turn off and looks at their config again.
    """
    return _identity_mode() not in ROLLBACK_MODES


#: What a temporary workflow's cleanup treats as a disposable intermediate. Anything else
#: (.docx, .pdf, .txt, .md, .html, .csv, .json, images, ...) is a potential deliverable and kept.
_INTERMEDIATE_EXTS = frozenset({
    ".py", ".pyc", ".pyo", ".pyw", ".pyd",
    ".js", ".mjs", ".cjs", ".ts",
    ".sh", ".bash", ".zsh", ".bat", ".cmd", ".ps1",
    ".tmp", ".temp", ".lock",
})


# Output names the engine itself writes into a run's outputs. A step that named one as its
# output would overwrite the engine's value after the engine decided it (live finding: a
# step with "output": "workflow_project_path" pointed the temporary-file cleanup at another
# account's folder), so a plan that names one is refused before any step runs.
ENGINE_OUTPUT_NAMES = frozenset({"workflow_project_path"})


def reserved_output_problem(output_name: Any) -> Optional[str]:
    """The refusal line for a step whose output name the engine owns, or None."""
    if str(output_name or "").strip() in ENGINE_OUTPUT_NAMES:
        return (f"the output name '{str(output_name).strip()}' belongs to the workflow engine "
                "(it holds the run's project folder); give the step another output name.")
    return None


def project_folder_note(result) -> str:
    """One line for the model when the run did not use the folder its variables named, so it
    looks for the files where they are; "" otherwise."""
    if getattr(result, "supplied_path_refused", False) and getattr(result, "project_path", None):
        return ("\n\nNote: the workflow_project_path in the variables was not this run's own "
                f"project folder and was not used; the files are in {result.project_path}")
    return ""


def _projects_root() -> str:
    """Where every workflow and coder project folder lives: Documents/VAF_Projects."""
    from vaf.core.platform import Platform
    return os.path.join(str(Platform.documents_dir()), "VAF_Projects")


def _strictly_inside(root: str, candidate: str) -> bool:
    """Whether ``candidate`` resolves to a folder BELOW ``root`` (never ``root`` itself).

    Decided by `vaf.contained_path` on resolved paths, so a symlink that sits inside the
    root and points out of it is outside. A path on another drive is outside too."""
    from vaf.core.path_jail import PathEscape, contained_path
    try:
        root_r = Path(root).resolve()
        rel = os.path.relpath(Path(os.path.expanduser(str(candidate))).resolve(), root_r)
    except (ValueError, OSError):
        return False
    if rel in (".", "") or rel.startswith(".."):
        return False
    try:
        contained_path(root_r, rel)
    except PathEscape:
        return False
    return True


# "No snapshot handed in": execute() takes its own. None cannot mean that, because None is
# the incomplete snapshot a resumed run carries on.
_NO_SNAPSHOT = object()


def _scratch_entries(base: str):
    """(relative POSIX path, is_folder) of everything below ``base`` that is not a link and not
    below a linked folder (`vaf.core.path_jail.walk_without_links`), or None when a folder could
    not be listed: then nobody can tell what is in it, and the callers do nothing."""
    from vaf.core.path_jail import walk_without_links
    failed = []
    entries = walk_without_links(base, onerror=failed.append)
    return None if failed else entries


def snapshot_intermediates(project_path: Optional[str]) -> Optional[tuple]:
    """The script/scratch files (the cleanup's extensions) already in ``project_path``, as paths
    RELATIVE to the resolved project folder in POSIX form - the same form the cleanup deletes
    by. Taken at the start of a run so the cleanup afterwards removes only what the run created,
    never a file the user already had there. Regular files only: a link is never deleted (see
    `remove_temp_intermediates`), so it needs no entry. Cheap: one walk, names only.

    None when a folder could not be read: the snapshot is incomplete, and a cleanup based on it
    could delete a file the user had, so `remove_temp_intermediates` skips the run."""
    import os
    if not project_path or not os.path.isdir(project_path):
        return ()
    try:
        entries = _scratch_entries(os.path.realpath(project_path))
    except Exception:
        return None
    if entries is None:
        return None
    return tuple(rel for rel, is_folder in entries
                 if not is_folder and os.path.splitext(rel)[1].lower() in _INTERMEDIATE_EXTS)


def remove_temp_intermediates(project_path: str, *, keep_files=(), final_output=None,
                              user_scope_id: Optional[str] = None,
                              user_role: Optional[str] = None, preexisting=()) -> int:
    """After a temporary workflow: remove the throwaway scripts and scratch it created in its
    shared project path, KEEP the deliverable, and return how many files went.

    Keyed on known script/scratch extensions, never on "the final output is a file": a final
    step such as document_agent writes the actual document and returns descriptive text (not
    a bare path), so keying "keep" off final_output would wipe the very report the person
    asked for. `keep_files` are kept whatever their extension, and so is the final output
    when it IS a file path (write_file). Emptied directories go, the project directory only
    when nothing is left in it (a pure script-only run). Never raises.

    Only a folder below the caller's own Documents/VAF_Projects/<uid8> is cleaned, decided
    on resolved paths: callers pass the folder the engine decided (WorkflowResult.project_path,
    checked against the run's prefix in `execute`) and the identity of the run, so a
    recursive delete never walks another account's folder or a folder elsewhere.

    Links are never followed and never deleted. The walk leaves out every link and everything
    below a linked folder, each deletion removes the entry itself (never its resolved target),
    and right before it the entry is checked again: still not a link, and its resolved folder
    still inside the project folder (a folder swapped for a link during the walk). A run's
    shell can create links in its folder, and deleting what a link points at deleted files of
    other accounts and VAF's own settings (live finding).

    ``preexisting`` are the files that were already in the folder when the run started
    (``snapshot_intermediates``, relative paths): they are kept, so a run pointed at an
    existing project deletes only the scratch it created. ``preexisting=None`` means the
    snapshot could not be completed: nothing is deleted.

    NAMED BOUNDARY: without a ``user_scope_id`` (an unscoped local run, the single-user
    machine owner) the bound is the whole Documents/VAF_Projects, the same area that owner
    reaches with every other tool."""
    import os
    if preexisting is None:
        UI.event("Workflow", "  [INFO] Temporary files kept: the project folder could not be "
                 "read completely when the run started.", style="dim")
        return 0
    if not project_path or not os.path.isdir(project_path):
        return 0
    try:
        from vaf.core.account_names import account_key
        from vaf.core.config import former_owner_scopes, get_local_admin_scope_id
        from vaf.tools.filesystem import account_reaches

        def _account_folders():
            """One after the other, so an earlier one nobody can name now stops no other."""
            yield account_key(user_scope_id) if user_scope_id else ""
            if user_scope_id and str(user_scope_id) == get_local_admin_scope_id():
                # A chat from an earlier owner scope keeps its folder there
                # (`session.former_account_folder`), and its runs are in it.
                yield from (account_key(scope, claim=False) for scope in former_owner_scopes())
        if not any(account_reaches(root, user_scope_id=user_scope_id, user_role=user_role,
                                   mode="write") and _strictly_inside(root, project_path)
                   for root in (os.path.join(_projects_root(), name) for name in _account_folders())):
            return 0
        base = os.path.realpath(project_path)
        entries = _scratch_entries(base)
    except Exception:
        return 0
    if entries is None:
        return 0

    def _rel(path: str) -> Optional[str]:
        try:
            rel = os.path.relpath(os.path.realpath(path), base)
        except ValueError:
            return None
        return None if rel.startswith("..") else Path(rel).as_posix()

    keep = set(preexisting or ())
    for path in keep_files or ():
        path = str(path).strip()
        if path and _rel(path):
            keep.add(_rel(path))
    last = str(final_output or "")
    if last and os.path.isfile(last) and _rel(last):
        keep.add(_rel(last))

    deleted = 0
    folders = []
    for rel, is_folder in entries:
        if is_folder:
            folders.append(rel)
            continue
        if rel in keep or os.path.splitext(rel)[1].lower() not in _INTERMEDIATE_EXTS:
            continue
        entry = os.path.join(base, *rel.split("/"))
        try:
            if os.path.islink(entry) or not os.path.isfile(entry):
                continue
            parent = os.path.realpath(os.path.dirname(entry))
            if parent != base and not _strictly_inside(base, parent):
                continue
            os.unlink(entry)
            deleted += 1
        except Exception:
            pass
    for rel in sorted(folders, key=lambda r: r.count("/"), reverse=True):
        folder = os.path.join(base, *rel.split("/"))
        try:
            if not os.path.islink(folder):
                os.rmdir(folder)  # only removes if it ended up empty
        except Exception:
            pass
    try:
        os.rmdir(base)
    except Exception:
        pass
    return deleted


def _bind_shell_owner(tools: Dict[str, Any], user_scope_id: Optional[str],
                      user_role: Optional[str]) -> Dict[str, Any]:
    """The tool set with its ``bash`` bound to the run's identity.

    The engine assigns bash's ``base_dir`` (_inject_workflow_paths), and the jailed shell
    asks that folder against the identity bound at the tool's construction
    (BashTool.owner_scope/owner_role -> run_in_workspace -> project_dir_refusal). Every
    runner builds its bash without one (workflow_primitives constructs each tool bare,
    and seven lanes construct an engine), so the binding happens HERE, once, where the
    identity is known. A run with no identity (the machine owner's unscoped run) leaves
    the tool as it was. The tool is copied, never changed in place: a registry overlaid
    from a live agent may share its instance with other callers.
    """
    shell = tools.get("bash") if isinstance(tools, dict) else None
    if shell is None or not hasattr(shell, "owner_scope"):
        return tools
    if not user_scope_id and not user_role:
        return tools
    if (getattr(shell, "owner_scope", None) == user_scope_id
            and getattr(shell, "owner_role", None) == user_role):
        return tools
    import copy
    bound = copy.copy(shell)
    bound.owner_scope = user_scope_id
    bound.owner_role = user_role
    return {**tools, "bash": bound}


def identity_for_engine(user_scope_id: Optional[str] = None, username: Optional[str] = None,
                        *, user_role: Optional[str] = None,
                        session_id: Optional[str] = None) -> Dict[str, Any]:
    """What a workflow consumer should hand the engine as identity, honouring the rollout.

    Seven places construct a WorkflowEngine. Three have always passed an identity: the chat
    user for a temporary workflow, the task owner for an automation, the paused record on
    resume. Four passed nothing at all - including the main saved-template lane - so a
    workflow started by ANY user ran as ``username="admin"`` with no scope, and every tool
    that keys on the caller (memory, messaging, mail, calendar, contacts) resolved to the
    machine owner regardless of who pressed the button.

    Closing that is a behaviour change by definition; it is the point. So it rolls out behind
    ``workflow_identity_injection``:

      ``"declared"`` (default)  they pass the real identity
      ``"legacy"``              the four keep passing nothing, byte-for-byte as before

    Both rollback modes count only for the machine owner and for administrators: a run of any
    other account keeps its identity in every mode, and its steps go through the funnel
    (``WorkflowEngine._declared``), or the switch would lift the limits an admin set.

    Three values rather than a boolean, deliberately: "off" is NOT the old state. The three
    lanes that always passed an identity keep doing so under every setting - this resolver
    only governs the four that did not, and turning it off would silently demote them too.

    ``session_id`` is for the one consumer with no agent object at all (the workflow CLI
    subprocess, through ``background.identity_for_child``, when nobody handed it an account):
    it resolves the scope from the session's own metadata, the same way the engine already
    derives the project path.

    ``user_role`` is the half the file jail cannot form without, and it does not reach every
    caller. ``is_admin_identity`` says yes for an admin ROLE or for the local admin's SCOPE,
    so the role only decides for a SECOND administrator - role yes, that scope no. FOUR of
    the seven construction sites pass it: the three holding a live agent
    (``execute_workflow``, the router lane and the temporary plan that runs inline) and the
    workflow CLI, whose starter hands it over. The other three resolve identity from a store
    that carries no role - the two resumes read the paused record (``PausedWorkflow`` has no
    such field at all, so that ``getattr`` is always None), and an automation reads its task,
    whose agent is bound without one. A second administrator is therefore jailed to their own
    tree in those three, and their tool list applies there. Restrictive, never permissive: a
    missing role frees nobody.
    See docs/security/USER_ISOLATION.md.

    Returns kwargs to splat into ``WorkflowEngine(...)``; an empty dict means "as before".
    """
    if not user_scope_id and session_id:
        try:
            from vaf.core.session import SessionManager
            meta = (SessionManager().load(session_id).metadata or {})
            user_scope_id = meta.get("user_scope_id") or None
            username = username or meta.get("username") or None
            user_role = user_role or meta.get("user_role") or None
        except Exception:
            pass
    if not user_scope_id and not username:
        return {}
    if not _identity_is_declared():
        from vaf.core.tool_dispatch import policy_admin_flag
        # A name without an account is nobody known: the machine owner's own lane.
        if not user_scope_id or policy_admin_flag(user_role, user_scope_id):
            return {}
    out: Dict[str, Any] = {}
    if user_scope_id:
        out["user_scope_id"] = user_scope_id
    if username:
        out["username"] = username
    if user_role:
        out["user_role"] = user_role
    return out


def _step_answer_failed(tool, result) -> bool:
    """Whether a step's tool did not do its work: the shared rule
    (``vaf.core.tool_dispatch.tool_call_failed``), always content-carrying. A step's answer
    is chained into later steps as data (a page, a file, a report), so only its OPENING says
    it failed, never a word further down; a tool that declares ``failure_openers`` is judged
    by those alone."""
    from vaf.core.tool_dispatch import tool_call_failed
    return tool_call_failed(tool, result, content_carrying=True)


_STATUS_TAG_RE = re.compile(r"^\[VAF_CODING_AGENT_STATUS:[^\]\n]*\]\s*")


def _step_failure_reason(result) -> str:
    """The failed step's error as a person reads it (the run's `error`, shown as the reason
    a workflow stopped): one line, at most 200 characters, from the answer's version for a
    person (`person_text`; one read back from a stored record may have none, so a report's
    status tag is dropped here too). Markdown heading marks go ("### ❌ Repeated Error
    Detected" reads "Repeated Error Detected. ..."), and an answer that already opens with
    "Error:" is not prefixed a second time."""
    text = _STATUS_TAG_RE.sub("", own_links_as_labels(person_text(result)).strip())
    lines = [ln.strip().lstrip("#❌ \t").strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln]
    if len(lines) > 1 and not lines[0].endswith((".", ":", "!", "?")):
        lines[0] += "."
    text = " ".join(lines)
    if not text.lower().startswith("error:"):
        text = f"Tool returned error message: {text}"
    return text[:200]


def _workflow_step_timeout(tool_name: str, default: float | None = None) -> float:
    """Worst-case hard cap for one workflow step.

    ``default`` is the step tool's OWN budget for this call (BaseTool.budget_seconds), handed
    in by the shared bounded run; without it (a caller that only knows the name) the
    generic default stands in.

    Heavy agent steps (coder/research/document) get a WORKFLOW-specific floor
    (workflow_agent_step_timeout_seconds, default 1800s): the generic
    subagent_timeout_seconds cap of 300s killed a perfectly HEALTHY coder
    mid-loop at minute five (live incident: loop 9, linter green, actively
    streaming - SIGTERM). The hard cap is only the absolute-runaway backstop;
    a dead/stuck child is caught much earlier by the heartbeat liveness lane
    (subagent_liveness_timeout_seconds, ~60s), so generous is correct here.
    Every other tool keeps its normal per-tool budget."""
    from vaf.core.bounded_run import default_timeout_seconds
    base = float(default) if default is not None else default_timeout_seconds()
    if tool_name in ("coding_agent", "research_agent", "document_agent"):
        try:
            from vaf.core.config import Config
            floor = float(Config.get("workflow_agent_step_timeout_seconds", 1800) or 1800)
            return max(base, floor)
        except Exception:
            return max(base, 1800.0)
    return base


def _strip_rich_links(text: str) -> str:
    """Replace Rich link markup with just the display text.

    When coding_agent (or any tool) returns Rich markup like
      [link=file:///home/user/My%20Project]/home/user/My Project[/link]
    and that output is used as a template variable in the next workflow step,
    the URL-encoded path inside [link=...] gets embedded in the downstream task
    text.  The coder's path-extraction regex (\\S+) then matches straight through
    the ']' separator and produces a mangled path like
      /home/user/My%20Project]/home/user/My
    causing the agent to create a nested directory with a URL-encoded name.

    Stripping [link=...]...[/link] and replacing it with only the display text
    prevents this entirely.  Style tags ([bold], [dim], etc.) are left as-is
    since they are harmless in LLM context.
    """
    return re.sub(r'\[link=[^\]]*\](.*?)\[/link\]', r'\1', text, flags=re.DOTALL)


class StepStatus(Enum):
    """Status of a workflow step."""
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass
class WorkflowStep:
    """A single step in a workflow."""
    tool: str                           # Tool name to execute
    input_template: str                 # Input with {variables} (single-arg tools)
    output_name: str                    # Name for this step's output
    description: str = ""               # Human-readable description
    optional: bool = False              # Skip on failure instead of abort
    condition: Optional[str] = None     # Only run if condition met; supports AND/OR/NOT operators
    args_template: Optional[Dict[str, Any]] = None  # Multi-arg tool inputs (safer than JSON strings)
    on_success: Optional[str] = None    # Jump to step with this output_name (or index) on success
    on_failure: Optional[str] = None    # Jump to step with this output_name (or index) on failure (suppresses abort)
    assertions: Optional[List[Dict[str, str]]] = None  # Output checks: [{"contains": "{var}", "error": "msg"}]
    max_assertion_retries: int = 1      # How many times to retry this step on assertion failure
    validate: bool = False              # Opt-in: LLM-check this step's output against its goal, retry on mismatch

    # Runtime state
    status: StepStatus = StepStatus.PENDING
    result: Any = None
    error: Optional[str] = None
    duration: float = 0.0


@dataclass
class WorkflowResult:
    """Result of a complete workflow execution."""
    success: bool
    outputs: Dict[str, Any]             # All step outputs by name
    final_output: Any                   # Last step's output
    steps: List[WorkflowStep]           # All steps with status
    total_duration: float
    error: Optional[str] = None
    paused: bool = False                # True if workflow is paused waiting for sub-agent
    workflow_id: Optional[str] = None   # ID for resuming paused workflow
    waiting_for_task: Optional[str] = None  # Task ID we're waiting for
    waiting_for_agent: str = ""         # Sub-agent the paused run handed off to
    # The run's project folder as the engine decided it. Read this, not
    # outputs["workflow_project_path"]: outputs is where steps write their results.
    project_path: Optional[str] = None
    # True when the caller handed in a workflow_project_path the engine did not accept.
    supplied_path_refused: bool = False
    # Script/scratch files already in the project folder when the run started (paths relative
    # to the folder): the cleanup keeps them, so a run pointed at an existing project does not
    # delete the user's own code. None: the folder could not be read completely, so the
    # cleanup for this run is skipped.
    preexisting_files: Optional[tuple] = ()


def _temporal_builtins(username: Optional[str] = None) -> Dict[str, str]:
    """Built-in {date}/{time}/... variables seeded into every workflow run so step templates can
    reference them without the caller declaring them. Filename-safe forms are used for the values
    that commonly land in write_file paths ({date}/{time}/{today}/{timestamp} contain no ':' or '/'
    -> safe on Windows too); {now}/{datetime}/{iso_date} keep human/ISO formatting."""
    # Resolve "now" in the user's timezone (single source of truth) so {date}/{now}/... in
    # workflow step templates match the user's wall clock, not the server's.
    from vaf.core.user_time import user_now
    now = user_now(username)
    return {
        "date": now.strftime("%Y-%m-%d"),
        "today": now.strftime("%Y-%m-%d"),
        "current_date": now.strftime("%Y-%m-%d"),
        "time": now.strftime("%H-%M"),
        "now": now.strftime("%Y-%m-%d %H:%M"),
        "datetime": now.strftime("%Y-%m-%d %H:%M:%S"),
        "iso_date": now.strftime("%Y-%m-%dT%H:%M:%S"),
        "timestamp": now.strftime("%Y%m%d_%H%M%S"),
        "year": now.strftime("%Y"),
        "month": now.strftime("%m"),
        "day": now.strftime("%d"),
    }


def _books_to_the_runs_account(execute):
    """Every model call a workflow run makes is booked to the account it runs for. A
    workflow started from a chat runs as its own process (`vaf workflow run`), and one that
    takes its identity from the chat has no VAF_USER_SCOPE_ID in its environment
    (`background.identity_for_child`), so its steps - the coder above all - were booked to the
    machine owner. execute() is where every construction
    site converges (the start gate below says so too), and a wrapper restores the outer
    label when the run ends, so an in-process run inside a chat turn leaves that turn's
    label as it found it."""
    import functools

    @functools.wraps(execute)
    def wrapper(self, *args, **kwargs):
        if not getattr(self, "user_scope_id", None):
            return execute(self, *args, **kwargs)
        from vaf.core.cost import usage_context
        with usage_context(scope=self.user_scope_id):
            return execute(self, *args, **kwargs)
    return wrapper


def _collects_its_spawns(execute):
    """A run's sub-agent tasks are recorded while it runs (`spawn_ledger`), so the pause and
    the wait below honour only the marker of a task one of its own steps started. A step's
    text that merely carries the marker - a fetched page, a file, another lane's task id, a
    task the enclosing chat call started - is step output. The run's ledger starts empty and
    hands its ids to the enclosing call's ledger when the run ends."""
    import functools

    @functools.wraps(execute)
    def wrapper(self, *args, **kwargs):
        from vaf.core.subagent_spawn import spawn_ledger
        with spawn_ledger():
            return execute(self, *args, **kwargs)
    return wrapper


class WorkflowEngine:
    """
    Executes multi-step workflows with automatic output chaining.
    
    Example:
        engine = WorkflowEngine(tools)
        result = engine.execute([
            WorkflowStep("web_search", "{query}", "research"),
            WorkflowStep("coding_agent", "Create code based on:\n{research}", "code"),
            WorkflowStep("write_file", '{"path": "output.py", "content": "{code}"}', "saved"),
        ], variables={"query": "Python web scraping"})
    """
    
    def __init__(
        self,
        tools: Dict[str, Any],
        callback: Callable = None,
        user_scope_id: Optional[str] = None,
        username: Optional[str] = None,
        user_role: Optional[str] = None,
        authorize: Optional[Callable] = None,
    ):
        """
        Initialize the workflow engine.

        Args:
            tools: Dict mapping tool names to tool instances
            callback: Optional callback for progress updates
            user_scope_id: Optional user scope UUID for tool isolation (memory, calendar, etc.)
            username: Optional username for tools that need it (messaging, contacts, etc.)
            authorize: The embedder's per-call veto, threaded into the shared funnel for
                non-spawn steps. A callable cannot cross a process boundary, so the
                workflow CLI subprocess lane runs without one.
        """
        self.tools = _bind_shell_owner(tools, user_scope_id, user_role)
        self.callback = callback or (lambda *args: None)
        self.user_scope_id = user_scope_id
        # Resolved from the SCOPE when no name was passed, never substituted: a literal here
        # would also pre-empt the shared rule in assign_declared_identity, arriving truthy so
        # the one place that knows it never gets asked. A workflow started by a tenant whose
        # name is not in the metadata must not run as the owner.
        from vaf.core.account_names import AccountFolderUndecided
        from vaf.core.config import resolve_caller_username
        try:
            self.username = resolve_caller_username(username, user_scope_id)
        except AccountFolderUndecided:
            # No name can be said now. The steps run; one whose tool takes the name asks again
            # (`assign_declared_identity`) and is refused with the reason.
            self.username = None
        # Never injected by the old name list - it has no branch that sets user_role at all,
        # so a workflow step could not be role-aware. None keeps the previous answer: the
        # jail resolves admin-ness from the scope half alone, exactly as before.
        self.user_role = user_role
        self._authorize = authorize

        # Per-step output validation (opt-in). Set by the caller (run_temp) when an agent is
        # available: _validate_step(goal, result, tool, user_intent) -> (fulfilled, retry_hint).
        # Left None elsewhere (persistent/scheduled workflows) → validation simply does not run.
        self._validate_step: Optional[Callable[[str, str, str, str], tuple]] = None
        self._workflow_user_intent: str = ""

        # Run identity. Every lane that builds an engine sets what it knows; the pause
        # branch copies these into the PausedWorkflow record so a paused run can be routed
        # back to the session (and the UI panel) that started it. Initialised here so a lane
        # that forgets one produces an empty string, never an AttributeError.
        self._workflow_name: str = ""
        self._template_id: str = ""
        self._session_id: Optional[str] = None
        self._ui_workflow_id: str = ""

        # Initialize context manager for workflow execution (like main agent)
        from vaf.core.context import ContextManager
        self.context_manager = ContextManager(max_tokens=8192)
    
    def _declared(self) -> bool:
        """Do this run's steps go through the funnel with the declared identity? In a rollback
        mode only the machine owner's and an administrator's runs do not (`identity_for_engine`)."""
        if _identity_is_declared():
            return True
        from vaf.core.tool_dispatch import policy_admin_flag
        return bool(self.user_scope_id) and not policy_admin_flag(self.user_role,
                                                                  self.user_scope_id)

    def _workflow_allowlist_blocks(self) -> str:
        """The account-level workflow allowlist, as a refusal reason or "".

        Mirrors the funnel's account stage, one layer up: exemptions live HERE (no scope
        = machine owner or a direct in-process lane; admins by the shared
        policy_admin_flag rule), the resolver only answers "which template ids for this
        scope". No template id means an ad-hoc run and is never checked - the lever for
        those is the TOOL permission of the lane that builds them. A RAISING registered
        resolver refuses, the same polarity as the tool stage: a registered guard that
        crashed must not quietly become no guard (the harness resolver raises when its
        auth DB cannot be asked).
        """
        template_id = str(getattr(self, "_template_id", "") or "").strip()
        if not template_id:
            return ""
        if not self.user_scope_id:
            return ""
        from vaf.core.tool_dispatch import (PERMISSIONS_UNREADABLE_HINT, policy_admin_flag,
                                            resolve_workflow_allowlist)
        if policy_admin_flag(self.user_role, self.user_scope_id):
            return ""
        try:
            allowed = resolve_workflow_allowlist(self.user_scope_id)
        except Exception:
            return ("The workflow allowlist resolver failed, so this workflow is "
                    f"refused. {PERMISSIONS_UNREADABLE_HINT}")
        if allowed is None or template_id in allowed:
            return ""
        return ("This workflow is not enabled for your account. "
                "An administrator can enable it in user management.")

    @_books_to_the_runs_account
    @_collects_its_spawns
    def execute(
        self,
        steps: List[WorkflowStep],
        variables: Dict[str, Any] = None,
        stop_on_error: bool = True,
        check_stop: Optional[Callable[[], bool]] = None,
        wait_for_subagents: bool = False,
        _preexisting: Any = _NO_SNAPSHOT,
        _completed_prefix: Optional[List[WorkflowStep]] = None,
    ) -> WorkflowResult:
        """
        Execute a workflow with the given steps.

        Args:
            steps: List of workflow steps to execute
            variables: Initial variables (user inputs)
            stop_on_error: Stop workflow on first error (default: True)
            check_stop: Optional callback; if it returns True, workflow aborts (e.g. user clicked Stop).
            wait_for_subagents: when True (synchronous run_temp workflows), heavy sub-agent
                steps run as **killable child processes** and the engine waits for their IPC
                result bounded + stop-aware, instead of running them in-process. This avoids
                the in-process hang and the abandoned-thread-holds-the-LLM-lock problem.
                browser_agent spawns too: the step sets VAF_SPAWN_BROWSER_SUBAGENT, which
                BrowserAgentTool.run reads (standalone browser use stays in-process).
            _completed_prefix: the steps a resumed run already went through (internal,
                handed in by resume_workflow). A pause of this leg writes them in front of
                its own steps, so the record keeps every earlier step's outcome and the
                final resume can still see a failed one.

        Returns:
            WorkflowResult with all outputs and status
        """
        # THE START GATE: which saved workflow templates may this ACCOUNT run. One check
        # at the one place every lane converges - the seven construction sites all end
        # up here, including both resume lanes, so a revocation between pause and resume
        # bites. Checked BEFORE any step runs; ad-hoc runs (empty template id: run_temp,
        # automations with inline steps) are governed by the TOOL permission of the lane
        # that builds them, not by a template id they do not have.
        _wf_blocked = self._workflow_allowlist_blocks()
        if _wf_blocked:
            UI.error(f"  [BLOCKED] {_wf_blocked}")
            return WorkflowResult(
                success=False, outputs={}, final_output=None, steps=steps,
                total_duration=0.0, error=_wf_blocked,
            )

        _reserved = [f"step {i} ({getattr(s, 'tool', '?')}): {problem}"
                     for i, s in enumerate(steps or [], 1)
                     for problem in [reserved_output_problem(getattr(s, "output_name", ""))]
                     if problem]
        if _reserved:
            _msg = "Error: nothing ran, the workflow has steps that cannot run:\n" + "\n".join(
                f"- {line}" for line in _reserved)
            UI.error(f"  [BLOCKED] {_msg}")
            return WorkflowResult(
                success=False, outputs={}, final_output=None, steps=steps,
                total_duration=0.0, error=_msg,
            )

        # Store defaults for use in template resolution (defaults not passed for automations)
        self._workflow_defaults = {}

        start_time = time.time()
        # `variables` should be a mapping, but the LLM sometimes emits a JSON string or a
        # list. `dict(<list>)` raises "dictionary update sequence element #0 has length N;
        # 2 is required" and aborts the whole workflow — coerce defensively so a malformed
        # value degrades to "missing variable" (a clear per-step error) instead of a crash.
        # A string is decoded like a step's arguments (`decode_arguments`): one that is not a
        # JSON object, or nests deeper than `MAX_ARGUMENT_DEPTH` levels, is `{}`: the same
        # limit a step's arguments meet, and text too deep to decode at all is `{}` too.
        # The coerced mapping replaces `variables`, because later readers (the anchoring
        # before every step, the pause record, the debug event) read it, and a string there
        # failed every step with "'str' object has no attribute 'items'".
        _vars = variables or {}
        if isinstance(_vars, str):
            from vaf.core.tool_dispatch import decode_arguments
            _vars, _ = decode_arguments("workflow variables", _vars)
        if not isinstance(_vars, dict):
            _vars = {}
        variables = _vars
        outputs: Dict[str, Any] = dict(_vars)
        # Merge defaults into outputs if not already present
        for key, value in self._workflow_defaults.items():
            if key not in outputs:
                outputs[key] = value

        # ── Built-in temporal variables ────────────────────────────────────────
        # LLM-generated workflows routinely reference {date}/{time}/etc. in step templates
        # (the automation generation prompt even demonstrates `..._{date}.html`), but nothing
        # ever provided a value — so a single placeholder killed the whole run with
        # "Missing variable: 'date'". Seed a fixed set of temporal built-ins here so they
        # ALWAYS resolve. setdefault() means a real user-supplied variable of the same name
        # always wins.
        for _k, _v in _temporal_builtins(self.username).items():
            outputs.setdefault(_k, _v)

        final_output = None
        error = None
        # Ordered record of ACTUAL step results (name, tool, stripped result) for
        # the auto-attach digest below. Deliberately separate from `outputs`,
        # which is polluted with variables, defaults, temporal seeds and the
        # project path - none of which are step data.
        _executed_step_outputs: List[tuple] = []

        # ── Shared Workflow Project Path ───────────────────────────────────────
        # Generate ONE project directory for the entire workflow run. coding_agent
        # steps use it automatically (via auto-inject below) so each step doesn't
        # create its own scattered directory. document_writer receives the arg too
        # but ignores it (its run() writes into the session workspace itself).
        # Also exposed as {workflow_project_path} for use in step templates.
        #
        # A value handed in through `variables` is accepted only when it lies below this
        # run's own Documents/VAF_Projects[/<uid8>] folder: the resume lane hands back the
        # folder of the run it continues, but the variables of a model-built workflow are
        # written by the model, and the folder becomes bash's workspace and the place the
        # temporary-file cleanup walks. It must lie where its name says as well
        # (`folder_where_it_lies`), and so must the account's folder. Anything else is replaced
        # by a fresh folder; if no folder can be made, or the account may not write there, there
        # is none (bash then refuses rather than run elsewhere).
        _workflow_project_path: Optional[str] = None
        _no_project_folder = ("This run has no project folder to save into: it could not be "
                              "made. Name an absolute path, or try again.")
        _named_folder = None
        _supplied_refused = False
        _supplied_path = outputs.pop("workflow_project_path", None)
        try:
            import re as _re
            from vaf.core.account_names import AccountFolderUndecided, account_key
            from vaf.core.session import (NO_CHAT_FOLDER, chat_folder_for_write,
                                          chat_folder_name, folder_where_it_lies)
            from vaf.tools.filesystem import account_reaches
            _docs = os.path.dirname(_projects_root())

            # User-scope prefix + per-chat folder, the same logic as
            # coder._generate_project_directory
            _user_prefix = ""
            _session_folder = ""
            try:
                from vaf.core.subagent_ipc import get_current_session_id as _get_sid2
                _sid2 = _get_sid2()
                if _sid2:
                    _session_folder = chat_folder_name(_sid2)
                    from vaf.core.session import SessionManager as _SM2
                    _s2 = _SM2().load(_sid2)
                    _uid2 = (_s2.metadata or {}).get("user_scope_id", "")
                    if _uid2:
                        from vaf.core.session import former_account_folder as _former
                        _user_prefix = _former(_uid2, _session_folder) or account_key(_uid2)
            except AccountFolderUndecided:
                raise
            except Exception:
                pass
            if not _user_prefix and self.user_scope_id:
                _user_prefix = account_key(self.user_scope_id)

            _user_root = os.path.join(_docs, "VAF_Projects", *(p for p in (_user_prefix,) if p))
            # Its real path, or None where the folder is not where its name says.
            _supplied_real = None
            if isinstance(_supplied_path, str) and _supplied_path.strip():
                _own_root = folder_where_it_lies(_user_root)
                _supplied_real = folder_where_it_lies(os.path.expanduser(_supplied_path))
                if _own_root is None or _supplied_real is None or not _strictly_inside(
                        str(_own_root), str(_supplied_real)):
                    _supplied_real = None
            if _supplied_real is not None:
                _named_folder = str(_supplied_real)
            else:
                if _supplied_path:
                    _supplied_refused = True
                    UI.event("Workflow", "  [INFO] Ignoring a workflow_project_path outside this "
                             "run's project folder; using a fresh one.", style="dim")
                _proj_root = os.path.join(_user_root, *(p for p in (_session_folder,) if p))
                # Derive a clean directory name from the workflow name
                _wf_label = getattr(self, "_workflow_name", "") or "Workflow"
                _wf_dir = _re.sub(r'[^a-zA-Z0-9 _-]', '', _wf_label).strip()[:40] or "Workflow"
                _named_folder = os.path.join(_proj_root, _wf_dir)
            # The account is asked about the folder's real path, and the folder is made by its
            # name: `chat_folder_for_write` judges every level of it, so no folder is made or
            # used behind a link, an administrator's run included. The one it answers must be
            # the one the account was asked about.
            _judged = os.path.realpath(_named_folder)
            if not account_reaches(_judged, user_scope_id=self.user_scope_id,
                                   user_role=self.user_role, mode="write"):
                raise PermissionError("the project folder is not one this account may write")
            _made = chat_folder_for_write(_named_folder)
            if os.path.normcase(_made) != os.path.normcase(_judged):
                raise PermissionError("the project folder was replaced while it was looked up")
            _workflow_project_path = _made
            outputs["workflow_project_path"] = _workflow_project_path
        except AccountFolderUndecided as _undecided:
            _workflow_project_path, _no_project_folder = None, str(_undecided)
        except Exception:
            _workflow_project_path = None
            if _named_folder and folder_where_it_lies(_named_folder) is None:
                _no_project_folder = NO_CHAT_FOLDER

        # The script/scratch files already here when the run starts: kept by the cleanup, so a
        # run pointed at an existing project does not delete the user's own code. A resumed run
        # carries the snapshot of its FIRST start (``_preexisting``), not a fresh one over the
        # files the pre-pause steps wrote.
        if _preexisting is _NO_SNAPSHOT:
            _preexisting_files = snapshot_intermediates(_workflow_project_path)
        else:
            _preexisting_files = None if _preexisting is None else tuple(_preexisting)
        if _preexisting_files is None:
            UI.event("Workflow", "  [INFO] The project folder could not be read completely; "
                     "this run's temporary files will not be cleaned up.", style="dim")

        # Don't show "Starting workflow" message - will show Step 1/N instead
        
        # Get workflow-level debug logger
        workflow_debug_lg = None
        try:
            from vaf.core.subagent_debug import get_subagent_logger_from_env
            workflow_debug_lg = get_subagent_logger_from_env()
            if workflow_debug_lg:
                workflow_debug_lg.event("workflow_execute_start",
                                       workflow_name=getattr(self, "_workflow_name", ""),
                                       num_steps=len(steps),
                                       variables=list(variables.keys()) if variables else [])
        except Exception:
            pass

        # Bounded execution: a single tool/sub-agent call may never block the
        # worker forever. Pick a wall-clock timeout (sub-agents get more) and poll
        # the user's Stop flag during the call so a hung step can't freeze the
        # backend and the Stop button works mid-step. See vaf/core/bounded_run.py.
        # Loop-invariant, hoisted: recomputing these per step answered the same
        # question once per retry for no gain.
        from vaf.core.bounded_run import is_abort_sentinel, is_self_supervised
        from vaf.core.config import Config as _CfgTO
        from vaf.core.tool_dispatch import ToolCaller, run_tool_bounded
        # As a WORKFLOW STEP, browser_agent must be BOUNDED: it runs in-process and
        # blocks the workflow, so leaving it unbounded lets a hung browser freeze the
        # whole workflow (and the main agent waiting on it). It gets a generous budget
        # (browser_timeout_seconds) + its own _stop_monitor/max_steps. Only the
        # workflow orchestrators stay self-supervised here (they are never steps in
        # practice). Standalone browser_agent (via execute_tool) stays self-supervised.
        # The exempt set this lane uses, as a value rather than a branch - it is one of
        # the three arguments run_tool_bounded takes precisely so a second caller does
        # not have to reimplement execution control.
        _workflow_self_supervised = frozenset(
            n for n, t in self.tools.items() if is_self_supervised(t)) - {"browser_agent"}
        _stop_poll = float(_CfgTO.get("tool_stop_poll_seconds", 0.5))

        # THE FUNNEL for non-spawn steps: one ToolCaller, built once per run, carrying
        # this lane's differences as arguments. Every step through it gets the hard
        # policy block, the account allowlist and the embedder's authorizer - the three
        # questions this lane never asked before. gate_enabled=False is this lane's
        # standing state (tool_dispatch documents it: taking that away is a separate
        # decision); with the gate off, an authorizer's ask() degrades to no opinion -
        # only deny() binds here. No on_event: this lane reports through its own
        # callback protocol. No source: the engine has none; channel-ness rides the
        # session-id prefix.
        # Built CONDITIONALLY: under the rollback modes (workflow_identity_injection =
        # legacy/off) the funnel is not even constructed for the machine owner's and the
        # administrators' runs - the rollback restores the ENTIRE pre-C2 lane, name-list
        # identity and absence of per-step policy alike. Nobody else's run takes it: what
        # an admin took away from an account has to hold in every mode.
        # The legacy lane retires after the funnel lane has survived one released
        # version with the policy stages on and no rollback report.
        _use_funnel = self._declared()
        caller = None
        if _use_funnel:
            _sess = getattr(self, "_session_id", None)
            if not _sess:
                try:
                    from vaf.core.subagent_ipc import get_current_session_id
                    _sess = get_current_session_id()
                except Exception:
                    _sess = None
            caller = ToolCaller(
                self.tools,
                user_scope_id=self.user_scope_id,
                username=self.username,
                user_role=self.user_role,
                session_id=_sess,
                gate_enabled=False,
                max_result_chars=None,   # step outputs are chained into later steps
                timeout_for=_workflow_step_timeout,
                self_supervised=_workflow_self_supervised,
                stop_check=check_stop,
                poll=_stop_poll,
                authorize=self._authorize,
            )

        # While-loop with manual index to support on_success/on_failure jumps.
        # Infinite-loop guard: allow at most len(steps) * 3 iterations.
        _step_idx = 0          # 0-based current step index
        _jump_count = 0        # tracks non-sequential advances
        _max_jumps = len(steps) * 3

        while _step_idx < len(steps):
            if _jump_count > _max_jumps:
                UI.error(f"  [FAIL] Workflow aborted: too many step jumps (possible infinite loop). Limit={_max_jumps}")
                error = "Workflow aborted: too many step jumps (possible infinite loop)"
                break

            # User requested stop (e.g. Stop button in Web UI)
            if check_stop and check_stop():
                UI.event("System", "Workflow stopped by user", style="warning")
                error = "Stopped by user"
                break

            step = steps[_step_idx]
            i = _step_idx + 1   # 1-based display index (matches original)
            step_start = time.time()
            step.status = StepStatus.RUNNING

            # Debug log step start
            if workflow_debug_lg:
                workflow_debug_lg.event("workflow_step_start", step_index=i, step_tool=step.tool,
                                       step_description=step.description[:100] if step.description else "")

            # Check condition if specified
            if step.condition and not self._evaluate_condition(step.condition, outputs):
                step.status = StepStatus.SKIPPED
                self.callback("skip", step, i, len(steps))
                UI.event("Workflow", f"Step {i}/{len(steps)}: {step.tool} [Skipped]", style="dim")
                if workflow_debug_lg:
                    workflow_debug_lg.event("workflow_step_skipped", step_index=i, step_tool=step.tool)
                _step_idx += 1
                continue

            # Progress callback
            try:
                from vaf.core.log_helper import append_domain_log
                append_domain_log("webui", f"[engine.execute] BEFORE_CALLBACK step={i}/{len(steps)} tool={step.tool}")
            except Exception:
                pass
            self.callback("start", step, i, len(steps))

            # Show workflow progress (like "Step 1/2" display)
            step_desc = step.description if step.description else step.tool
            UI.event(f"Step {i}/{len(steps)}", step_desc, style="bold cyan")
            
            # Check if tool exists
            if step.tool not in self.tools:
                step.status = StepStatus.FAILED
                step.error = f"Tool not found: {step.tool}"
                error = step.error
                UI.error(f"  → {step.error}")

                if stop_on_error and not step.optional and not step.on_failure:
                    break
                _step_idx = self._branch_step(_step_idx, step, steps, outputs, error)
                _jump_count += 1
                continue
            
            # Build tool args (prefer args_template to avoid fragile JSON templating)
            # Get defaults from workflow template if available
            defaults = getattr(self, '_workflow_defaults', {})
            try:
                _trace = None
                if step.tool == "coding_agent":
                    available_vars = list(outputs.keys())

                    def _trace(key, before, after, _vars=available_vars):
                        # Debug: show the variable resolution of coding_agent's task
                        if key != "task":
                            return
                        UI.event("System", f"Resolving variables in {step.tool} task parameter...", style="dim")
                        if _vars:
                            UI.event("System", f"Available variables: {', '.join(_vars)}", style="dim")
                        template_preview = before[:200] + "..." if len(before) > 200 else before
                        UI.event("System", f"Template (before): {template_preview}", style="dim")
                        resolved_preview = after[:300] + "..." if len(after) > 300 else after
                        UI.event("System", f"Resolved task (first 300 chars): {resolved_preview}", style="dim")
                        for var_name in _vars:
                            var_size = len(str(outputs.get(var_name, "")))
                            UI.event("System", f"  Variable '{var_name}': {var_size} chars", style="dim")

                args = build_step_args(
                    step.tool, step.input_template, step.args_template,
                    lambda text: self._resolve_template(text, outputs, defaults),
                    trace=_trace,
                )
            except (KeyError, StepArgsRefused) as e:
                # A refused input fails this step only, so optional/on_failure still apply.
                # The tool did not run in this attempt: a result left from an earlier pass
                # over this step (a branch can revisit it) is not this attempt's, and the
                # progress callback gets the terminal event its "start" is waiting for.
                step.status = StepStatus.FAILED
                step.error = str(e) if isinstance(e, StepArgsRefused) else f"Missing variable: {e}"
                step.result = None
                step.duration = time.time() - step_start
                error = step.error
                UI.error(f"  → {step.error}")
                # An observer that fails on this event must not take the recovery below
                # (optional, on_failure) with it, and neither may a logging handler that fails
                # on the warning about it.
                try:
                    self.callback("error", step, i, len(steps))
                except Exception as cb_exc:
                    try:
                        _log.warning("workflow progress callback failed on a refused step: %s",
                                     cb_exc)
                    except Exception:
                        pass
                if stop_on_error and not step.optional and not step.on_failure:
                    break
                _step_idx = self._branch_step(_step_idx, step, steps, outputs, error)
                _jump_count += 1
                continue
            
            # Execute the tool
            try:
                tool = self.tools[step.tool]

                # ═══════════════════════════════════════════════════════════════
                # CONTEXT MANAGEMENT: Truncate large inputs before passing to tools
                # ═══════════════════════════════════════════════════════════════
                # For tools that accept large text inputs (like coding_agent),
                # truncate very large variable values to prevent context overflow.
                # Exceptions: write_file "content" must NOT be truncated (full documents).
                MAX_INPUT_SIZE = 5000  # Max chars per input parameter
                NO_TRUNCATE = (("write_file", "content"),)  # Full content required
                args_snapshot = {k: v for k, v in args.items()}  # Snapshot for retry
                
                for key, value in args.items():
                    if (step.tool, key) in NO_TRUNCATE:
                        continue
                    if isinstance(value, str) and len(value) > MAX_INPUT_SIZE:
                        truncated = value[:MAX_INPUT_SIZE] + f"\n\n[... {len(value) - MAX_INPUT_SIZE} more characters truncated to prevent context overflow ...]"
                        UI.event("Workflow", f"  [INFO] Truncated {key} input: {len(value)} → {MAX_INPUT_SIZE} chars", style="dim")
                        args[key] = truncated
                
                # ── Variable Anchoring: pin original vars to every sub-agent task ──
                # Prevents "Stille Post" (telephone game) — original workflow variables
                # are injected as IMMUTABLE DESIGN PILLARS so later steps can't drift.
                _ANCHOR_TOOLS = {"coding_agent", "research_agent", "document_writer", "librarian_agent"}
                _orig_vars = {k: v for k, v in (variables or {}).items()}
                if step.tool in _ANCHOR_TOOLS and _orig_vars and "task" in args:
                    _anchor_lines = "\n".join(
                        f"  {k}: {str(v)[:150]}" for k, v in _orig_vars.items()
                    )
                    _correction_hint = getattr(step, '_assert_correction', None)
                    _correction_block = (
                        f"\n\n[CORRECTION REQUIRED — Previous attempt failed]\n"
                        f"{_correction_hint}"
                        if _correction_hint else ""
                    )
                    args["task"] = (
                        f"## IMMUTABLE DESIGN PILLARS — DO NOT DEVIATE FROM THESE\n"
                        f"{_anchor_lines}\n\n"
                        f"## STRICT FACTUAL DATA POLICY\n"
                        f"NEVER invent, guess, or hallucinate specific facts (names, IDs, dates, numbers, companies).\n"
                        f"If a specific fact cannot be confirmed via search results or tool output:\n"
                        f"  Write exactly: [DATA NOT FOUND: <what was not found>]\n"
                        f"A short accurate output is always better than a longer hallucinated one.\n\n"
                        f"---\n\n"
                        + args["task"]
                        + _correction_block
                    )

                # Correction hint for non-anchor validatable tools (document_agent, browser_agent):
                # the anchor block above only injects for anchor tools. Append the previous-attempt
                # correction to whichever primary instruction arg the tool uses, so a validation
                # retry actually carries the fix forward.
                _corr_hint = getattr(step, '_assert_correction', None)
                if _corr_hint and step.tool in VALIDATABLE_TOOLS and step.tool not in _ANCHOR_TOOLS:
                    for _ck in ("task", "input", "prompt", "instruction"):
                        if isinstance(args.get(_ck), str):
                            args[_ck] = (
                                args[_ck]
                                + f"\n\n[CORRECTION REQUIRED — Previous attempt did not fulfil the goal]\n{_corr_hint}"
                            )
                            break

                # ── Auto-attach previous step results (weak-model safety net) ──
                # The {output_name} substitution only helps when the step AUTHOR
                # referenced prior outputs in the template. A weak model reliably
                # NAMES outputs but never references them - live incident: the
                # final coding_agent step said "use the results from the previous
                # searches" in prose, no placeholder anywhere, so the coder
                # received zero data and (correctly, per the factual-data policy)
                # rendered [DATA NOT FOUND] into every field of the deliverable.
                # For task-consuming agent steps whose template references NO
                # prior step output, attach a bounded digest of what the
                # workflow has actually produced so far. Saved templates author
                # real placeholders and are therefore never touched by this.
                # The set is every agent tool whose primary arg is a free-text
                # `task` (builders AND analyzers - a librarian step saying
                # "analysiere die Datei von vorher" has the same hole).
                # research_agent stays OUT deliberately: its primary arg is a
                # short `topic` query - bolting result data onto it would
                # pollute the search profile, and its job is to PRODUCE data,
                # not consume it.
                _DIGEST_TOOLS = {"coding_agent", "document_writer", "document_agent",
                                 "librarian_agent", "browser_agent"}
                if step.tool in _DIGEST_TOOLS and _executed_step_outputs:
                    _tmpl_text = str(step.input_template or "") + " " + " ".join(
                        str(v) for v in (step.args_template or {}).values()
                    )
                    _references_prior = any(
                        ("{" + _n + "}") in _tmpl_text for _n, _t, _r in _executed_step_outputs
                    )
                    _instr_key = next((k for k in ("task", "input", "prompt", "instruction")
                                       if isinstance(args.get(k), str)), None)
                    if not _references_prior and _instr_key:
                        _PER_RESULT_CAP, _TOTAL_CAP = 3000, 9000
                        _parts, _used = [], 0
                        for _n, _t, _r in _executed_step_outputs:
                            _r = (str(_r or "")).strip()
                            if not _r:
                                continue
                            _r = _r[:_PER_RESULT_CAP]
                            if _used + len(_r) > _TOTAL_CAP:
                                _r = _r[: max(0, _TOTAL_CAP - _used)]
                            if not _r:
                                break
                            _parts.append(f"### {_n} (from tool '{_t}')\n{_r}")
                            _used += len(_r)
                        if _parts:
                            args[_instr_key] = (
                                str(args[_instr_key])
                                + "\n\n## RESULTS FROM PREVIOUS WORKFLOW STEPS (auto-attached)\n"
                                + "These are the actual outputs of the steps that already ran. "
                                + "Use them as your input data where relevant - do not re-gather "
                                + "what is already here, and do not invent values that are "
                                + "missing from it:\n\n"
                                + "\n\n".join(_parts)
                            )
                            UI.event(
                                "Workflow",
                                f"  [INFO] Auto-attached {len(_parts)} previous step result(s) to {step.tool}",
                                style="dim",
                            )

                # Snapshot outputs before tool execution (for retry on failure)
                outputs_snapshot = {k: v for k, v in outputs.items()}
                
                # Run the tool with retry logic (like main agent)
                #
                # NOTE: Some tools (e.g. research_agent) use Rich Live/ANSI animations.
                # When running inside the workflow engine, those animations can spam the
                # output because workflow execution isn't always a "true" interactive TTY.
                # We set an env flag so tools can gracefully switch to a non-Live mode.
                prev_in_workflow = os.environ.get("VAF_IN_WORKFLOW")
                os.environ["VAF_IN_WORKFLOW"] = "1"

                # Sub-agent debug logging context for in-workflow sub-agent tools.
                # These tools may run in-process (not via `subagent run`), so we set
                # VAF_AGENT_TYPE/VAF_TASK_ID here to enable per-run logs.
                prev_agent_type = os.environ.get("VAF_AGENT_TYPE")
                prev_task_id = os.environ.get("VAF_TASK_ID")
                prev_in_subagent_term = os.environ.get("VAF_IN_SUBAGENT_TERMINAL")

                def _restore_subagent_step_env(
                    _pa=prev_agent_type, _pt=prev_task_id, _ps=prev_in_subagent_term
                ):
                    """Exception-safe restore of the per-step sub-agent env vars.

                    The normal restore below (after the retry loop) is NOT in a finally, so
                    a step that raises (context-error after max retries, or any re-raise)
                    used to skip it — leaking VAF_IN_SUBAGENT_TERMINAL=1 into this
                    LONG-LIVED process. A leaked flag makes every later coding_agent call
                    run IN-PROCESS inside the chat turn (coder.py checks it to detect a
                    subagent child), serializing the whole session behind a minutes-long
                    tool call instead of spawning the async child process.
                    """
                    for _k, _v in (
                        ("VAF_AGENT_TYPE", _pa),
                        ("VAF_TASK_ID", _pt),
                        ("VAF_IN_SUBAGENT_TERMINAL", _ps),
                    ):
                        if _v is None:
                            os.environ.pop(_k, None)
                        else:
                            os.environ[_k] = _v
                prev_spawn_browser = os.environ.get("VAF_SPAWN_BROWSER_SUBAGENT")
                subagent_step_task_id = None
                is_subagent_tool = step.tool in SUBAGENT_STEP_TOOLS
                # In wait-mode these heavy sub-agents run as KILLABLE CHILD PROCESSES
                # (spawn → IPC wait), not in-process. document_agent is spawnable too (it
                # isn't in is_subagent_tool, so it already spawns). browser_agent only spawns
                # when opted-in via VAF_SPAWN_BROWSER_SUBAGENT (set below) so standalone
                # browser usage stays in-process.
                _spawnable = step.tool in SPAWNABLE_STEP_TOOLS
                _spawn_and_wait = bool(wait_for_subagents) and _spawnable
                if _spawn_and_wait and step.tool == "browser_agent":
                    # Tell BrowserAgentTool.run to spawn a killable child process for this step.
                    os.environ["VAF_SPAWN_BROWSER_SUBAGENT"] = "1"
                    os.environ.pop("VAF_IN_SUBAGENT_TERMINAL", None)
                if is_subagent_tool:
                    subagent_step_task_id = f"{step.tool}-{i}-{str(uuid.uuid4())[:6]}"
                    os.environ["VAF_AGENT_TYPE"] = step.tool
                    os.environ["VAF_TASK_ID"] = subagent_step_task_id
                    if _spawn_and_wait:
                        # WAIT-MODE: force a child-process spawn (do NOT run in-process).
                        os.environ.pop("VAF_IN_SUBAGENT_TERMINAL", None)
                    else:
                        # Legacy in-process path: prevent nested terminal spawning.
                        if os.environ.get("VAF_IN_SUBAGENT_TERMINAL", "").strip().lower() not in ("1", "true", "yes"):
                            os.environ["VAF_IN_SUBAGENT_TERMINAL"] = "1"
                    try:
                        from vaf.core.subagent_debug import get_subagent_logger_from_env
                        lg = get_subagent_logger_from_env()
                        if lg:
                            lg.event(
                                "workflow_subagent_step_start",
                                workflow_name=getattr(self, "_workflow_name", ""),
                                step_index=i,
                                total_steps=len(steps),
                            )
                    except Exception:
                        pass
                
                # User isolation. Two ways to decide WHICH tools get the caller's identity,
                # chosen by the same key that decides whether this lane has one at all
                # (workflow_identity_injection) - both halves are the same question.
                #
                # "declared": read each tool's BaseTool.identity_kwargs, exactly as the chat
                # dispatcher does. Measured against the name list below over all 132 tool
                # classes: 41 identical, 48 gain, and - the number that matters - ZERO lose.
                # The migration is purely additive. Among the gains: every filesystem tool,
                # the GitHub tools, browser_agent, the skill and automation tools, and
                # send_mail, which today gets scope and username but never the ROLE.
                #
                # "legacy": the hardcoded name list, kept byte-for-byte. It is not dead code
                # while it is the default, and it is the rollback.
                def _inject_declared_identity(tool_name: str, a: Dict[str, Any]) -> None:
                    from vaf.core.tool_dispatch import assign_declared_identity
                    tool = self.tools.get(tool_name)
                    if tool is None:
                        return
                    assign_declared_identity(
                        tool, a,
                        user_scope_id=self.user_scope_id,
                        username=self.username,
                        user_role=getattr(self, "user_role", None),
                    )

                def _drop_step_identity(tool_name: str, a: Dict[str, Any]) -> None:
                    """The rollback lane assigns only what its name list knows, so a step's
                    OWN value for an identity key the tool declares would reach the tool: a
                    chat to report into, a role a background run's report binds. Removed
                    before the name list runs (it then sets what it sets, and a key it does
                    not set stays absent, as in this lane before): identity never comes from
                    a step. A tool that needs a chat then has none and says so. Kept out of
                    _inject_user_scope, whose legacy branch is the measured rollback."""
                    if self._declared():
                        return
                    from vaf.core.tool_dispatch import IDENTITY_KEYS
                    _tool = self.tools.get(tool_name)
                    for _key in (getattr(_tool, "identity_kwargs", ()) or ()):
                        if _key in IDENTITY_KEYS:
                            a.pop(_key, None)

                def _inject_user_scope(tool_name: str, a: Dict[str, Any]) -> None:
                    if self._declared():
                        _inject_declared_identity(tool_name, a)
                        return
                    if self.user_scope_id is not None or self.username:
                        if tool_name in ("memory_save", "memory_search"):
                            a["user_scope_id"] = self.user_scope_id
                        elif tool_name == "update_user_identity":
                            a["username"] = self.username
                        elif tool_name in ALL_SEND_TOOLS or tool_name == "send_to_user":
                            a["username"] = self.username
                            a["user_scope_id"] = self.user_scope_id
                        elif tool_name == "schedule_reminder":
                            a["username"] = self.username
                            a["user_scope_id"] = self.user_scope_id
                        elif tool_name in ("find_whatsapp_messages", "read_whatsapp_chat", "whatsapp_call"):
                            a["username"] = self.username
                            a["user_scope_id"] = self.user_scope_id
                        elif tool_name in ("list_contacts", "get_contact", "create_contact", "update_contact", "delete_contact"):
                            a["username"] = self.username
                            a["user_scope_id"] = self.user_scope_id
                        elif tool_name in ("inbox", "read_mail", "find_mail", "mark_mail_answered", "label_mail", "list_email_accounts", "send_mail", "reply_mail", "forward_mail", "archive_mail", "delete_mail"):
                            a["username"] = self.username
                            a["user_scope_id"] = self.user_scope_id
                        elif tool_name in ("add_automation_note", "add_automation_todo", "list_automation_notes", "list_automation_todos", "delete_automation_note", "delete_automation_todo"):
                            a["user_scope_id"] = self.user_scope_id
                        elif tool_name in ("list_calendar_events", "create_calendar_event", "update_calendar_event", "delete_calendar_event"):
                            a["username"] = self.username
                            a["user_scope_id"] = self.user_scope_id
                        elif tool_name == "python_sandbox":
                            # Per-user container workdir; direct assignment so a
                            # model-authored step arg can never spoof the scope
                            # (mirrors the agent dispatcher, agent.py execute_tool).
                            a["user_scope_id"] = self.user_scope_id
                        elif tool_name in ("use_skill", "read_skill"):
                            # Skill visibility is a REAL gate (skills_registry.is_skill_visible_to_user),
                            # and an ABSENT user_scope_id reads as "admin" there - so a workflow step
                            # that carries no scope could open another tenant's private skill. Every
                            # other gate in this list protects data; this one protected nothing because
                            # the tool was simply never listed.
                            # Partial by construction: three of the seven engine construction sites pass
                            # no identity at all (execute_workflow among them), so those still resolve to
                            # admin. That gap is not skill-specific and is closed where identity is
                            # supplied, not here.
                            a["user_scope_id"] = self.user_scope_id
                            if tool_name == "read_skill":
                                a["username"] = self.username

                # Retry logic for context errors (like main agent)
                max_retries = 3
                retry_count = 0
                result = None

                # Still needed by the spawn branch below, which waits OFF the funnel and so
                # must be handed the step tool's own budget explicitly: by name alone a
                # spawned browser_agent step fell to the generic 120 s instead of its 1800.
                from vaf.core.bounded_run import tool_budget_seconds
                _step_timeout = _workflow_step_timeout(
                    step.tool, default=tool_budget_seconds(tool, args))

                while retry_count < max_retries:
                    # Route file-producing steps into the shared project dir. Inside the
                    # retry loop (idempotent) so a context-error retry keeps the routing.
                    # All branches: paths are args plumbing, not identity.
                    if not _inject_workflow_paths(step.tool, args, _workflow_project_path):
                        result = f"Tool Error: {_no_project_folder}"
                        break
                    # Nobody confirmed a step, and only the funnel may say otherwise: a
                    # step's own `_call_confirmed` (model-written, or an earlier step's
                    # output) is removed before ANY branch, the spawn and the legacy lane
                    # call the tool without the funnel (a model-written `_call_confirmed:
                    # true` passed python_exec's grant check in the legacy lane).
                    from vaf.core.tool_dispatch import CALL_CONFIRMATION_KEYS
                    for _key in CALL_CONFIRMATION_KEYS:
                        args.pop(_key, None)
                    try:
                        if _spawn_and_wait:
                            # Spawn the sub-agent as a killable child process (returns
                            # [SUBAGENT_ASYNC:id] fast), then wait for its IPC result bounded
                            # + stop-aware. Isolated → no in-process hang, and no abandoned
                            # thread can hold the main agent's LLM lock.
                            # Stays OFF the funnel (spawn + IPC wait, not a tool run), so it
                            # needs the identity injection in BOTH modes, and it asks whether
                            # the account may use the tool itself, with the funnel's own
                            # question. NAMED BOUNDARY: the declarative policy and an
                            # embedder's authorizer are not asked here.
                            from vaf.core.tool_dispatch import account_refusal
                            _refused = account_refusal(
                                step.tool, self.user_scope_id,
                                getattr(self, "user_role", None), tool=tool)
                            if _refused:
                                result = f"Security Error: {_refused}"
                            else:
                                _drop_step_identity(step.tool, args)
                                _inject_user_scope(step.tool, args)
                                _spawn_out = tool.run(**args)
                                result = self._await_subagent(
                                    _spawn_out, step.tool, check_stop, _step_timeout, _stop_poll,
                                )
                        elif _use_funnel:
                            # THE FUNNEL: policy, account allowlist, authorizer; declared
                            # identity is assigned inside the pipeline; args are copied
                            # inside, so this dict stays clean for the retry snapshot.
                            result = caller.execute(step.tool, args)
                        else:
                            # The pre-C2 lane, VERBATIM: the shipped rollback
                            # (workflow_identity_injection = legacy/off), minus a step's
                            # own identity values and its own confirmation (above).
                            _drop_step_identity(step.tool, args)
                            _inject_user_scope(step.tool, args)
                            result = run_tool_bounded(
                                tool, args, tool_name=step.tool,
                                timeout_for=_workflow_step_timeout,
                                self_supervised=_workflow_self_supervised,
                                stop_check=check_stop,
                                poll=_stop_poll,
                            )
                        
                        # A FAILED answer that names the context is an overflow (like the
                        # main agent). Only a failure is re-run: a successful answer that
                        # merely mentions a context size (a file, a message that was sent)
                        # did its work, and running a send step again sends it again.
                        result_str = str(result)
                        is_context_error_in_result = _step_answer_failed(tool, result) and ((
                            "context" in result_str.lower() and
                            ("exceed" in result_str.lower() or "size" in result_str.lower() or "token" in result_str.lower())
                        ) or (
                            "400" in result_str and "context" in result_str.lower()
                        ))
                        
                        # If context error in result, retry with more aggressive truncation
                        if is_context_error_in_result:
                            retry_count += 1
                            if retry_count < max_retries:
                                UI.event("Workflow", f"  [RETRY {retry_count}/{max_retries}] Context overflow in result, truncating inputs...", style="warning")
                                
                                # Restore args from snapshot
                                args = {k: v for k, v in args_snapshot.items()}
                                
                                # More aggressive truncation on retry (like main agent's aggressive compression)
                                new_max = MAX_INPUT_SIZE // (retry_count + 1)
                                for key, value in args.items():
                                    if isinstance(value, str) and len(value) > new_max:
                                        args[key] = value[:new_max] + f"\n\n[... {len(value) - new_max} more characters truncated (retry {retry_count}) ...]"
                                        UI.event("Workflow", f"  [RETRY] Aggressively truncated {key}: {len(value)} → {new_max} chars", style="dim")
                                
                                # Restore outputs from snapshot before retry
                                outputs = {k: v for k, v in outputs_snapshot.items()}
                                
                                # Continue retry loop
                                continue
                            # Retries exhausted: leave the retry loop with the last failure
                            # answer. The step outcome below books it FAILED and applies
                            # stop_on_error, optional and on_failure like any failed step.
                            break

                        # Success - exit retry loop
                        break
                        
                    except Exception as e:
                        error_str = str(e).lower()
                        # Check if it's a context size error (like main agent handles 500)
                        is_context_error = (
                            "context" in error_str and 
                            ("exceed" in error_str or "size" in error_str or "token" in error_str)
                        ) or (
                            hasattr(e, 'response') and 
                            hasattr(e.response, 'status_code') and 
                            e.response.status_code == 500 and
                            "context" in str(e.response.text or "").lower()
                        )
                        
                        if is_context_error:
                            retry_count += 1
                            if retry_count < max_retries:
                                # Restore from snapshot and truncate more aggressively (like main agent)
                                UI.event("Workflow", f"  [RETRY {retry_count}/{max_retries}] Context overflow detected, truncating inputs...", style="warning")
                                
                                # Restore args from snapshot
                                args = {k: v for k, v in args_snapshot.items()}
                                
                                # More aggressive truncation on retry (like main agent's aggressive compression)
                                new_max = MAX_INPUT_SIZE // (retry_count + 1)
                                for key, value in args.items():
                                    if isinstance(value, str) and len(value) > new_max:
                                        args[key] = value[:new_max] + f"\n\n[... {len(value) - new_max} more characters truncated (retry {retry_count}) ...]"
                                        UI.event("Workflow", f"  [RETRY] Aggressively truncated {key}: {len(value)} → {new_max} chars", style="dim")
                                
                                # Restore outputs from snapshot before retry
                                outputs = {k: v for k, v in outputs_snapshot.items()}
                                
                                continue
                            else:
                                # Max retries reached — restore the step env BEFORE raising
                                # (the normal restore below is skipped on an exception exit).
                                if is_subagent_tool:
                                    _restore_subagent_step_env()
                                raise Exception(f"Context size error after {max_retries} retries: {e}")
                        else:
                            # Not a context error - re-raise immediately (env restored first,
                            # or VAF_IN_SUBAGENT_TERMINAL=1 leaks into the long-lived process).
                            if is_subagent_tool:
                                _restore_subagent_step_env()
                            raise
                
                # Sub-agent step end (result summary only)
                if is_subagent_tool:
                    try:
                        from vaf.core.subagent_debug import get_subagent_logger_from_env, summarize_result
                        lg = get_subagent_logger_from_env()
                        if lg:
                            lg.event(
                                "workflow_subagent_step_end",
                                ok=True,
                                workflow_name=getattr(self, "_workflow_name", ""),
                                step_index=i,
                                total_steps=len(steps),
                                **summarize_result(result),
                            )
                    except Exception:
                        pass

                # Cleanup environment variable (after while loop)
                if prev_in_workflow is None:
                    os.environ.pop("VAF_IN_WORKFLOW", None)
                else:
                    os.environ["VAF_IN_WORKFLOW"] = prev_in_workflow

                # Restore sub-agent debug env vars (avoid leaking into other tools)
                if is_subagent_tool:
                    if prev_agent_type is None:
                        os.environ.pop("VAF_AGENT_TYPE", None)
                    else:
                        os.environ["VAF_AGENT_TYPE"] = prev_agent_type
                    if prev_task_id is None:
                        os.environ.pop("VAF_TASK_ID", None)
                    else:
                        os.environ["VAF_TASK_ID"] = prev_task_id
                    if prev_in_subagent_term is None:
                        os.environ.pop("VAF_IN_SUBAGENT_TERMINAL", None)
                    else:
                        os.environ["VAF_IN_SUBAGENT_TERMINAL"] = prev_in_subagent_term

                # Restore the browser-spawn opt-in flag (set for a browser_agent step above).
                if prev_spawn_browser is None:
                    os.environ.pop("VAF_SPAWN_BROWSER_SUBAGENT", None)
                else:
                    os.environ["VAF_SPAWN_BROWSER_SUBAGENT"] = prev_spawn_browser

                # ═══════════════════════════════════════════════════════════════
                # ASYNC SUB-AGENT HANDLING: Pause workflow and yield control
                # ═══════════════════════════════════════════════════════════════
                # If a step started a sub-agent task, save state and return immediately
                # The workflow will be resumed when the sub-agent finishes. Only a task
                # this run started and the queue holds counts (delegated_task): a marker
                # in a step's text alone would pause the run on a task nobody runs.
                from vaf.core.subagent_ipc import in_automation_run
                from vaf.core.subagent_spawn import delegated_task
                result_str_check = str(result) if result else ""
                _delegated = delegated_task(result_str_check)

                # In an automation the step waits instead: nobody could go on with a paused run
                # of it, whose record names no chat. The call itself went through the funnel
                # above, so the account's tool permissions were asked.
                if _delegated is not None and in_automation_run():
                    result = self._await_subagent(
                        result, step.tool, check_stop, _step_timeout, _stop_poll)
                    _delegated = None

                if _delegated is not None:
                    task_id, agent_type = _delegated
                    
                    # Generate workflow ID for tracking
                    workflow_id = str(uuid.uuid4())[:8]
                    
                    UI.event("Workflow", f"  ⏸️  Pausing workflow - {agent_type} [Task: {task_id}] running in background", style="cyan")
                    UI.info(f"  💡 You can continue using the main agent. Workflow will resume automatically.")
                    
                    from vaf.core.subagent_ipc import get_ipc, PausedWorkflow
                    
                    # Serialize current state
                    # The steps of earlier legs first (_completed_prefix), so a run
                    # paused a second time still carries their outcomes.
                    _prefix = list(_completed_prefix or ())
                    steps_data = []
                    for s in _prefix + list(steps):
                        steps_data.append({
                            'tool': s.tool,
                            'input_template': s.input_template,
                            'output_name': s.output_name,
                            'description': s.description,
                            'optional': s.optional,
                            'condition': s.condition,
                            'args_template': s.args_template,
                            'on_success': s.on_success,
                            'on_failure': s.on_failure,
                            'validate': s.validate,
                            'status': s.status.value,
                            'result': s.result,
                            'error': s.error,
                            'duration': s.duration,
                        })
                    
                    # Save paused workflow state
                    # Ownership: a record without a session cannot be routed back to the run
                    # that created it, and used to be wiped wholesale on a session switch.
                    _sess = getattr(self, '_session_id', None)
                    if not _sess:
                        try:
                            from vaf.core.subagent_ipc import get_current_session_id
                            _sess = get_current_session_id()
                        except Exception:
                            _sess = None
                    paused_wf = PausedWorkflow(
                        workflow_id=workflow_id,
                        waiting_for_task_id=task_id,
                        current_step_index=len(_prefix) + i - 1,  # 0-based (i is 1-based)
                        outputs=outputs,
                        variables=dict(variables or {}),
                        steps_data=steps_data,
                        workflow_name=getattr(self, '_workflow_name', '') or 'unknown',
                        created_at=datetime.now().isoformat(),
                        session_id=_sess,
                        user_scope_id=getattr(self, 'user_scope_id', None),
                        username=getattr(self, 'username', None),
                        template_id=getattr(self, '_template_id', '') or '',
                        ui_workflow_id=getattr(self, '_ui_workflow_id', '') or '',
                        awaiting_agent_type=agent_type,
                        preexisting_files=(None if _preexisting_files is None
                                           else list(_preexisting_files)),
                    )
                    
                    ipc = get_ipc()
                    ipc.pause_workflow(paused_wf)
                    
                    # Return paused result - control goes back to user
                    return WorkflowResult(
                        success=False,  # Not complete yet
                        outputs=outputs,
                        final_output=None,
                        steps=steps,
                        total_duration=time.time() - start_time,
                        error=None,
                        paused=True,
                        workflow_id=workflow_id,
                        waiting_for_task=task_id,
                        waiting_for_agent=agent_type,
                        project_path=_workflow_project_path,
                        preexisting_files=_preexisting_files,
                    )
                
                # A bounded-run timeout/stop returns a sentinel string. Treat it as a hard
                # abort of the whole workflow — never branch or feed it onward.
                if is_abort_sentinel(result):
                    step.status = StepStatus.FAILED
                    step.error = str(result)
                    step.result = result
                    step.duration = time.time() - step_start
                    error = step.error
                    UI.error(f"  [ABORTED] {step.error}")
                    self.callback("error", step, i, len(steps))
                    break

                # Check if result indicates failure (even if no exception was raised)
                if result is None:
                    # Should not happen, but handle gracefully
                    step.status = StepStatus.FAILED
                    step.error = "Tool returned no result"
                    step.duration = time.time() - step_start
                    error = step.error
                    UI.error(f"  [FAIL] {step.error}")
                    self.callback("error", step, i, len(steps))
                    if stop_on_error and not step.optional and not step.on_failure:
                        break
                    _step_idx = self._branch_step(_step_idx, step, steps, outputs, error)
                    _jump_count += 1
                    continue

                result_str = str(result)
                # The step outcome: the one shared rule (_step_answer_failed). A refusal the
                # tool answers from inside its run ("Access denied: ...", "Source Error:
                # ...", "[ERROR] python_sandbox: ...") is a failed step, so the run stops or
                # goes on as the step says instead of reporting "completed" on top of a
                # write that never happened. It reads the answer's opening only: a step
                # result is data for the next step, and a page or file that mentions "Task
                # Failed" further down did its work.
                is_error_result = _step_answer_failed(tool, result)

                if is_error_result:
                    step.status = StepStatus.FAILED
                    step.error = _step_failure_reason(result)
                    step.result = result
                    step.duration = time.time() - step_start
                    error = step.error

                    UI.error(f"  [FAIL] {step.error}")
                    self.callback("error", step, i, len(steps))

                    if stop_on_error and not step.optional and not step.on_failure:
                        break
                    _step_idx = self._branch_step(_step_idx, step, steps, outputs, error)
                    _jump_count += 1
                    continue

                # ── Assertion Gate: Selective Step-Retry ──────────────────────────
                if step.assertions:
                    _assert_retry = getattr(step, '_assert_retry_count', 0)
                    _assert_failures = []
                    for _a in step.assertions:
                        _op = "contains" if "contains" in _a else "not_contains"
                        _expected = self._resolve_template(_a[_op], outputs)
                        _in_result = _expected in str(result)
                        if _op == "contains" and not _in_result:
                            _assert_failures.append(_a.get("error", f"Output must contain: '{_expected}'"))
                        elif _op == "not_contains" and _in_result:
                            _assert_failures.append(_a.get("error", f"Output must not contain: '{_expected}'"))

                    if _assert_failures:
                        _msg = "; ".join(_assert_failures)
                        UI.event("Workflow", f"  [ASSERT FAIL] {_msg}", style="warning")

                        if _assert_retry < step.max_assertion_retries:
                            step._assert_retry_count = _assert_retry + 1
                            step._assert_correction = (
                                f"The following conditions must be met in your output:\n"
                                + "\n".join(f"  - {f}" for f in _assert_failures)
                            )
                            step.status = StepStatus.PENDING
                            outputs = {k: v for k, v in outputs_snapshot.items()}
                            # Stay on current step — _step_idx is not advanced
                            self.callback("start", step, i, len(steps))
                            continue
                        else:
                            UI.event("Workflow", f"  [ASSERT FAIL] Max retries reached — step failed", style="error")
                            step.status = StepStatus.FAILED
                            step.error = f"Assertion failed after {step.max_assertion_retries} retries: {_msg}"
                            step.duration = time.time() - step_start
                            error = step.error
                            self.callback("error", step, i, len(steps))
                            if stop_on_error and not step.optional and not step.on_failure:
                                break
                            _step_idx = self._branch_step(_step_idx, step, steps, outputs, error)
                            _jump_count += 1
                            continue

                # ── Validation Gate: does the output fulfil the step's goal? ───────
                # Opt-in (step.validate) and only for content/agent tools where a correction
                # retry can change the result. Unlike the assertion gate, exhausting the
                # retries does NOT fail the step — the last version is accepted and we move on.
                from vaf.core.config import Config as _CfgVal
                if (
                    step.validate
                    and step.tool in VALIDATABLE_TOOLS
                    and self._validate_step is not None
                    and _CfgVal.get("workflow_step_validation_enabled", True)
                ):
                    _val_retry = getattr(step, '_validation_retry_count', 0)
                    _val_max = int(_CfgVal.get("workflow_step_validation_max_retries", 3))
                    _goal = (step.description or step.input_template or "").strip()
                    try:
                        _ok, _hint = self._validate_step(
                            _goal, str(result), step.tool, self._workflow_user_intent
                        )
                    except Exception as _ve:
                        # Never let a validator error break the workflow — accept the result.
                        UI.event("Workflow", f"  [VALIDATE] validator error, accepting result: {_ve}", style="dim")
                        _ok, _hint = True, None

                    if not _ok and _val_retry < _val_max:
                        step._validation_retry_count = _val_retry + 1
                        step._assert_correction = (
                            _hint or "The output did not fulfil the step's goal. Redo it correctly."
                        )
                        step.status = StepStatus.PENDING
                        outputs = {k: v for k, v in outputs_snapshot.items()}
                        UI.event(
                            "Workflow",
                            f"  [VALIDATE RETRY {step._validation_retry_count}/{_val_max}] {step._assert_correction}",
                            style="warning",
                        )
                        # Stay on the current step (_step_idx not advanced) — re-run with correction.
                        self.callback("start", step, i, len(steps))
                        continue
                    elif not _ok:
                        UI.event(
                            "Workflow",
                            f"  [VALIDATE] {_val_max} retries reached — accepting current result and continuing",
                            style="warning",
                        )

                step.status = StepStatus.SUCCESS
                step.result = result
                step.duration = time.time() - step_start

                # Debug log step success
                if workflow_debug_lg:
                    workflow_debug_lg.event("workflow_step_complete", step_index=i, step_tool=step.tool,
                                           duration=step.duration, result_len=len(str(result)) if result else 0)

                # Store output for next steps — strip Rich link markup so that
                # file:// URLs like [link=file:///path%20with%20spaces]…[/link]
                # don't embed URL-encoded paths into subsequent steps' task text,
                # which would confuse the coder's path-extraction regex.
                outputs[step.output_name] = _strip_rich_links(str(result))
                _executed_step_outputs.append(
                    (step.output_name, step.tool, _strip_rich_links(str(result)))
                )
                final_output = result

                # Truncate for display
                display_result = str(result)[:100] + "..." if len(str(result)) > 100 else str(result)
                # Use ASCII markers for maximum terminal compatibility (avoid UnicodeEncodeError on some Windows consoles)
                UI.event("Workflow", f"  [OK] {step.output_name}: {display_result}", style="success")

                step.result = result
                step.status = StepStatus.SUCCESS
                step.duration = time.time() - step_start
                self.callback("success", step, i, len(steps))

                # Branching: on_success jump (optional)
                _step_idx = self._branch_step(_step_idx, step, steps, outputs, None)
                if step.on_success:
                    _jump_count += 1
                continue

            except Exception as e:
                step.status = StepStatus.FAILED
                step.error = str(e)
                step.duration = time.time() - step_start
                error = step.error

                UI.error(f"  [FAIL] Error: {step.error}")
                self.callback("error", step, i, len(steps))

                if stop_on_error and not step.optional and not step.on_failure:
                    break
                _step_idx = self._branch_step(_step_idx, step, steps, outputs, error)
                _jump_count += 1
                continue

        total_duration = time.time() - start_time

        # Determine overall success
        success = all(
            s.status in (StepStatus.SUCCESS, StepStatus.SKIPPED)
            for s in steps
        )

        # Debug log workflow end
        if workflow_debug_lg:
            workflow_debug_lg.event("workflow_execute_end", success=success,
                                   total_duration=total_duration, error=error[:200] if error else None,
                                   final_output_len=len(str(final_output)) if final_output else 0)

        if success:
            UI.event("Workflow", f"Completed in {total_duration:.1f}s", style="success")
        else:
            UI.event("Workflow", f"Failed after {total_duration:.1f}s", style="error")

        return WorkflowResult(
            success=success,
            outputs=outputs,
            final_output=final_output,
            steps=steps,
            total_duration=total_duration,
            error=error,
            project_path=_workflow_project_path,
            supplied_path_refused=_supplied_refused,
            preexisting_files=_preexisting_files,
        )

    def _await_subagent(self, spawn_output, tool_name: str, check_stop, timeout: float, poll: float):
        """
        Wait for a spawned sub-agent's IPC result, bounded + stop-aware.

        `spawn_output` is what the sub-agent tool returned after spawning a child process —
        normally a ``[SUBAGENT_ASYNC:<task_id>:<type>]`` marker. We poll the IPC results queue
        for that task. Because the sub-agent runs in its OWN process, the worker is never
        blocked in-process and nothing can hold the main agent's LLM lock.

        If the spawn fell back to in-process (no marker), `spawn_output` already IS the result.

        Guards (in order): the child's IPC result; the user's Stop; **liveness** — if the
        child stops sending heartbeats (~every 3 s) for `subagent_liveness_timeout_seconds`
        it is dead/stuck and gets killed + failed fast; and a worst-case hard `timeout`.
        On stop / liveness-fail / hard-cap the child process is actually KILLED (it runs in
        its own process, so this is a clean kill — no abandoned thread).

        If the spawn fell back to in-process (no marker), `spawn_output` already IS the result.
        Returns the sub-agent's result string; an ``Error: <tool> did not finish: ...``
        answer when its IPC status is ``failed`` or ``timeout`` (so the step fails, whatever
        the child wrote); or a bounded_run sentinel on stop/timeout (the caller treats it as
        a hard workflow abort via ``is_abort_sentinel``).
        """
        import time as _time
        from vaf.core.bounded_run import TIMEOUT_PREFIX, STOPPED_PREFIX
        from vaf.core.subagent_spawn import delegated_task
        # Verified, not parsed: when the spawn fell back to in-process, the step tool's return
        # is its real output, and that can carry any text - a fetched page, a file, another
        # lane's marker. Waiting on such an id consumed that lane's result, and a stop or a
        # timeout failed its task. Only a task this run started is waited for.
        _marker = delegated_task(spawn_output)
        if not _marker:
            return spawn_output  # ran in-process / spawn fell back → already the result
        task_id = _marker[0]
        try:
            from vaf.core.subagent_ipc import get_ipc, get_current_session_id, mark_engine_owned
            ipc = get_ipc()
        except Exception:
            return spawn_output  # IPC unavailable — degrade to the marker text

        try:
            from vaf.core.config import Config as _Cfg
            _liveness = float(_Cfg.get("subagent_liveness_timeout_seconds", 60))
        except Exception:
            _liveness = 60.0
        _sid = None
        try:
            _sid = get_current_session_id()
        except Exception:
            _sid = None

        def _kill_child():
            """Actually terminate the spawned child process (it's a separate process)."""
            try:
                from vaf.core.platform import Platform
                if _sid:
                    Platform.stop_webui_subagent_processes(str(_sid))
                else:
                    Platform.stop_webui_subagent_process_by_task(task_id)
            except Exception:
                pass

        deadline = _time.monotonic() + max(1.0, float(timeout))
        poll = max(0.1, float(poll))
        _last_zombie_check = 0.0
        _started = _time.monotonic()
        _last_status = 0.0
        while True:
            # Claim ownership each poll so the background main runner never steals this
            # step's result out from under this loop (see subagent_ipc.mark_engine_owned).
            mark_engine_owned(task_id)
            try:
                task = ipc.consume_result(task_id)
            except Exception:
                task = None
            if task is not None:
                _status = getattr(task, "status", "") or ""
                _status = str(getattr(_status, "value", _status))
                # If the result is a failure (incl. a zombie failed by check_zombies below),
                # reap any lingering process; on success there is nothing to kill.
                if _status == "failed" or getattr(task, "error", None):
                    _kill_child()
                # The child's outcome is data in the queue: a failed or timed-out child is a
                # failed step whatever its text says (a crash report opens with anything).
                if _status in ("failed", "timeout"):
                    _why = (getattr(task, "error", None) or getattr(task, "result", None)
                            or "it ended without a result")
                    return f"Error: {tool_name} did not finish: {_why}"
                return getattr(task, "result", None) or getattr(task, "error", None) or ""

            # User pressed Stop → kill the child and abort.
            if check_stop is not None:
                try:
                    stop = bool(check_stop())
                except Exception:
                    stop = False
                if stop:
                    _kill_child()
                    try:
                        ipc.fail_task(task_id, "[USER_CANCELLED] Stopped by user via stop button.")
                    except Exception:
                        pass
                    return (f"{STOPPED_PREFIX} '{tool_name}' was cancelled by the user "
                            f"before it finished.")

            _now = _time.monotonic()
            # Liveness: no heartbeat for too long → check_zombies fails the stale task, which
            # we then consume above and reap. This is the primary guard ("no sign of life").
            if _now - _last_zombie_check >= 5.0:
                _last_zombie_check = _now
                try:
                    ipc.check_zombies(timeout_seconds=int(_liveness))
                except Exception:
                    pass

            # Watchdog status: a workflow-step sub-agent has no tool bubble to carry the inline
            # watchdog, so surface its liveness here, as narration. A terminal prints it, except
            # a workflow terminal (VAF_IN_WORKFLOW_TERMINAL), which prints no narration. The web
            # interface receives it for the workflow's chat, but the chat's step list does not
            # show the "Watchdog" speaker (web/app/page.tsx shows Step, Router, System, Agent
            # and Info lines), so it is not visible there.
            if _now - _last_status >= 5.0:
                _last_status = _now
                _hb = None
                try:
                    from datetime import datetime as _dt
                    for _t in ipc.get_active_tasks():
                        if getattr(_t, "task_id", None) == task_id and getattr(_t, "last_heartbeat", None):
                            _hb = max(0, int((_dt.now() - _dt.fromisoformat(_t.last_heartbeat)).total_seconds()))
                            break
                except Exception:
                    _hb = None
                _hb_txt = (f"no heartbeat for {_hb}s" if (_hb is not None and _hb > int(_liveness))
                           else (f"heartbeat {_hb}s ago" if _hb is not None else "starting…"))
                try:
                    UI.event("Watchdog", f"{tool_name} · running {int(_now - _started)}s · {_hb_txt}", style="dim")
                except Exception:
                    pass

            # Worst-case hard cap.
            if _now >= deadline:
                _kill_child()
                try:
                    ipc.fail_task(task_id, f"[TIMEOUT] sub-agent exceeded {int(timeout)}s.")
                except Exception:
                    pass
                return (f"{TIMEOUT_PREFIX} '{tool_name}' did not finish within "
                        f"{int(timeout)}s (worst-case cap) and was killed.")

            _time.sleep(poll)

    def resume_workflow(self, paused_wf, subagent_result: str) -> WorkflowResult:
        """
        Resume a paused workflow with the sub-agent's result.
        
        Args:
            paused_wf: The saved workflow state
            subagent_result: The result from the sub-agent
            
        Returns:
            WorkflowResult with completion status
        """
        from vaf.core.subagent_ipc import get_ipc, PausedWorkflow
        
        UI.event("Workflow", f"▶️  Resuming workflow [{paused_wf.workflow_id}]...", style="bold cyan")
        
        # Restore steps from saved state
        steps: List[WorkflowStep] = []
        for step_data in paused_wf.steps_data:
            step = WorkflowStep(
                tool=step_data['tool'],
                input_template=step_data['input_template'],
                output_name=step_data['output_name'],
                description=step_data.get('description', ''),
                optional=step_data.get('optional', False),
                condition=step_data.get('condition'),
                args_template=step_data.get('args_template'),
                on_success=step_data.get('on_success'),
                on_failure=step_data.get('on_failure'),
                validate=step_data.get('validate', False),
            )
            # Restore status
            step.status = StepStatus(step_data['status'])
            step.result = step_data.get('result')
            step.error = step_data.get('error')
            step.duration = step_data.get('duration', 0.0)
            steps.append(step)
        
        # Restore outputs and add the sub-agent result
        outputs = dict(paused_wf.outputs)
        current_step = steps[paused_wf.current_step_index]
        
        # The awaited step is judged by the same rule as a step run in execute(): a child
        # that finished but answered with its failure report ("### ❌ Repeated Error
        # Detected", "[VAF_CODING_AGENT_STATUS: FAILED]") is a failed step, and its report
        # is not handed to the next step as its output.
        # NAMED BOUNDARY: resume applies no on_success / on_failure jump for the awaited
        # step. A failed awaited step with on_failure therefore ends the run (unless it is
        # optional) rather than running the next step, which its author did not want after
        # a failure.
        _awaited_failed = _step_answer_failed(self.tools.get(current_step.tool), subagent_result)
        current_step.result = subagent_result
        if _awaited_failed:
            current_step.status = StepStatus.FAILED
            current_step.error = _step_failure_reason(subagent_result)
            UI.error(f"  [FAIL] {current_step.error}")
        else:
            current_step.status = StepStatus.SUCCESS
            outputs[current_step.output_name] = subagent_result
            UI.event("Workflow", f"  ✓ Got result for step: {current_step.tool}", style="success")

        # Remove from paused workflows
        ipc = get_ipc()
        ipc.remove_paused_workflow(paused_wf.workflow_id)

        # Continue with remaining steps
        remaining_steps = steps[paused_wf.current_step_index + 1:]
        
        # The project folder and the pre-run file snapshot of the FIRST start, carried across
        # the pause. NAMED BOUNDARY: no lane runs the temporary-file cleanup after a resumed
        # run today (the two cleanup callers handle a run's first leg only), so a resumed run
        # is not cleaned up; the snapshot is kept for when one is. A paused record written
        # before the snapshot existed has none (an empty list): such a run, if it were
        # cleaned, would treat every script in its folder as its own.
        _project_path = outputs.get("workflow_project_path")
        _stored = getattr(paused_wf, "preexisting_files", ())
        _preexisting = None if _stored is None else tuple(_stored or ())

        # Every step this run has gone through so far, earlier legs included (a run paused
        # more than once carries them in its record, see _completed_prefix). A step that
        # failed among them, an optional one or the awaited one, leaves the run failed at
        # the end, exactly as success = all(...) does in execute().
        _done = steps[:paused_wf.current_step_index + 1]
        _first_failure = next((s for s in _done if s.status == StepStatus.FAILED), None)
        if _first_failure is not None and not _first_failure.error:
            _first_failure.error = f"Step {_first_failure.tool} failed"

        if _awaited_failed and not current_step.optional:
            # A failed step ends the run as in execute() (stop_on_error).
            return WorkflowResult(
                success=False,
                outputs=outputs,
                final_output=None,
                steps=steps,
                total_duration=0.0,  # Can't track across pause
                error=current_step.error,
                project_path=_project_path,
                preexisting_files=_preexisting,
            )

        if not remaining_steps:
            # Workflow is complete
            if _first_failure is None:
                UI.event("Workflow", "Completed!", style="success")
            return WorkflowResult(
                success=_first_failure is None,
                outputs=outputs,
                final_output=None if _awaited_failed else subagent_result,
                steps=steps,
                total_duration=0.0,  # Can't track across pause
                error=_first_failure.error if _first_failure is not None else None,
                project_path=_project_path,
                preexisting_files=_preexisting,
            )
        
        # Execute remaining steps
        UI.event("Workflow", f"Continuing with {len(remaining_steps)} remaining steps...", style="info")
        
        # Create new steps list with completed + remaining
        remaining_result = self.execute(
            remaining_steps,
            variables=outputs,  # Use all outputs as variables
            stop_on_error=True,
            _preexisting=_preexisting,
            _completed_prefix=_done,
        )
        
        # If remaining steps also paused, propagate that
        if remaining_result.paused:
            return remaining_result
        
        # Merge results
        all_steps = steps[:paused_wf.current_step_index + 1] + remaining_result.steps
        all_outputs = {**outputs, **remaining_result.outputs}
        
        return WorkflowResult(
            success=remaining_result.success and _first_failure is None,
            outputs=all_outputs,
            final_output=remaining_result.final_output,
            steps=all_steps,
            total_duration=remaining_result.total_duration,
            error=remaining_result.error or (
                _first_failure.error if _first_failure is not None else None),
            project_path=remaining_result.project_path,
            preexisting_files=remaining_result.preexisting_files,
        )
    
    def _resolve_template(self, template: str, variables: Dict[str, Any], defaults: Dict[str, Any] = None) -> str:
        """
        Replace {variable} placeholders with actual values.
        
        Supports:
        - Simple: {query}
        - Nested: {step1.field}
        - Default: {var|default_value}
        """
        if defaults is None:
            defaults = {}
        
        def replacer(match):
            key = match.group(1)
            
            # Handle default values: {var|default}
            if "|" in key:
                key, default = key.split("|", 1)
                return str(variables.get(key.strip(), default.strip()))
            
            # Handle nested access: {step.field}
            if "." in key:
                parts = key.split(".")
                value = variables
                for part in parts:
                    if isinstance(value, dict):
                        value = value.get(part)
                    else:
                        value = getattr(value, part, None)
                    if value is None:
                        raise KeyError(key)
                return str(value)
            
            # Simple variable - check variables first, then defaults
            if key in variables:
                return str(variables[key])
            elif key in defaults:
                return str(defaults[key])
            else:
                # Non-fatal: a single unknown/hallucinated placeholder must not kill the whole
                # workflow (it used to raise KeyError -> "Missing variable: '...'" -> Workflow
                # Failed). Pass the literal "{key}" through so the template stays debuggable and a
                # downstream coding_agent can still see/handle it. Common temporal vars
                # ({date}/{time}/...) are seeded in execute(), so this only fires for genuinely
                # unknown names. Nested {a.b} still raises above and is handled by the caller.
                return "{" + key + "}"
        
        return _PLACEHOLDER_RE.sub(replacer, template)
    
    # ─── Branching helpers ──────────────────────────────────────────────────────

    def _find_step_index(self, steps: List["WorkflowStep"], target: str) -> int:
        """Return 0-based index of step whose output_name matches *target*.

        Falls back to treating *target* as a 0-based integer string (e.g. "3").
        Returns -1 when not found (caller should not jump).
        """
        for idx, s in enumerate(steps):
            if s.output_name == target:
                return idx
        try:
            numeric = int(target)
            if 0 <= numeric < len(steps):
                return numeric
        except (ValueError, TypeError):
            pass
        return -1

    def _branch_step(
        self,
        current_idx: int,
        step: "WorkflowStep",
        steps: List["WorkflowStep"],
        outputs: Dict[str, Any],
        error: Optional[str],
    ) -> int:
        """Return the next 0-based step index applying on_success / on_failure.

        - On success (error is None) and step.on_success set  → jump to target
        - On failure (error is not None) and step.on_failure set → jump to target,
          and reset step.status to SKIPPED so the workflow isn't marked failed.
        - Otherwise advance by 1 (normal sequential flow).
        """
        if error is None and step.on_success:
            target_idx = self._find_step_index(steps, step.on_success)
            if target_idx >= 0:
                UI.event("Workflow", f"  → branch on_success → {step.on_success}", style="dim")
                return target_idx
        elif error is not None and step.on_failure:
            target_idx = self._find_step_index(steps, step.on_failure)
            if target_idx >= 0:
                step.status = StepStatus.SKIPPED  # Don't count as fatal failure
                UI.event("Workflow", f"  → branch on_failure → {step.on_failure}", style="dim")
                return target_idx

        return current_idx + 1  # Default: next step

    # ─── Condition evaluation ────────────────────────────────────────────────────

    def _evaluate_condition(self, condition: str, variables: Dict[str, Any]) -> bool:
        """
        Evaluate a condition string with optional AND / OR / NOT logic.

        Supported syntax (evaluated left-to-right, no parentheses):
        - Simple truthy:          ``{var}``
        - NOT:                    ``NOT {var}``
        - AND:                    ``{a} AND {b}``
        - OR:                     ``{a} OR {b}``
        - Combined:               ``{a} AND NOT {b} OR {c}``
        - Legacy comparisons:     ``{var} == "value"``,  ``{var} != "value"``,
                                  ``{var} contains "text"``

        Each operand is resolved via _resolve_template() first and then
        tested for truthiness (non-empty, non-"false"/"0"/"no" string).
        """
        if not condition or not condition.strip():
            return True

        # --- tokenise into [(operator, operand_expr), ...] ------------------
        # Split on AND / OR boundaries (case-insensitive, surrounded by spaces)
        token_re = re.compile(r'\b(AND|OR)\b', re.IGNORECASE)
        parts = token_re.split(condition.strip())

        # parts alternates:  [expr, "AND"|"OR", expr, ...]
        tokens: list[tuple[str, str]] = []   # (operator, operand_expr)
        op = ""
        for part in parts:
            stripped = part.strip()
            if not stripped:
                continue
            if stripped.upper() in ("AND", "OR"):
                op = stripped.upper()
            else:
                tokens.append((op, stripped))
                op = ""

        if not tokens:
            return True

        def _eval_operand(expr: str) -> bool:
            """Resolve a single operand (may be prefixed with NOT)."""
            negated = False
            e = expr.strip()
            if e.upper().startswith("NOT "):
                negated = True
                e = e[4:].strip()

            # Resolve template variables
            resolved = self._resolve_template(e, variables)

            # Check for legacy comparison operators in the resolved string
            # e.g. "hello == hello" or "hello contains ell"
            for op_str in (" == ", " != ", " contains "):
                if op_str in resolved:
                    lhs, rhs = resolved.split(op_str, 1)
                    lhs = lhs.strip().strip('"')
                    rhs = rhs.strip().strip('"')
                    if op_str == " == ":
                        result = lhs == rhs
                    elif op_str == " != ":
                        result = lhs != rhs
                    else:  # contains
                        result = rhs in lhs
                    return not result if negated else result

            # Plain truthy check
            r = resolved.strip()
            if r.lower() in ("true", "yes", "1"):
                truthy = True
            elif r.lower() in ("false", "no", "0", ""):
                truthy = False
            else:
                truthy = bool(r)

            return not truthy if negated else truthy

        # --- evaluate tokens left-to-right ----------------------------------
        result = _eval_operand(tokens[0][1])   # first token, operator is ""
        for operator, expr in tokens[1:]:
            val = _eval_operand(expr)
            if operator == "AND":
                result = result and val
            else:  # OR
                result = result or val

        return result


# ═══════════════════════════════════════════════════════════════════════════════
# CONVENIENCE FUNCTIONS
# ═══════════════════════════════════════════════════════════════════════════════

def create_workflow(template: Dict[str, Any]) -> List[WorkflowStep]:
    """
    Create workflow steps from a template definition.
    
    Args:
        template: Dict with 'steps' list
        
    Returns:
        List of WorkflowStep objects
    """
    steps = []
    for i, step_def in enumerate(template.get("steps", [])):
        steps.append(WorkflowStep(
            tool=step_def["tool"],
            input_template=step_def.get("input", ""),
            args_template=step_def.get("args"),
            output_name=step_def.get("output", f"step_{i+1}"),
            description=step_def.get("description", ""),
            optional=step_def.get("optional", False),
            condition=step_def.get("condition"),
            on_success=step_def.get("on_success"),
            on_failure=step_def.get("on_failure"),
            assertions=step_def.get("assertions"),
            max_assertion_retries=step_def.get("max_assertion_retries", 1),
            validate=step_def.get("validate", False),
        ))
    return steps

