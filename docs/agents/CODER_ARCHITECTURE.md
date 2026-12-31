# Coder Sub-Agent: Comprehensive Code Reference

This document provides an exhaustive, block-by-block explanation of the `vaf/tools/coder.py` module (large multi-thousand-line module). It documents the logic, state transitions, enforcement mechanisms, and control flow.

---

## 1. Global Infrastructure & Helpers (Lines 1-600)

### Imports
Standard libraries (`os`, `json`, `re`, `threading`) and `rich` components are imported.
*   **`vaf.tools.base`**: Base class for all tools.
*   **`vaf.tools.filesystem`**: Low-level file operations (`WriteFileTool`, `ReadFileTool`).
*   **`vaf.tools.coder_templates`**: Manages template assets.

### Helper Functions
*   **`_get_clickable_path(path)`**: Converts a path to a `file://` URI for terminal clickability, through the framework's `file_link` (`vaf/core/terminal_text.py`): the `Path.as_uri()` of the absolute path, labelled with that path as it is (the model reads this text in the tool result, so a Next.js `app/[id]/page.tsx` keeps its brackets; `escape_markup` escapes the label only where it is printed). That is the one shape VAF's console keeps as a markup link (`TerminalConsole` drops a markup link whose label is not the local path it opens, or that names a host or a network share).
*   **Opening the project folder** at the end of a run goes through `Platform.open_path` (`vaf/core/platform.py`), the one place in VAF that opens a folder. It shows a folder and starts nothing: on macOS `open -R` selects it in the Finder (plain `open` would start a folder called `x.app`), on Windows and Linux only a folder is handed over, for a file the one it lies in.
*   **`_get_open_instructions(files, base_dir)`**: Analyzes created files to generate context-aware help (e.g., "To run this Python script...").
*   **`_run_linter_for_files(files, history, local_tools, scope=, role=)`**:
    *   Iterates through provided files.
    *   Executes the `linter` tool for `.py`, `.js`, `.mjs`, `.cjs`, `.java`, `.ts`, `.tsx` and `.jsx` files. An `[INFO]` answer (a type it does not check) is recorded once, not per file.
    *   **What the `linter` tool does** (`vaf/tools/linter.py`): ruff for Python, `node --check` for JavaScript (syntax only), javac for Java. It judges and reads the files itself (`walk_allowed`) and runs the program on a copy of them, with an environment without VAF's variables (`allowlist_env`). **No name from the project reaches a command line:** ruff gets the folder of the copy, node a name of its own, javac a list of plain names in folders named here (a file whose name is more than letters, digits, `_`, `$`, `.` and `-` is counted and left out). **Ruff gets no configuration file of the project:** VAF reads them (`.ruff.toml`, `ruff.toml`, `[tool.ruff]`, above and below the folder) and writes one with the settings that say which rules apply and how they judge (`_RUFF_TOP`, `_RUFF_LINT`); what names a file or folder (`extend`, `src`, `cache-dir`) and `fix` stay out, and the answer says when a configuration extends another file. A project whose settings are together larger than 2 MB gets ruff's own rules, and the answer says so. Where nothing reads TOML (Python 3.10 without the package `tomli`, which VAF does not install), a project that has ruff settings gets no verdict (`[INFO]`): ruff's own rules would fail a file the project accepts. **It starts no program, plugin or configuration that is code from the project, and downloads nothing**: it runs on this computer, outside every sandbox. ESLint's configuration is a program, so ESLint does not run here; for it and for TypeScript the answer names the way, `run_tests(command="npm install && npx eslint .")`, which runs in the sandbox.
    *   **Module or script:** a `.js` file is read as a module where the nearest `package.json` says `"type": "module"` (only that word is handed to node), elsewhere as a script and then as a module, because a page loads modules without saying so in a `package.json`. JSX in a `.js` file is no verdict, not an error.
    *   **CRITICAL:** Appends linter results directly to `history` as a `system` message. This ensures the LLM sees errors immediately.

### History Management: Tool-Call Content Stripping
After a successful `write_file` call, the agent walks backwards through `history` to find the corresponding `assistant` message. The `content` field inside the tool-call's JSON arguments is replaced with `[content omitted - N bytes written to disk]`. The rest of the tool-call (path, id) is preserved. This keeps the history size bounded regardless of file size.

### Who owns the screen: nobody in the engine
The coder paints nothing and prints nothing. What its run shows is published on the event port: `CoderOutput` (in `vaf/tools/coder.py`) sends one `coder_output` event per call of the run's seam, through `agent_events.publish_declared`, with or without a chat (the fields of each kind are in the module docstring of `vaf/core/agent_events.py` and the table of [EMBEDDING.md](../EMBEDDING.md)). Every event carries the run's `runId`; `start` comes first and `end` last, on every way the run ends. VAF's CLI paints the panel from those events (`vaf/cli/agent_panels.py`), and an application's UI can do the same. Building an agent therefore imports no `vaf.cli` (pinned by a fresh interpreter in `tests/test_coder_panel_seam.py` and by `tests/test_engine_upward_calls_ratchet.py`, whose count of the engine's `vaf.cli` imports went from 5 to 0 with this). The research agent and the librarian work the same way, from their live views.

The run talks to `CoderOutput` only through its seam methods, `append_stream`, `set_action`, `increment_loop`, `add_file`, `update_file`, `set_code_preview`, `end_stream`, `begin_response`, `set_partial_line`, `note_writing`, `set_task` and `open`, guarded by `tests/test_coder_panel_seam.py` (a syntax-tree check of `run()`, a check that no statement building the model's answer reads the panel, a check that `coder.py` holds no painter, and an offline run whose events show each reply once and no reasoning). It used to paint by hand: 61 `live.update(tui.render())` calls (each froze a snapshot, since `Live.update` replaces the renderable), an animation thread that kept the snapshot moving, and 15 sleeps "to give the thread time to render", about 0.11 s per loop. The direct edits of the line buffer showed every reply two or three times and the model's reasoning with it. An event costs about 15 microseconds with one listener and nothing without one; the plan's rows (`tasks`) go out only when they changed, and a `preview` carries at most the last 25 lines and 6000 characters of the code being written, with the number of the first of them (`firstLine`).

The answer the run sends back to the model is what it was before, with one correction: a reply whose unfinished line the model broke with reasoning (`Ga`, reasoning, `mma`) used to be sent back with that line twice (`GammaGamma`), because the `[DONE]` remainder was flushed into the answer a second time; it is sent once now. Pinned by the offline run in `tests/test_coder_panel_seam.py`.

### The lanes: where the coder shows up
`vaf.cli.agent_panels` sends the events of the run whose panel is open to that panel, and decides every other event in this order:
*   **A full-screen app owns the screen:** nothing here; the app's bridge shows the coder's lines and its finished files as `Coder` notes (`vaf/cli/tui_app/agent_bridge.py`).
*   **A workflow terminal** (`VAF_IN_WORKFLOW_TERMINAL`): the coder's lines printed as `[Coder] <line>` and `[Coder] Written: <file> (<size> bytes)`, so the workflow keeps its own output.
*   **A piped child** (`VAF_SPAWN_MODE=piped`, set only in that child's environment, not `VAF_NONINTERACTIVE`, which `vaf prompt` and every embedded agent set too): the same lines without the prefix. The parent sends each line to the web UI's Sub-Agent output as written (`vaf/core/platform.py`); `WebTicker` caps a burst at 15 lines per quarter second and says `[... N lines skipped]` for the rest. The pane used to be scraped from the panel's drawn frames, which lost a burst of lines that scrolled out of the box within one frame (4 of 40 measured).
*   **A terminal of its own** (`terminal_is_ours`: a tty, not `VAF_NONINTERACTIVE`, no full-screen app): the run's `start` opens the panel, closing any panel still open (an earlier run's, a research panel), its later events fill it and its `end` closes it. One panel per process; a second run's `start` replaces the first one's panel, whose later events are then ignored by `runId`. Two starts at once open one after the other, so the later one keeps the panel. The lane is decided at the run's `start`: the later events of the run whose panel is open go to that panel even when a marker changed meanwhile (`VAF_IN_WORKFLOW_TERMINAL` is set process-wide for an in-process workflow step), so its `end` always closes it.
*   **Anywhere else** (the server, the tray, `vaf prompt`, redirected output): nothing. A coder started by the server or the tray no longer writes its panel into the service log.

Every printed line goes out without its escape sequences (`terminal_text`), byte for byte as the coder printed it while it still printed its own: the lines are model text, and a page or a mail the model read can steer them. Masking applies like on every event: a credential of the chat shows as `[redacted]`.

### `CoderOutput` and `CoderPanel`
*   **`CoderOutput(task, task_mgr)`** (engine): the run's seam, each method one event: `open()` `start` (`task`), `close()` `end` (once: a second close publishes nothing), `append_stream()` `line` (without `<think>` and `<redacted_reasoning>` tags), `set_action()` `action`, `increment_loop()` `loop`, `add_file()` `file`, `update_file()` `file_status`, `note_writing()` `file` with status `writing` once per name, `set_code_preview()` `preview`, `end_stream()` `stream_end`, `begin_response()` `response`, `set_partial_line()` `partial`, `set_task()` `task`. Before every other event but `partial`, the plan's rows go out as `tasks` when they changed (`_task_rows`, the same rows `coder_state` carries). It keeps `current_action` for the `coder_state` payload.
*   **`CoderPanel`** (`vaf/cli/agent_panels.py`): the panel, built from one run's events and rendered by Rich's own refresh thread 12 times a second (`open_coder_panel` hands `UI.live` the panel itself, on a console of its own). `apply()` never raises: a malformed field reads as empty, a line is cut like the narration printer cuts it, at most 200 files and 200 plan rows are kept and 6000 characters of a preview's code. A `response` starts the stream with a `[NOTE] Response at HH:MM:SS` line (a separator nothing followed is replaced, not stacked) and drops a partial line a dropped stream left behind. `render()` shows the code preview (numbered from `firstLine`, a `... (N lines above)` line before it, expired 10 seconds after it last showed new code; code found in the stream, from an unclosed code fence or a few code-looking lines, counts as new only when it changed), the header, the task, the status line (last update, loop, action), the files, the plan (`*` done, a spinner for the running task, `o` open; `Planning tasks...` until the first rows) and the last ten lines with the partial one. A frame that fails to render is one line (`Coder panel could not be drawn (...)`) instead of ending Rich's refresh thread, which would freeze the panel for the rest of the run.
*   While a panel of `agent_panels` draws, VAF's narration printer (`vaf.cli.tui._terminal_free`) and the main agent's terminal output (`_process_agent_message` in `vaf/cli/cmd/run.py`) stay silent: both ask `agent_panels.panel_open()`, not the coder.

---

## 2. `CodingAgentTool` Class Structure

### Explicit-path resolution in `run()` (before `_determine_base_dir`)

The decision lives in the module-level `_choose_base_dir(tool, task, project_path, *, scope,
role, content_only)`, which creates nothing; `run()` shows its notes and makes the folder.
Every candidate is asked `_run_dir_refusal`: `project_dir_refusal` (`vaf/core/workspace_guard.py`)
for the caller, which is the unsafe check below plus the file jail's own `jail_allows(...,
mode="write")`, and the file tools' own screen (`is_safe_path`), so a run never settles in a folder
such as `/var/www/site` where every file it writes is refused: a `project_path` there is refused
with the reason, any other candidate is passed over. For a
scope-less caller and an admin identity the account half allows everything, so only the
unsafe check decides, as before. For anyone else only their own `VAF_Projects/<uid8>/` and the
shared folders of the rooms they were admitted to are usable. `run()` resolves the project
directory in this order (normal mode):

1.  **`project_path` kwarg** - expanded/absolutized first. If it names a FILE (see the
    file-vs-directory rule below), it is split into directory + target-file hint and the
    directory becomes the candidate. Unsafe candidates are ignored (fall through to 2-4).
    A candidate outside the caller's folders is REFUSED, and earlier than here: at the very
    top of `run()`, right after the caller's identity is resolved and before the
    history/rollback shortcut and the spawn, `_project_path_refusal` returns "project_path
    '<path>' is outside the folders this account may write ... Leave project_path out to
    start a new project in this account's own folder." (the path as given, so the answer does
    not depend on whether it exists). The spawned child runs the same check with the
    identity from its environment; the check in `_choose_base_dir` is the backstop. A
    network share or device path (`vaf.is_remote_path`) is refused the same way with
    `REMOTE_PROJECT_DIR`, before anything probes it: the file-vs-directory rule answers it
    from its text alone, because on Windows probing a share already contacts that host. A
    share named in the task text is never used, and the chat's stored last project is
    screened before it is probed.
2.  **Explicit path in the task text** - `_extract_explicit_task_path()` matches phrase forms
    ("im Verzeichnis /x", "in directory /x", "path: /x") and bare absolute paths
    (`/home|/tmp|/mnt|/root/...` or Windows drive paths; on macOS also the homes, the disks and
    the temporary folder there, where the path begins). Dots are part of the match (filenames
    keep their extension) and quotes end it; a path between quotes may hold blanks. The match is
    split file-vs-directory the same way; the unsafe guard judges the DIRECTORY part, so a file directly in `$HOME` falls back to
    `VAF_Projects` while the filename hint survives. A directory outside the caller's folders
    falls through the same way, with the note "Path from task is outside the folders this
    account may write": the extraction reads free text, and a mentioned path is not always
    the requested target.
3.  **Session's `last_project_path`** (`_get_session_project_path`) when the task looks like an
    edit request. Skipped when the caller may not use it.
4.  **`_determine_base_dir`** (below) as the fallback.

The folder settled on is asked once more before it is returned, so a regression in any
source cannot hand the run another account's folder. A content-only run is exempt: its folder
is a fresh private `tempfile.mkdtemp(prefix="vaf_content_")` that the run removes again.

**File-vs-directory rule (`_looks_like_file_path` / `_split_explicit_path`):** an existing
filesystem entry decides directly (a directory named like a file stays a directory - the
continue-project case). A path that does not exist yet counts as a file only when its basename
has a known file extension (`_FILE_TARGET_EXTENSIONS`, curated: `project.v2` stays a directory).
A file target is split into `(dirname, basename)`; the basename becomes the **target-file hint**,
injected as a `target_file:` line into the planner and per-task system prompts so the model
writes exactly that file. This prevents two real incidents: `os.makedirs` on an existing file
crashed the run, and a nonexistent file path became a DIRECTORY named like the file with the
deliverable nested inside.

**Making the folder.** Only `run()` makes it, after `_settled` resolved and judged where it lies: an
existing folder is spelled as the disk spells it (`real_folder`), a missing one is named like the
place of any new file (`place_for_write`), so below `VAF_Projects` the account's and the chat's folder
have to be ordinary ones. `make_folder` (`vaf/core/path_jail.py`) then makes the missing levels one by
one, never behind a link. What stands in the way, a file for example, comes back as an error the
person can act on, not as a traceback.

### `_determine_base_dir(task, provided_path)` (The Smart Switch)
*   **Account guard:** with `owner_scope`/`owner_role` (the caller's), the explicit path and the cwd are asked `_run_dir_refusal`, so a folder outside the caller's own is never used, and `_generate_project_directory` gets the same pair.
*   **Safety guard:** `is_unsafe_project_dir(path)` (`vaf/core/workspace_guard.py`) rejects the user's home directory itself, the standard user dirs (Documents, Desktop, ... - their subdirectories are fine), VAF's own state (`vaf.is_vaf_state`: `~/.vaf`, the data and the config directory) together with every folder that contains part of it, the home directory's configuration (`vaf.is_host_config`: its dot entries such as `~/.config` and `~/.local`, the app-data and launch-agent folders) together with every folder that contains part of it, the folder set as VAF's web interface (`vaf server ui set`) together with every folder that contains it, and the VAF program tree as work directories. An admin's `project_path` under a dot folder is therefore ignored as unsafe and falls back to `VAF_Projects`. A `project_path` that names the web interface's folder, or one that contains it, is refused with the way out (work in a copy, or `vaf server ui reset` first); a path in the task text that names it is only noted, because "copy it and change the copy" names it as well. Applied to every path source below; unsafe paths fall through to `_generate_project_directory`. Sub-agent terminals historically spawned with CWD=$HOME on Linux/macOS (terminal emulators do not inherit the spawner's cwd), where home would otherwise be the folder to work in - the guard stays for exactly that shape. Since the VAF_PARENT_CWD handoff (`Platform.open_new_terminal` stamps the caller's cwd, the sub-agent entry adopts it via `Platform.adopt_parent_cwd()`), a coder spawned from a project checkout actually STARTS in that checkout, so the Edit-Mode branch below fires for the directory the user launched `vaf run` in. "CWD" below is the folder the turn works in (`current_work_folder`, `vaf/core/work_folder.py`): a folder declared for the turn counts before the process's own, in the child as well (`VAF_WORK_FOLDER`), and a relative `project_path` is read against it.
*   **Logic:** Decides whether to work in the current directory or create a new one.
    1.  **Explicit:** If `provided_path` is set (and safe) -> Use it.
    2.  **Edit Mode:** If CWD is safe and can be written to, with or without a project marker, AND the task does not ask for a new project -> **Use CWD**.
    3.  **Scaffold Mode:** If the task asks for a new project (`_asks_for_new_project`: "create new", "scaffold", "Build a new website", "Baue eine neue Webseite", "Build a new app"; "the new website" and "im neuen Projekt" name one that is there) -> Call `_generate_project_directory`. The session's last project is skipped by the same question.
    4.  **Fallback:** If unsure, default to creating a safe sandbox in `VAF_Projects`.

### `_generate_project_directory(task)`
*   **Role:** Helper for Scaffold Mode (creates new folders).
*   **Logic:**
    1.  Scans `task` string for keywords to choose the folder prefix:
        -   **"Webseite"** prefix (the folder prefix the code emits): `website`, `webseite`, `homepage`, `landing page`, `.html`, `index.html`, `html datei`, `html file` - HTML keywords are checked **first** to avoid false matches (e.g. a `<script>` tag in an HTML task description must not be classified as a Script project).
        -   **"Script"** prefix: only narrow matches like `python script`, `bash script`, `.py script` - bare `script` is intentionally excluded.
        -   **"App"**, **"Tool"**, **"API"** etc. for other common types.
    2.  Extracts semantic keywords (removing stop words like "the", "create").
    3.  Sanitizes the name using Regex to be OS-safe (removes `/ \ : * ?`).
    4.  **User isolation:** Reads `user_scope_id` from the current session (via `get_current_session_id()` + `SessionManager.load()`). If a scope ID is found, the project root becomes `~/Documents/VAF_Projects/{uid[:8]}/`, or, for a chat of the machine owner that has its folder under an earlier owner scope, that folder's root (`former_account_folder`). Without a scope ID (local/admin mode) the root is `~/Documents/VAF_Projects/` as before. For a caller with an account that is not an admin identity (`owner_scope`/`owner_role`), the prefix is always that caller's own (`get_user_projects_root(owner_scope)`), whatever the session says: on a chat's first turn the scope is not saved yet, and the flat root would be outside the account's tree.
    5.  **Per-chat isolation:** with a session id, each chat gets its own folder below the user root (`VAF_Projects/[uid]/[session_id]/<ProjectName>`), so projects from different chats never mix. The workflow engine builds its project paths the same way.
    6.  Constructs path: `{projects_root}/{Prefix} {Name}`.
    7.  **Duplicate Check:** If folder exists, appends timestamp `_{HHMMSS}`.

### `_ensure_git_repo(base_dir)`
*   **Logic:**
    1.  Refuses unsafe locations (`is_unsafe_project_dir`) - a `.git` in e.g. the home directory would make it look like a project root forever after. Also refuses any `base_dir` that is not an existing directory.
    2.  Checks for `.git` folder.
    3.  If missing, runs `git init`.
    4.  Writes a default `.gitignore` (Python/Node/IDE patterns).
    5.  Runs `git add .` and `git commit -m "Initial commit"` to secure the starting state.

### Git in the project folder (`run_project_git`)
Every git command the coder side runs in a project goes through `vaf.core.git_runner.run_project_git`: `_ensure_git_repo`, `_final_commit`, the run-start baseline (`rev-parse`, `stash create`), the DOCUMENT phase's change detection, the SubAgent window's diffs and git state, the `git_init`/`git_add_commit`/`git_status`/`git_log` tools, `project_history`/`project_rollback` (`vaf/tools/project_git.py`), the code audit (`vaf/core/code_audit.py`) and the snapshots behind `/undo` (`vaf/core/snapshot.py`). The coder's `bash` writes the project folder, `.git` included, and git starts the programs that folder's config and hooks name, on the host and outside the jail. The runner switches all of them off with `-c`, which outranks every config file:

*   `core.hooksPath` points at an empty directory under VAF's data directory (no hook file runs; `--no-verify` alone still runs `post-index-change`, `reference-transaction` and `post-commit`), every hook event is switched off (`hook.<event>.enabled=false`, `PROJECT_GIT_HOOK_EVENTS`) and every hook the config defines is switched off by name (git 2.54 runs those on status and add too, and neither the hooks directory nor `--no-verify` stopped them, measured), plus `core.fsmonitor=false`, `core.pager=cat`, `core.editor=true`, `core.askPass=`, `core.sshCommand=ssh`, `diff.external=`, `commit.gpgSign=false`, `tag.gpgSign=false`, `log.showSignature=false` (set, `git log` hands a signed commit to `gpg.program`), `credential.helper=`, and `diff.ignoreSubmodules=all`, `status.submoduleSummary=false`, `submodule.recurse=false` (and `diff.orderFile=/dev/null`, which names a file and not a program: status, diff, log and show fail when git cannot read it): status and diff otherwise start a `git status` inside every submodule, an embedded repository the model made with `git init` included, and that child reads its own config, whose filters the runner never read (measured).
*   `add` and `stash create` start that child whatever `diff.ignoreSubmodules` says (measured). Before either, the runner lists the index's gitlinks (`ls-files -s`, which starts nothing): `add` gets every gitlink excluded from its pathspec (`:(top,exclude,literal)<path>`, so VAF's commits leave an embedded repository's recorded commit as it was), and `stash create` is refused while one exists, which leaves the coder's live-diff baseline at HEAD.
*   Every filter, diff and merge driver the repository's own config names (found by two read-only reads: the effective config, `git config --includes -z --get-regexp`, which is what the command itself sees, conditional includes evaluated across `.git/config` and `config.worktree`; and the trusted config, the same with `--global` and with `--system`. Every driver with an effective key and value the trusted reads do not hold is switched off whole: one only the project names, one it redefines or adds to, one from an include. Measured: an `includeIf "hasconfig:remote.*.url:..."` in `.git/config` whose remote is set only in `config.worktree` named a filter that a read of either file alone missed, and it ran) gets an empty `clean`/`smudge`/`process` with `required=false`, an empty `textconv`, an empty merge `driver` (that merge fails: a conflict, or on git 2.25 an error that stops the revert; either way a rollback stops instead of running it). A driver only the person's global or system config names, such as the one `git lfs install` writes, keeps running.
*   `diff`, `log` and `show` get `--no-ext-diff --no-textconv` (a diff driver's `command` cannot be emptied: git then tries to run an empty program and fails), `commit` gets `--no-verify`.
*   The environment is the whole process environment with `GIT_TERMINAL_PROMPT=0`, `GIT_PAGER=cat`, `GIT_EDITOR=true` and an empty `GIT_ASKPASS`, and without `GIT_DIR`, `GIT_WORK_TREE`, `GIT_COMMON_DIR`, `GIT_INDEX_FILE`, `GIT_OBJECT_DIRECTORY` and `GIT_ALTERNATE_OBJECT_DIRECTORIES`. The system config stays readable: the folder cannot write it, and Git for Windows keeps its LFS filter, autocrlf and credential manager there.
*   Where git works is pinned too: `--git-dir=<top>/.git --work-tree=<top>`, `<top>` being the nearest folder at or above the caller's that holds a `.git` (callers in a subfolder keep working; git runs in the top, so pathspecs and printed paths are top-relative, and `/undo` restores its subfolder as `:(literal)<absolute path>`, every `.vaf` in it excluded, so the project notes and `tasks.json` stay, and it looks up no name the commit holds; in a folder without git, `/undo` copies the files back from `.vaf/snapshots`, whose list it treats as untrusted: see [SANDBOXING.md](../security/SANDBOXING.md)). `core.worktree` in `.git/config` would otherwise move the work tree to any host folder. A `.git` that is a file or a link, a `commondir`, `objects/info/alternates`, or a link anywhere under `.git` (only the top entries of `objects/` are looked at, and `hooks/` not at all, since no hook runs) is refused; git appended a reflog line, which ends with a commit subject the model wrote, through a linked `logs/HEAD` (measured) (`project_repo_problem`, which `project_history`/`project_rollback` ask first), as is `git init` through a `.git` link. `linked_worktree=True` lifts that for a linked worktree a person chose (`vaf audit --linked-worktree`) and pins only the work tree.
*   When git works is pinned as well: the run's folder is the RESOLVED path (`_choose_base_dir` resolves the settled folder once and judges that text again; a content-only run's temporary folder is resolved too), and every git call of the run and of the four git tools passes it as `expect_folder`. The runner opens the folder as a handle, refuses it when the handle's kernel path is not that text (a link swapped in after the check), opens the top and `.git` through `..` handles without following a link, and on Linux starts every git process of the call in `/proc/self/fd/<top>` with `--git-dir=/proc/self/fd/<git>` and `GIT_COMMON_DIR` on that handle (`pass_fds`). Where bubblewrap can start a namespace (`vaf.core.folder_mount`), the git command of each call starts in a mount namespace of its own instead, with the top bound at its real path and checked inside to be the held folder before git starts, so git's own turn of the work tree into a path cannot be redirected either (0 leaks of 963 status calls and 0 writes in 300 `reset --hard` calls against a racer). The read of the repository's own drivers starts in the same view (an include can name a path that exists only inside it); the global and system config and the index are read on the handles, so a call pays two namespace starts: about 17 against 5 ms for a status, and 215 against 65 ms for a state update of the SubAgent window with a dozen changed files. The person's global ignore and attributes files are bound, and git there writes only inside the project. The folder must hold its own `.git` (the runner never walks up to a repository above the judged folder). Named boundary: where the lane does not run (macOS, Windows, Linux without a working bubblewrap, a linked worktree) git turns the work tree back into a path for the commands that read or write the files (status 3 and diff 10 leaks in under 1000 calls against a racer, log none; `reset --hard`, as `project_rollback` runs it, wrote the project's files into the swapped-in folder in 2 of 247) and `git init` writes by path; macOS and Windows run git by path after a check before each process; see the `vaf/core/git_runner.py` docstring. The code audit's own reads and state follow the same folder: the run's resolved folder is its `expect_folder`, and every read and state write of the review is checked against it ([CODE_AUDIT.md](CODE_AUDIT.md), "One folder per run").

The runner needs git 2.13 or newer: the hooks pin (`core.hooksPath`) arrived in 2.9, the audit's `rev-parse --absolute-git-dir` in 2.13, and nothing newer is asked for. It does not ask git to label values with their scope (2.26), so the git of Ubuntu 20.04 (2.25.1) works; measured with a real 2.25.1 (the pins held and no planted hook, fsmonitor, filter or merge driver ran) and with 2.56. The driver reads use only `--includes`, `--global`, `--system`, `-z` and `--get-regexp`, all far older than 2.13; `includeIf "hasconfig:..."` exists only from 2.36, so an older git cannot be led by one. The installers ask for no version: on Windows `bootstrap.ps1` fetches the latest MinGit when git is missing and `install.ps1` takes the git on PATH; Linux uses the distribution's package and macOS the Xcode or Homebrew git.

`tests/test_project_git_runner.py` pins each setting and refuses any other git start in those four modules. Named boundary: the driver names are read in one call and used in the next, so a process writing `.git/config` at that moment (one in a running sandbox environment with the project mounted; the `bash` jail ends with its command) can slip a filter or merge driver in; see the `vaf/core/git_runner.py` docstring for the measurement. Named boundary: `vaf git` and `vaf update` stay on the plain `run_git`, because a person starts them in their own repository or in VAF's checkout, where that repository's hooks are their own choice.

---

## 3. The `run()` Execution Flow (The Core)

This is the massive entry point method.

### A0. History/Rollback Delegation Fast Path
The coder owns each project's version history (built up by the final commit on every run, see section 6). The Main Agent has no project history tools of its own (`project_history` and `project_rollback` are `coder_only`). The four plain git tools (`git_init`, `git_add_commit`, `git_status`, `git_log`) and the project notes tools `update_codex` and `add_memory` are registered for it too; there they work in the process's working folder unless the call names a `base_dir`, which their schemas declare. They declare `user_scope_id`/`user_role`, and `tool_work_folder` (`vaf/tools/filesystem.py`) asks `project_dir_refusal` for `base_dir` before anything probes or writes it, so the folder is one the caller may write: a share or device path is refused first, then the home directory, a standard folder itself, VAF's own data and VAF's code, and for a non-admin everything outside its own projects and the shared folders of its rooms. An admin reaches every other folder, so a call that names no folder while VAF runs from its own folder is refused and asks for `base_dir`. Inside a run the base-folder wrapper hands them the run folder, and the coder's inline schemas for them carry no `base_dir`. For a project's history it talks to the coder instead:

*   `coding_agent(task="history", project_path=...)` - the coder answers directly with the formatted version list (commit id, date, description, changed files).
*   `coding_agent(task="rollback to <id>", project_path=...)` - the coder restores that version.

`_detect_history_rollback_intent()` (`vaf/tools/project_git.py`) classifies these tasks. Creation verbs always win ("Create a page about the history of Rome" runs the normal loop). A rollback request that names a concrete commit id matches REGARDLESS of task length - the main agent often wraps the delegation in long explanatory text, so matching regardless of length keeps a wrapped rollback request routed straight to the rollback path rather than into the agentic loop. History requests and rollbacks without an id stay conservative (max 200 chars). Matching tasks return immediately: no agentic loop, no terminal spawn, no LLM call. A rollback request without a version id returns the history plus the instruction to ask the user.

Rollback safety (`ProjectRollbackTool`): uncommitted work is committed as a backup first, then the target state is restored via `git revert` as a NEW commit - history is never rewritten and every rollback can itself be rolled back. Unsafe directories and non-git folders are refused.

Whose folder: both tools declare `identity_kwargs = ("user_scope_id", "user_role")`, and the shortcut passes the caller's pair (which also covers a call without `project_path`, where the tools fall back to the chat's stored folder). `_resolve_project` asks `project_dir_refusal` and acts on every refusal BEFORE the existence and git checks: a folder the caller may not write with "Refused: <path> is outside the folders this account may write.", a share path with its own reason, an unsafe folder as not a valid project directory, so "does not exist" and "not a git repository" reveal nothing about another account's tree. No identity (a direct consumer) keeps the unsafe check alone.

Inside the agentic loop the same two tools are registered as base_dir-wrapped local tools (`project_history`, `project_rollback`, wrapped by `_base_dir_tool`), so the coder can also restore a known-good state at its own discretion after breaking something. The wrapper shows the wrapped tool's `identity_kwargs` to the coder's funnel, so a `project_path` the model writes is judged for the caller as well. `_base_dir_tool(tool_class, base_dir, *, owner_scope, owner_role)` takes the run's caller as required keywords, and every wrapped call (the git tools, `update_codex`, `add_memory`, the history tools) first asks `project_dir_refusal` for `base_dir` against that caller and answers `Error: cannot work in '<folder>': <reason>.` on a refusal. `git_add_commit` takes its files relative to the project folder, through `vaf.contained_path`: an absolute path (inside the project too), `..`, a drive or a network share is refused as text, before anything is probed, and a link that leads outside is refused after resolving; either way the answer is `Not committed: ...` and nothing is staged. A file is staged under the name the call gave (normalized, and as a literal pathspec, so a name such as `:(glob)*` is that one file): its last part is not resolved, so a link inside the project is committed as the link, also when its target is missing, while the folders on the way are named by their real path inside the project, because git refuses a pathspec that runs through a link (`dirlink/main.py` is staged as `src/main.py` when `dirlink` points to `src`). Folders that lead outside are refused, also when a final link leads back in. A missing file is skipped.

### A. Process Isolation & IPC (Lines ~1600-1700)
*   **Check:** Is `VAF_IN_SUBAGENT_TERMINAL` env var set?
*   **Caller identity crosses the boundary as data (2026-08-01).** `CodingAgentTool`
    declares `identity_kwargs = ("user_scope_id", "user_role")`, the dispatcher assigns
    them, and the spawn env carries them as `VAF_USER_SCOPE_ID` / `VAF_USER_ROLE` - the
    librarian's proven pattern. In the child, `_caller_identity()` resolves kwargs-or-env
    once at the top of `run()`, and the coder's funnel (`_coder_funnel`, the framework's
    `ToolCaller`) hands the pair to every inner tool that declares it at the dispatch site - by ASSIGNMENT,
    never `setdefault`, so a model-written `user_role: "admin"` is overwritten rather than
    honoured. Before this, the child ran every inner tool as
    `compute_user_jail(None, None)` = the machine owner, for every caller.
    **`bash` is the named exception**, deliberately: it declares nothing and stays at
    full strength - a shell confined to a per-user jail is not a shell. The containment for
    a user who should not have that power is the per-user tool permission, now ENFORCED:
    the funnel refuses blocked tools per turn, and the account allowlist crosses into this
    child as `VAF_ALLOWED_TOOLS` (names only) - blocked tools are filtered out of the
    schema the model sees, with a dispatch-side refusal as backstop. On the parent side
    the list comes from the registered account-allowlist resolver
    (`set_account_allowlist_resolver` in `vaf/core/tool_dispatch.py` - the same registry
    the funnel consults, so the coder cannot disagree with the chat lane; the harness
    registers its resolver in `vaf/main.py`). `bash` and the git tools are offered to the
    admin's picker via `GET /api/users/tool-universe`.
*   **IF NOT (Main Process):**
    *   Check `Config.sub_agents_in_separate_terminals`.
    *   **Spawning:** Uses `sys.executable` to spawn a NEW process via `python <checkout>/vaf subagent run coding_agent` (`vaf_command` in `vaf/core/python_start.py`), so the child runs the parent's own code in whatever project folder it starts. The task text goes through the task store and the child reads it by its task id ([SUBAGENT_IPC.md](SUBAGENT_IPC.md), "Task Payloads"). The call's choices cross as arguments, never as environment variables: `--project-path`, `--environment`, `--deploy-to` and `--resume` (see "The plan store" below).
    *   **IPC:** Creates a task in `subagent_ipc` and passes the ID.
    *   **Return:** Returns a placeholder string `[SUBAGENT_ASYNC:...]` to the main agent.
*   **IF YES (Sub-Agent Process):**
    *   Proceeds to execute the logic below.

### B. Initialization (Lines ~1700-2200)
*   **Output start:** `run()` builds its `CoderOutput`, keeps it as `self._panel` (for the wrapper) and calls `tui.open()`, which publishes the run's `start`. Whether and how it is shown is the listener's question, not the run's (section 1, "The lanes").
*   **API Mode Detection (`_is_api_mode`):**
    *   The coder talks plain OpenAI wire format over raw HTTP, so it resolves its endpoint from `coder_api_providers()` (module level), which is built from the central provider registry (`vaf/core/provider_registry.py`) and therefore covers every API provider by construction - OpenAI, Anthropic (OpenAI-compat URL), DeepSeek, OpenRouter, Google (OpenAI-compat URL), Veyllo (base URL from config `veyllo_base_url`, resolved at call time).
    *   **Sync guard:** the map MUST cover every provider in `config.PROVIDER_MODELS` - enforced by `tests/test_coder_provider_map.py`. An API provider missing from the map returns a clear "coder configuration error" instead of falling through to the local branch, which would otherwise route an API provider's work to a local model.
    *   **IF API mode:** Templates are **skipped entirely** - capable API models plan and write without scaffolding. The agent still calls `set_todos` itself.
    *   **IF local model (`provider == "local"` only):** Template selection logic runs as normal; the `:8080` health check applies only here.
*   **Template Logic (local models only):**
    *   **Kept-plan guard:** templates are skipped when the run continues a stored plan (`[INFO] Continuing a stored plan - skipping template`): guided mode would replace that plan with its own todos, also in a folder that has no code files yet.
    *   **Edit-mode guard:** templates are skipped entirely when `base_dir` already contains code files (html/css/js/py/...). `TemplateManager.generate_files()` writes into `base_dir` and would overwrite the user's work - a follow-up task whose text merely mentions "Website" must never replace a finished site with placeholder scaffolding. Existing projects always go through normal planning, where the fresh task context injects the existing file list for editing. Telemetry event: `template_skipped_existing_project`.
    *   Checks task keywords for template type ("website", "html", etc.) with an LLM-based fallback detector. HTML-specific keywords (`index.html`, `.html`, `html datei`) are included to prevent misclassification.
    *   If a matching template exists, copies files to `base_dir`.
    *   Sets `template_files` list for later reference (soft guidance, not enforcement).
    *   **Nothing remote:** the scaffolds load nothing from another host (the website scaffold uses the system font stack, no web font, script or stylesheet from a CDN); guarded by `tests/test_coder_templates_load_nothing_remote.py`. That guard covers only what VAF writes from fixed text. For a page the model writes itself (API mode, a run without a template) the planner's website rule asks for nothing remote, and `render_check` lists the requests the page sent to another host, so the model sees them and can fix them. The list has limits: it shows at most ten distinct URLs (and says "30 or more" past the probe's cap of 30), a render inside a sandbox environment does not measure requests at all, and WebSockets and service-worker requests are not seen (see the render_check section in `BROWSER_AGENT.md`). It is a report, not a block: a page may load from another host when the task asks for it, and such a report still counts as a green check.
*   **System Prompt Generation:**
    *   Generates the **Supervisor System Prompt**.
    *   **Crucial Instruction:** "Your FIRST action MUST be to call `set_todos`". Not for a kept plan: its user message says how many tasks are open and that the todo list is fixed, and the run starts in the open task's context (below).
    *   **Hidden Tools:** Explicitly hides `task_done` from the prompt text to force planning.
    *   **Template language:** Framed as **guidance** ("recommended workflow", "good baseline") - not as hard rules. The agent is free to deviate from template structure if the task calls for it.
    *   **Task planning rules (injected into system prompt):**
        -   Single-file deliverable → exactly 1 task. Multi-file → one task per output file.
        -   No planning tasks (e.g. "Design the layout") - every task must produce at least one `write_file` call.
        -   No meta-files (PLAN.md, STRUCTURE.md, etc.) written to the project directory.

#### The plan store: new request, crash-resume and `resume`

The plan lives in the project's `.vaf/tasks.json` (`ProjectState`: the tasks with their
statuses, the cursor `current_task_idx`, and `task`, the request the plan was made for).
`TaskManager.initialize(base_dir, current_task, resume=...)` decides whether a stored plan
survives the new run:

| Stored state | Call | Result |
|---|---|---|
| none | without `resume` | a fresh state with the call's text as its request |
| every task completed | without `resume` | replaced by a fresh state (a finished plan is never continued) |
| none, or every task completed | `resume=True` | nothing is written (no `.vaf`, no fresh state, no stamp); `state` is None and `resumed` False, so the caller refuses the resume |
| unfinished | `resume=True` | kept exactly as stored: tasks, statuses, cursor and the original request; nothing is stamped, also when it has no tasks yet (a run that stopped before `set_todos`); `resumed` is True |
| unfinished | the same text, after strip | kept (a crash-resume) |
| unfinished | an empty text | kept |
| unfinished | a different text | replaced: a new request plans fresh |
| unfinished, no stored request (written before requests were stored) | any non-empty text | replaced: only `resume=True` or an empty text keep it, because a kept plan's run starts straight in its open task |

`coding_agent(task=..., project_path=..., resume=true)` is the explicit continuation. `run()`
reads the flag with `_resume_requested`: a real True, or the text `true`, `1`, `yes` or `on` in
any case (a model may write the flag as text, and reading that as no would plan fresh and
replace the plan it asked to keep); `false` and anything else is no resume. Before the history
shortcut and before the spawn it refuses a resume without `project_path` and a resume of a
content-only task. The spawned child gets `--resume`. Whether there is anything to resume is
decided by reading alone, right after the folder choice and before the folder is made, the
repository started or the plan store opened: a `project_path` that does not exist, one the
folder choice did not use (an unsafe folder falls through to another source), and a folder
with no unfinished plan (`TaskManager.stored_unfinished_plan`, which reads through
`PersistenceManager.peek_state`: no `.vaf` is made, a linked `.vaf` or `tasks.json` is not
read) are answered `Error: nothing to resume in '<path>'`, and the folder is left exactly as
it was, also on a second identical call. Before, the repository and an empty plan whose
request was the continuation text were written first, so the same call a second time found
that empty plan and planned freely. The answer after `initialize` stays as the backstop for a
plan that changed in between. The display is ended on every answer.

A kept plan (a resume, or a crash-resume of the same text):

*   **Works for the stored request.** The run's `task` becomes the stored request, and a call
    text that differs from it is appended as `[Continuation note from the caller]`. Only the
    run's local changes, never `state.task`, so a later resume still sees the original. The
    template choice, the system prompt, each task's `Original Project Task` line, the
    single-file rule and the final commit message read it.
*   **Continues at its first open task.** `TaskManager.resume_point()` puts every failed task
    back to pending the way `reset_task_for_retry` does (the reason archived as
    `Previous attempt:` in `description`), in memory and with one save for the whole plan (a
    save per task rewrote the file once per failed task: 13.8 s for a planted plan of 1000,
    0.015 s now), moves the cursor to the first task that is not terminal, counted from the
    start of the plan, and returns `(index, title)`. The run then starts in that task's
    context through the same flag guided mode uses (`guided_mode_skipped_planning`, switching
    to `task_mgr.current_task_idx`, labelled `[RESUME]`), with one system note in that fresh
    context naming the tasks that failed before and why (`_failed_tasks_note`: the first 10,
    each title and reason cut to 200 characters, then "and k more", because the note is sent
    with every request of the task and the plan is project content). Before, a kept plan
    started in the planning context, where `set_todos` is refused while tasks are open, and
    reached a task only through stuck detection.
*   **Keeps what a task was made with.** A task the run made itself, a code audit fix task,
    stores its findings as `Task.instructions` (section 5b), and every fresh context of a task
    reads them: the one constructor every path uses (`create_fresh_context_for_task`) appends
    the message `_stored_instructions_message(task_mgr, task_idx)` builds for its own index
    (None for a task without instructions), so the switch, the next task after a
    `task_done`, a retry and a resumed run all get them. Before, only the switch read them,
    and finishing the task before a fix task built the fix task's context without its
    findings; earlier still, the findings lived only in the stopped run's history and a
    resumed fix task got back only its generic title. `description` does not hold them,
    because a retry overwrites it with the previous attempt's reason. Like every value in
    `tasks.json`, they are project content the run's own shell can write (see the named
    boundaries below), and they go into every request of the task, so they enter the context
    cut at `_INSTRUCTIONS_MAX_CHARS` (24 000 characters) with the cut said
    (`_bounded_instructions`); the run's own fix prompt, bounded near 20 000 characters by
    whole findings, stays whole.
*   **Skips the template** (the kept-plan guard above).

The coder's answer with open tasks names the continuation, built once by
`_continuation_call(base_dir, deploy_to)`:
`coding_agent(task="complete all remaining tasks", project_path="<folder>", resume=true)`, and
for a run started with `deploy_to` the validated target too
(`..., deploy_to="user@host:/folder", resume=true`): a resumed run without it reaches no server
and refuses its deploy task, and the next run checks the target again as any run does. Every
value is written as a JSON string so it reads back exactly. The target travels in the call,
decided by the caller as before, and is not stored with the plan: `tasks.json` is project
content the run's own shell can write, and a stored target would let that file choose the
server. A content-only run's answer names no call, because its temporary folder holds no plan
to come back to, and its note does not point at one. The main agent's automatic continuation
after a workflow passes `resume` in code (see [WORKFLOW_SELECTION.md](WORKFLOW_SELECTION.md)).
A model that sends a different text without `resume` still gets a fresh plan: that is the rule
for a new request, unchanged.

NAMED BOUNDARIES:
*   **The stored request is project content.** `tasks.json` lives in the project folder, which
    the coder's own `bash` can write, so the stored request and task titles a resume reads into
    the prompt have the trust of `.vaf/codex.md` and `memory.md`, which every task prompt
    already reads whole (section C). The folder's write gate (`project_dir_refusal`) is the
    boundary, and the same gate decides who may resume; a room member resumes the plan stored
    in the room's shared folder, as they could already edit it.
*   **The target-file hint is not re-derived on resume.** A hint taken from a path in the
    original request text (`_choose_base_dir` reads the call's text) is absent in the resumed
    run; the kept plan's task titles name their files (one task per output file).
*   **Two runs on one folder at once** (a resume while another chat's coder works there):
    `tasks.json` is last-writer-wins, as for any two runs. The same-session duplicate guard in
    the dispatch covers the common case.
*   **The workflow validation retry** appends a correction to the step's text and therefore
    plans fresh: a corrected request by design.
*   **The IPC task title** of a resumed child shows the call's text (the note), not the stored
    request.
*   **The automatic continuation after a workflow passes no `deploy_to`.** It has the folder
    from the report's `Full Path` line and nothing else: no built-in workflow template names
    `deploy_to` (grep of `vaf/`: only the coder and `vaf subagent run` read it), a step's
    `args_template` holds unresolved placeholders, and taking the target out of the coder's
    answer text would read text a task title can carry. A deploy task left open there stays
    open, and the answer shows the call with the target for the model to make.
*   **Every stored value has its type at the boundary.** `ProjectState.task` and a task's
    `title`, `description`, `result` and `instructions` are coerced to text when the state is
    built (`coerce_task_title`), and `current_task_idx` to a non-negative int (its digits as
    text read as that int, anything else 0), so a planted list, dict or null in `tasks.json`
    no longer ends the run.

Pinned by `tests/test_coder_task_resume.py`, including two seeded fuzz tests (the call reads
back every folder and deploy target; the keep-or-replace decision against the table above,
where a refused resume must leave the folder unchanged).

### C. Hierarchical Context Setup (Lines ~2200-2400)
*   **`ContextState` Class:** Defined locally to hold `ContextManager`, `history`, `phase`, and `files_created` for a specific scope.
*   **`context_states` Dict:** Stores the state for "main" and every "task_N".
*   **`switch_to_task_context(task_idx)` Helper:**
    *   Saves current state.
    *   If task state exists -> Resumes it.
    *   If new -> Creates **FRESH** `ContextManager` (8k/16k tokens) via `create_fresh_context_for_task()`.
    *   **Completed-Task Glue:** `_build_completed_info()` summarises previously finished tasks and injects them into the new system prompt (prevents "Context Amnesia" without polluting the window).
    *   **Project Codex and session memory** (`PersistenceManager`, `.vaf/codex.md` and `.vaf/memory.md`): read whole into each task's system prompt as `PROJECT CODEX` and `SESSION MEMORY`. They are read and written only in the project's own `.vaf` folder: a `.vaf` that is a link, or a link as either file, is not read and not written (`PersistenceManager.notes_folder`, writes through `vaf.open_for_write`), and a missing `.vaf` is made relative to the checked handle of the run's folder (`expect_folder`), never by path, so a link the run's sandbox put there cannot carry another account's file into the prompt. Nothing is retrieved by relevance (no index, no search), so this is a notebook the model keeps, not a RAG; it adds to it with `update_codex` and `add_memory`. Finding code is the `codesearch` tool's job: on demand, text, regex or symbol (definitions matched by per-language regex), jailed to the project - there is no code graph and no embeddings index for code; the memory store's RAG and graph (`vaf/memory/`) hold what the user and the agent remember, not the project's source. `.vaf/` is never reviewed by the code audit.
    *   **Existing-Files Injection:** `create_fresh_context_for_task()` scans `base_dir` and injects a file list into the task system prompt. Infrastructure entries are excluded: hidden files (`.`-prefix), `.git/`, `.vaf/`, `PARTIAL_*` backups, and named infra files (`.gitignore`, `.gitattributes`, `.editorconfig`, `.env.example`). When no code files exist, the note reads: *"The project directory is empty - call `write_file` to create the first file."*

### Critical: Context Switch + Tool Result Ordering

`switch_to_task_context()` calls `sync_legacy_vars()` which **reassigns the local `history` variable** to the new task context's history. This means any code that runs *after* the context switch and appends to `history` will write into the **new** task context, not the one where the tool was called.

**Why this matters:** `set_todos` triggers a context switch to `task_0` (fresh history: `[system, user]`). If the tool result for `set_todos` were appended to the now-switched `history`, task_0 would get an orphaned `role: tool` message with no preceding `assistant+tool_calls`, which strict providers (e.g. DeepSeek) reject with a `400`.

**How the code prevents it:** At the start of the `for tc in tool_calls:` loop, `_history_at_dispatch = history` captures the reference *before* execution. The tool result is always appended to `_history_at_dispatch`, not `history`. This ensures the result lands in the context where the tool was invoked, regardless of any context switches during execution.

**Safety net (orphans + dangling):** `clean_history` building pre-computes `_valid_tool_call_ids` (all IDs present in `assistant.tool_calls` entries) and silently drops any `role: tool` message whose `tool_call_id` is not in that set, and strips `tool_calls` that never got a response. This prevents residual orphaned/dangling messages from reaching the API.

**Safety net (ordering):** the pass above does not fix *order*. Order can break when a status nudge (the idle-progress message) is appended into `history` mid-tool-loop, wedging a `role: system` message *between* an `assistant + tool_calls` and its `role: tool` results. Strict providers (DeepSeek, OpenAI) reject this with `400 "insufficient tool messages following tool_calls"`. `_normalize_tool_adjacency()` (`vaf/tools/coder.py`) runs on `clean_history` before every send and guarantees the contract: each `assistant + tool_calls` is immediately followed by exactly one `role: tool` per `tool_call_id`, in order, relocating any wedged system/user message to *after* the tool block. It pairs responses via FIFO queues, so a provider's positional ids (`call_0`, `call_1`) that recur across turns bind to the assistant that owns them. It is idempotent and provider-agnostic (harmless on providers that were already lenient). The mid-loop nudge sites (the idle-progress nudge and the final-retry `task_done` branches) also answer the pending `tool_call` before they `continue`. Regression cover: `tests/test_tool_adjacency_normalizer.py`.

---

## 4. The Agentic Loop (`while True`) (Lines ~2600+)

This loop runs until the project is complete.

### D. Tool Schema Generation (Dynamic)
Inside the loop, `current_tools` is generated dynamically based on state:
*   **IF `task_mgr.has_plan() == False`:**
    *   **Allowed:** `set_todos`, `read_file`, `list_files`.
    *   **Hidden:** `write_file`, `task_done`.
    *   **Goal:** Force the agent to plan.
*   **IF `task_mgr.has_plan() == True`:**
    *   **Allowed:** `write_file`, `edit_file`, `read_file`, `list_files`, `codesearch`, `web_search`, `python_sandbox`, `run_tests`, `render_check`, `browser_agent` (not while the run is bound to a sandbox environment, see below), `git_log`, `project_history`, `project_rollback`, `code_audit`, `task_done`, plus plug-and-play runtime tools. `render_check` and `browser_agent` are the two halves of the visual verify loop: one look (errors, console, rendered text) versus driving the page (click, fill forms, walk a flow) - `render_check`'s own description defers anything interactive to `browser_agent`, which is why the task branch carries its own `browser_agent` schema entry instead of relying on the main-context plug-and-play copy. `edit_file` (surgical search/replace) is preferred over `write_file` for changing an existing file; `git_log`/`project_history`/`project_rollback` run against the real project repo (not the `run_tests` sandbox), so a task step can find a known-good version and restore it.
    *   **Every context, the task phase included:** `bash` (the kernel-jailed workspace shell, or the run's sandbox environment; see "Working in a sandbox environment" and "`bash`" below). It was planning-only to keep task schemas small for local models; a live task run without it faked an npm package into `node_modules` by hand and committed probe files, so the one schema entry is the smaller cost.
    *   **Planning/main context only:** `git_init`, `git_add_commit`, `git_status`, `web_fetch`, and the plug-and-play tools the allow-list below admits - among them `host_bash` and `python_exec`, which reach the host (see "Dispatch-side enforcement").
    *   **Hidden:** `set_todos` (to prevent re-planning loops).

#### The coder tool allow-list (whitelist)

Above the per-phase rules sits one question the phases do not answer: **which tools does
a coding agent work with at all?** That is a whitelist,
[`CODER_ALLOWED_TOOLS`](../../vaf/core/coder_tools.py) - files, code, git, shell, tests
and lookups - and it is what the plug-and-play discovery is filtered against.

It replaced a blacklist, and the reason is measurable rather than aesthetic. Discovery
walks `vaf/tools/`, instantiates every `BaseTool` subclass it finds and excluded exactly
three by name, so every tool the product gained anywhere landed in the coder's request.
A captured live request carried **130 tools**: 11 for mail, 20 for messengers, 9 for
calendars and contacts. OpenAI refuses more than **128** functions per request, so that
request was answered with `Invalid 'tools': array too long. Expected an array with
maximum length 128, but got an array with length 130 instead.` on the FIRST loop of every
OpenAI run. Veyllo, DeepSeek and the local server enforce no such limit, which is why it
stayed invisible until the provider changed. The same request after the whitelist carries
42 tools.

**Where it is applied is load-bearing.** `_apply_tool_allowlists()` runs at the ONE
chokepoint where the finished list exists: after the ~24 tools the loop appends by hand
and after `tools_schema.extend(plug_and_play_tools)`. Filtering the context schema alone
leaves both allow-lists out of everything appended afterwards - the first attempt at this
change did exactly that and the captured request was still 130 tools. The same chokepoint
is what now also applies the **account** allow-list (`caller_allowed`) to the appended
tools; before, an account-forbidden tool still reached the model's schema and was only
stopped by the dispatch-side refusal, which reads as a hallucinated call rather than as a
tool that should never have been offered.

Configurable and admin-only: `coder_tool_allowlist` replaces the set,
`coder_tool_allowlist_extra` adds to it (see
[CONFIG_SCHEMA.md](../setup/CONFIG_SCHEMA.md)). `CODER_REQUIRED_TOOLS` is unioned back in
regardless, so a typo in an override costs optional tools instead of producing a coder
that cannot call `set_todos` or write a file. Pinned by
`tests/test_coder_tool_allowlist.py`, including the ordering above and a guard that every
tool the coder advertises is one the list actually permits.

#### Dispatch-side enforcement

The schema filter decides what the model SEES; what the coder RUNS is decided again at
dispatch. Before, the coder asked only the account allowlist there: its own allow-list was
never enforced, so a discovered tool ran whenever the model named it (the admin-only
`create_agent_tool` among them), and `host_bash`/`python_exec` ran with no confirmation from
any lane, including a messaging channel. Now:

1. `_coder_dispatch_refusal()` asks the questions only this lane has, by the name the MODEL
   used (an alias such as `web_search` is authorised as itself): the coder allow-list (a name
   outside it is refused, not only hidden) and the account allowlist, whose ANSWER travels
   into the coder's process as data and is asked with the framework's rule (`_account_lets`,
   which calls `allowlist_permits` in `vaf/core/tool_dispatch.py`), so a tool granted only by
   name (`host_bash`, `python_exec`) is neither offered nor run for an account whose list does
   not name it - the schema chokepoint asks the same helper;
2. every local tool then RUNS through the framework's `ToolCaller` (`_coder_funnel()`), the
   pipeline every other lane shares: the declarative policy (`admin_only`,
   `channel_restrictions`), the account allowlist again where a resolver is registered, the
   identity assignment, the input repair, the audit line, and a bounded run on each tool's own
   declared budget. The two calls the loop answers inline (`web_fetch`, `web_deep_search`: no
   tool object runs) get the policy from `_coder_dispatch_refusal` instead. Before any of
   this, and before the doom-loop signature (a `json.dumps` of the arguments), the loop asks
   `decode_arguments` about the arguments it will actually use, the `set_todos` list fix
   included: text that is not an object, or an object nested deeper than 100 levels, is
   answered with the funnel's refusal and never run, where such a value used to end the
   whole coder run. Two bounds end the run, because a refused call never reaches the
   doom-loop detector and every reply resets the idle clock (`_repeated_refusal`): the same
   refused call three times in a row (same tool, same raw argument text by hash, same
   refusal; the rule three identical write errors follow), and refused calls of any kind ten
   times in a row, since varying the arguments slightly escapes the first (measured: without
   a to-do list, all 120 scripted requests of a run were used). Any call that gets past the
   refusal resets both. These stops and the write-error stops leave the loop through the
   common end, so the work is committed and the outcome carries the project folder, the
   files the run created, if any, and the open tasks after the stop's report, which comes
   first and keeps the run a failure (`_stopped_outcome`). Every tool answer of one batch, early refusals included, goes into
   the history that holds the assistant message owning the calls, taken once before the
   batch (and again after a failed context switch, whose rollback state is a copy):
   `set_todos` switches `history` to a fresh task context, and an answer that landed there
   had no owning call and was dropped before the next request. The answers stay with the
   context that asked for them; a fresh task context does not send them again. The loop that
   shows a call's arguments on screen catches `RecursionError` as well, so text too deep to
   decode no longer reaches the stream handler, which ends the run.

There is **no confirmation gate** in this lane. Deliberate: the coder runs unattended and
uses its tools at full strength, `host_bash` included and also for a chat that started on a
messaging channel, for an account that may use them - the account allowlist is that
decision, exactly as for a workflow step. Because no call here is confirmed (`_call_confirmed`
is False), `host_bash` reads its command with the `host_unattended` profile and `python_exec`
checks its code the same way: both refuse a network share or Windows device path
(`share_path`, [SANDBOXING.md](../security/SANDBOXING.md)): on Windows opening a share on
another computer sends the account's login to it. `python_exec` keeps its own check (a
standing or a chat grant for the person); the chat's grants cross into the child as tool names
(`VAF_CHAT_TOOL_GRANTS`), bound to the identity the spawn already carries. Every inner call
gets the caller's identity through the funnel's one assignment rule
(`assign_declared_identity`), which also delivers a declared `username` the coder's old copy
never passed; the coder's own helper for it (`_as_the_caller`) is gone with the conversion.
Pinned by `tests/test_coder_dispatch_gate.py` and `tests/test_coder_identity_boundary.py`.

The funnel's bounded run was the reason the coder used to call `tool.run()` itself: it would
have cut a long build at the generic 120 seconds. The coder's shell, test runner and host
Python now declare their own budgets (`BaseTool.budget_seconds`, see
[TOOL_SUPERVISION.md](TOOL_SUPERVISION.md)), so the funnel waits as long as each of them may
run. What the coder's funnel deliberately leaves out: the confirmation gate (unattended, see
above), the result cap (the coder handles its own output) and an embedder's authorizer (a
callable cannot cross into the coder's process - NAMED BOUNDARY, the account allowlist's
answer crosses instead).

### E. LLM Interaction & Safety Nets
*   **Call:** `requests.post(_llm_chat_url, ...)`, streamed, straight to the provider's OpenAI-compatible endpoint (or the local server); the body's per-model parameters (token-limit key, temperature, `reasoning_effort`) come from `api_backend.openai_request_params`, the implementation the SDK lane uses.
*   **429 (rate limit):** the provider names its own wait (`Retry-After` header or "try
    again in 186ms" in the body); the coder parses it with the shared
    `api_backend.rate_limit_wait_seconds()`, sleeps, and re-enters the loop, bounded by the
    same wall-clock budget as the SDK lane (`api_rate_limit_wait_max`). Past the budget the
    run ends with the provider's own message (`rate_limit_exhausted` in `events.jsonl`); a
    successful request resets the budget. Before this branch existed, one 429 killed the
    whole run via the generic non-200 return. For a provider that publishes its request
    limits (`veyllo`), all three chat requests (the stream, `_llm_verify_call`, the audit
    calls) go through `send_gated` with the key's request gate (`vaf/core/rate_limit_gate.py`,
    shared with the chat lane in the same process): nothing is sent while the window is
    closed, and the 429 wait is the gate's exact hold (`coder_rate_limit_wait`), not capped by
    `api_retry_after_max` (one answer holds at most 600 s). A wait for a window that was
    already closed before the request is shown in the TUI and counted against the same
    budget. A hold longer than what is left of the budget ends the run at once without
    sending (`rate_limit_exhausted` with `held`).
*   **Lost connection:** `connection_failure()` (`vaf/core/connection_failure.py`) reads from
    the exception's causes what happened, never from its words, and only `lost` is tried again:
    a refused or reset connect, a stream that broke off (also a TLS one cut off by an EOF), a
    host name that does not resolve, a connect that timed out. The run waits 3, 6, 12 and
    24 seconds (`_RECONNECT_WAITS`) and sends the same request again. History, plan and files
    are untouched by a failed try, it is no loop of the task (neither in the run nor in the
    panel), and it counts as activity for the idle watchdog. The count ends with an answer
    that arrived whole, not with a 200, because a provider sends the 200 before it drops the
    same long stream again. The waits plus the time spent on connects without an answer are
    bounded by `_RECONNECT_BUDGET` (90 s): in API mode one connect takes at most
    `api_timeout_connect`, and a retry's at most what is left of the budget
    (`_model_timeout`). Resolving a name is outside that timeout, and a host with several
    addresses gets it for each. While it waits, the action line reads "No connection to
    DeepSeek - next try in 6s (2 of 4)"; the first whole answer after it is announced as
    "The connection to DeepSeek is back." Stop ends the wait on both paths: an inline run
    asks for it four times a second and leaves through the common end (without asking the
    model for a README, which could not answer); a coder in a process of its own is
    terminated with its process tree.
    *   A connection that breaks off after the model's `finish_reason` ends the answer like
        `[DONE]` (`_stream_lines`): the run has acted on that finish already, and a second
        request would save a cut-off file twice.
    *   **Not tried again:** a refused certificate or TLS setting, a proxy that does not pass
        the request on, a malformed address, every HTTP refusal (400, 401, 403, 5xx), and
        silence for the whole read timeout (300 s, before or in the middle of an answer): one
        such try costs more time than the whole outage budget and is billed again.
    *   **Local mode:** a server that refuses the connect is not running, so the run ends at
        once and says so; it starts none (one model server only). A local stream that breaks
        off is tried again like any other.
    *   **Named boundary:** a server that closes a stream without an error, without
        `finish_reason` and without `[DONE]` cannot be told from one that never sends those
        two, and its answer is taken as it is. Chunked HTTP reports a cut stream as an error.
*   **When the model cannot be asked any further** (the cases above, and a 429 or a request
    limit past its budget), the run ends with `_unfinished_outcome()`. Its first line is
    `Error:`, one short cause with the provider's label, and how much exists ("The job is
    not finished, but 2 files were written and kept."; a continued plan that wrote nothing
    counts the files of its earlier runs, only those inside the project folder). That order
    is deliberate: a workflow shows only the first 200 characters of a failed step. Then
    come what to do, the provider's own words in quotes, the files `write_file` and
    `edit_file` recorded in this run (each once, by its path in the project, at most 10),
    the task status and the call that continues the plan. The opening keeps it a failed call
    for every lane; the rest keeps the main agent from saying that nothing was built. The
    exception's own text is never quoted for a connection failure, because an address in it
    can carry a key or a proxy's password. `events.jsonl` has `llm_connection_error` with
    the kind as `failure`. Any other exception while asking or reading may be VAF's own
    mistake: the answer blames nobody and the exception is only in the log
    (`llm_stream_error`).
*   **400 (context):** a 400 whose text mentions context/length/tokens triggers the
    compression ladder (3 levels, down to system prompt plus one sentence), capped by
    `_MAX_COMPRESSION_LEVELS`: a 400 that survives the last level was never a context error,
    so the run stops and reports the provider's message instead of re-sending it forever (a
    live run re-sent an identical 75-character request 64 times). The word test over-matches
    deliberately survivable-ly: e.g. OpenAI's tools-array-too-long 400 contains "length" and
    "maximum". The response body is logged as `llm_request_failed` in `events.jsonl` - the
    status alone answers nothing. The body is shown, logged and returned without the API key
    (`api_keys.hide_key`, as in the SDK lane), hidden before anything is cut.
*   **Idle watchdog (`AgenticLoop.should_continue`):** a run ends after two minutes without activity. Activity is the model's reply AND every tool result (recorded where all results are appended): only the reply used to count, so a five-minute `browser_agent` call read as a model that had stopped responding and the next loop start ended the run as PARTIAL.
*   **Zombie Detection:**
    *   Tracks `idle_loop_count` (loops with text but no tool calls).
    *   **IF count > 3:** Injects `🛑 SYSTEM OVERRIDE: STOP THINKING. CALL A TOOL.` logic.
*   **Fake Completion:**
    *   Scans text for "I am done", "Finished".
    *   **IF** text says "done" **AND** no `task_done` tool call:
    *   **ACTION:** Injects `You claimed completion but didn't call task_done. Call it now.`

### F. Stuck Detection with Goal Verification and Retry Stages
A task that stays on the same index for more than 15 loops is never blindly marked completed. The flow is:

1.  **Goal verification** via `_verify_task_goal(task_title, task_files, base_dir, linter_active, llm_verify)`:
    *   Deterministic first: if the task wrote files (`task_file_map[idx]`), they must exist, contain no template placeholders and no linter error may be active.
    *   Without file evidence (the goal may already be implemented by an earlier task), one bounded LLM check runs (non-streaming, temperature 0, 1000 tokens, 90s timeout): "Is this goal already fully implemented? YES/NO plus one line of evidence" against the main deliverable (`_pick_main_deliverable`). Reasoning models may spend their whole budget thinking and leave `content` empty - the call falls back to `reasoning_content`, and the verdict parser takes the LAST standalone YES/NO in the text (a chain of thought ends with its conclusion). Any error or ambiguity counts as NOT verified.
2.  **Verified:** task completes with result "Auto-completed after stuck detection - goal verified: ...".
3.  **Not verified, retry budget free:** one immediate retry - the task resets to `pending`, the failed task context is dropped (`context_states.pop`), a fresh context is created and a system hint describes the failed attempt. The loop budget restarts.
4.  **Retry exhausted:** the task is marked **failed** (`TaskManager.fail_current_task`) with the reason. The run continues with the remaining tasks.
5.  **Final retry round:** at every all-done exit point, `_next_round()` runs: first `_maybe_start_final_retry()`, once per run - failed tasks are reset to pending and re-attempted with enriched context (completed-task summaries, project file list, failure history); tasks failing again stay failed. Then `_maybe_start_audit_round()`, the code audit (section 5b).

`TaskManager.is_all_done()` uses terminal semantics (completed, failed or skipped) so failed tasks cannot keep the loop alive; `is_all_completed()` distinguishes the strict success case. The final summary reports failed tasks explicitly and signals `[VAF_CODING_AGENT_STATUS: PARTIAL]` - a stuck task never produces a silent fake COMPLETE.

The inactivity auto-complete (idle with files present) runs the same deterministic verification before completing; unverifiable tasks stay open and escalate into the stuck flow above.

---

## 5. Tool Implementation Logic (The Big IF/ELIF Block)

### `set_todos`
*   **Single-File Rule (code-enforced):** `_detect_single_file_deliverable(task)` checks the original task for explicit single-file phrasings (German and English, e.g. "einzelne HTML-Datei", "single html file", "everything in one file"). If the model submits more than one task for a single-file deliverable:
    *   First violation: **REJECT** with the instruction to submit exactly one task.
    *   Second violation: **AUTO-COERCE** - the supervisor replaces the plan with exactly one task derived from the original task text. No planning loop is possible.
    *   The auto-generated TODO path applies the same rule (exactly one auto task for single-file deliverables).
*   **Title normalization (data-model invariant):** todo items must be plain strings, but models (esp. DeepSeek) sometimes send dicts like `{"text": "...", "status": "pending"}`. Titles are coerced to text at the data-model boundary - `coerce_task_title()` + `Task.__post_init__` (`vaf/core/persistence.py`) - so BOTH a fresh `set_todos` call and loading/resuming a previously-persisted plan (`ProjectState.from_dict`) get a string title. A raw dict otherwise crashes any downstream `title.lower()` / `title[:N]`; on Python 3.12+, where slices became hashable, `dict[:50]` raises `KeyError: slice(None, 50, None)` rather than a TypeError. A malformed `tasks.json` self-heals on the next save; `coder._todo_item_text` delegates to the same helper.
*   **Validation:** Checks if `tasks` list is valid.
*   **Phase Check:**
    *   **IF** called during execution phase: **BLOCK** ("Cannot modify TODOs during execution").
    *   **ELSE:** Parses tasks into `TaskManager`.
*   **Context Switch:** Immediately switches context to `task_0`.

### `write_file` (Lines ~5900)
*   **Pre-Check:**
    *   **IF** no TODOs set: **BLOCK** ("Call set_todos first").
*   **Meta-file Guard (phase-aware):** `_meta_file_block_reason(path, phase)`. Scratch/planning files (`plan.md`, `structure.md`, `notes.md`, `todo.md`, `design.md`, `layout.md`, `read_chunks.py`) are **always** blocked, in every phase. `README.md` is **doc-gated**: blocked during planning/build (`main`/`task_N`) but written by the dedicated DOCUMENT phase (see section 6a). Arbitrary docs (`docs/api.md`, `article.md`) are normal deliverables and are not gated. Returns a blocked error to the LLM.
*   **Template Validation (soft guidance only):**
    *   **IF** target file is a template file:
        *   Reads original file.
        *   Checks for presence of key structural tags (`<nav>`, `id="hero"`, `def main`, etc.).
        *   **IF elements are missing in new content:** Logs a **warning** to the TUI stream. Write is allowed to proceed.
        *   **IF structure is preserved:** Logs a confirmation note.
    *   Placeholder check (`{{PLACEHOLDER}}` still present) **blocks** `task_done`, not `write_file`.
*   **Diff Generation:**
    *   Calculates diff between old and new content.
    *   Updates TUI Code Preview.
*   **Execution:** Calls `filesystem.write_file`.
*   **History Content Strip:** After a successful write (judged by `_loop_call_failed`, see section 5b), the `content` argument in the matching assistant tool-call history entry is replaced with `[content omitted - N bytes written to disk]`.
*   **Post-Action Linting:**
    *   Calls `_run_linter_for_files`.
    *   **IF Errors:** Sets `current_state.linter_errors_active = True`.
    *   Injects system message with error details.

### Final verdict: edits count as outcomes
The end-of-run SUCCESS/FAILED split keys on `files_created` (the create
bookkeeping), which stays empty for a run that only MODIFIED existing files -
the everyday "add a section to the README" case reported "Task Failed - No
files were created" over a committed, successful edit. Before the split,
`_rescue_edited_outcome` re-checks an empty list against git
(`_detect_run_changes` since the run baseline); a non-empty answer IS the
outcome, and only a run that truly changed nothing keeps the failure message.

### `task_done` (Lines ~5287-5823) - The Enforcement Gate
*   **Gate 1: "No Files Created"**
    *   **IF** task type implies creation (e.g. "create script") **AND** `files_created` is empty:
    *   **BLOCK:** `🚨 CRITICAL ERROR: HALLUCINATION DETECTED! No files created.`
    *   **Action:** Force agent to retry loop.
*   **Gate 2: "Unresolved Placeholders"**
    *   **IF** any written file still contains `{{PLACEHOLDER}}` markers:
    *   **BLOCK:** Task is not truly done - agent must replace all placeholders.
    *   Template *structure* changes do not block `task_done`. Only unfilled placeholders do.
*   **Gate 3: "Linter Errors"**
    *   **IF** `has_recent_linter_errors` is True:
    *   **BLOCK:** `🚨 TASK_DONE BLOCKED - LINTER ERRORS!`
    *   **Action:** Force agent to fix code.
*   **Gate 4: "Consecutive Calls"**
    *   **IF** agent calls `task_done` > 3 times in a row without doing work:
    *   **BLOCK:** "Stop calling task_done. Do the work."
*   **Success Path:**
    *   Marks task as `completed` in `TaskManager`.
    *   **IF** more tasks remain:
        *   Calculates next task index.
        *   Calls `switch_to_task_context(next_idx)`.
        *   Resets loop.
    *   **IF** all tasks done:
        *   **Executes `break` statement** to exit the main `while True` loop.
        *   Returns final summary string to Main Agent.

### `web_search` (Lines ~5950)
*   **Planning Mode:**
    *   Injects reminder: "Call `set_todos` NOW based on these results."
*   **Execution Mode:**
    *   Injects reminder: "Use these results to call `write_file`."

### `python_sandbox` (Lines ~5850)
*   **Execution:** Runs code in `vaf.tools.python_sandbox`.
*   **Context:** Returns output (stdout/result) to the LLM history.
*   **File-Write Guard:** Before execution, the submitted code is scanned for file-write patterns: `open(..., 'w'/'a')`, `.write(...)` on non-stdout/stderr/StringIO handles, and direct references to `base_dir`. If any pattern matches, the call is **BLOCKED** and the LLM is instructed to use `write_file` instead.

### Working in a sandbox environment (`vaf/core/environments.py`)
*   **Binding:** after `base_dir` is decided, the run looks for the caller's PROJECT environment whose `/workspace` is exactly that folder (`EnvironmentManager.bind_for_project`, on resolved, case-normalised paths). An explicit `coding_agent(environment=...)` must be such an environment for this folder and is refused otherwise; without it, an environment that exists for the folder is used on its own, so the automatic continuation and a workflow step pick it up with no extra argument. A content-only run binds none. The binding is a local of the run, never instance state.
*   **Crossing the process boundary:** the id goes to the child as the argument `--environment` (`vaf subagent run coding_agent`), never as an environment variable (Rule 4.5). The child decides the binding itself, after its own `base_dir`.
*   **What changes:** `bash` runs its commands in that container (`exec_in`, `/workspace`, the environment's network and installed packages); `bash(as_root=true)` runs one command as root there, for system packages - the coder's root lane, see [SANDBOXING.md](../security/SANDBOXING.md) - and hands what it leaves in `/workspace` back to the project's owner; `bash(background=true)` starts a dev server there, stopped on every exit of the run (the summary, an early return, an exception: `_ends_with_the_run` wraps `run()`) unless `keep_running` is set, and the run's summary names the ones still running. `timeout` (default 120, at most 300 seconds) is in the schema in both modes, bound or jailed, so an install that needs longer can ask for it. `run_tests` runs in the project itself instead of a copy, so what the tests write lands in the project, and that instance reports `permission_level="write"` (the class stays `read`). The schemas the coder advertises for both say so. `host_process` is on the coder's allow-list to read and stop those processes. `render_check` renders inside the environment (its schema says so: localhost is the environment itself, any bind address works). `browser_agent` is not offered while bound - the personal browser never joins an environment's network - and a call aimed at `/workspace` or a `localhost` address is refused with a pointer to `render_check` (`_environment_browser_refusal`); a live run had spent five and a half minutes sending it to `file:///workspace/index.html`.

### Deploying to a server (`deploy_to`)
*   **Who decides:** the main agent, from what the person asked. `coding_agent(deploy_to="user@host[:port]:/folder")` names the ONE SSH server and folder a run may put its result on, `deploy_to="ftps://user@host[:port]/folder"` (or `ftp://` without encryption) the ONE web space with FTP; without it the run reaches no server at all.
*   **Checked before anything is built** (`_deploy_target`, parent and child alike): the format, a folder that is not `/` (over FTP the login folder `/` is allowed: an FTP login is usually locked into the account's own space, and on many web spaces that folder is the site), and that the server is one this account already confirmed. The coder runs unattended and nobody could be asked about a new fingerprint or certificate, so a new server is refused at once with the call that confirms it in the chat (`ssh(server=..., command="true")` or `ftp(server=..., action="list")`).
*   **Crossing the process boundary:** the argument `--deploy-to`, like `--environment`, never an environment variable.
*   **The text form reads back as itself.** The child and a continuation check `str(target)` again, so the check must be idempotent: only the server side is stripped, and a folder that starts or ends with whitespace (any `str.isspace()` character: a space, a line break, U+2028, a no-break space), as written or after `normpath`, is refused (`_deploy_folder_refusal`), and so is a folder that is not valid text (a lone surrogate, which neither the argument nor the continuation call can carry). Before, `user@host:/var/www/site/ /` normalized to `/var/www/site/ `, whose text form the next check stripped to the parent folder, and `ftps://user@host/ /` became the login folder `/`.
*   **Continuing:** an answer with open tasks names the target in its continuation call (`_continuation_call(base_dir, deploy_to)`), so a resumed run can still deploy; the target is checked again there, and it is never stored with the plan (see "The plan store" in section B).
*   **In the run:** `ssh` is registered for that run only (never auto-discovered; `"ssh"` is in `MANUALLY_ADDED_TOOLS`), advertised in every context with its server in the description, and every call passes `_deploy_refusal`: pinned to that server, `run`/`upload`/`download` only (no `install_key`), uploads and downloads under the folder, and a relative `local_path` is the project's (`dist`), not the chat workspace the ssh tool reads a relative path against. `upload` takes the built folder whole (see the ssh tool). The account allowlist still decides whether the account may use `ssh` at all.
*   **Over FTP** the same holds for the `ftp` tool (`"ftp"` in `MANUALLY_ADDED_TOOLS`, registered and advertised only for an `ftps://` or `ftp://` target): `list`/`upload`/`download`/`delete` under the folder, pinned to that web space. A run gets the one tool its target names, never both: an ssh call in an FTP run is refused with a pointer to `ftp`, and the other way round. `host_bash` refuses the FTP clients (`ftp`, `lftp`, the `ncftp` tools) and `curl`/`wget` with an `ftp://` or `ftps://` address (`ftp_transfer`), and `bash` in a sandbox environment refuses those and any `ssh`/`scp`/`sftp` login (an environment can have network), so the pin cannot be stepped around.

### `bash` - kernel-jailed workspace shell (`vaf.tools.bash` → `vaf.tools.workspace_exec`)
*   **Purpose:** The coder needs a real shell for its project (run scripts, `npm`/`pip install`, run the app), but must never be able to touch VAF's own source or itself and break the running system.
*   **Registration:** `BashTool(base_dir, environment=..., owner_scope=..., owner_role=..., scratch=...)` is bound to the coder's workspace at registration (like the git tools), so the shell defaults to the project and confinement is scoped to exactly that directory. With no workspace bound it **refuses** rather than fall back to the process cwd. `owner_scope`/`owner_role` are the run's caller, bound by the coder (never a model argument, so `identity_kwargs` stays empty): `run_in_workspace` takes them as required keywords and asks `project_dir_refusal` for the folder on every call, so the jail is never rooted in another account's tree whatever handed the folder in. `scratch=True` marks a content-only run's `tempfile.mkdtemp` folder, which lies outside every account's tree and is allowed only inside the system temp folder. Every workflow lane gets the same binding from the engine: `WorkflowEngine` replaces the `bash` of its tool set with a copy bound to the run's identity (the runners build theirs bare in `workflow_primitives`), so the folder it assigns as `base_dir` is asked for the person who started the run. Bound to a sandbox environment it runs in that container instead (see "Working in a sandbox environment"); `as_root` without one is refused.
*   **Confinement (kernel, not string-filtering):** `run_in_workspace` runs the command inside a **bubblewrap** jail on Linux - the workspace is bind-mounted read-write (edits persist); the system (`/usr`, `/bin`, `/etc`, ...) is read-only; the VAF repo, `~/.vaf`, secrets and the docker socket are **not mounted** (they do not exist for the command); env is `--clearenv`'d (tray API keys never leak) and the network is `--unshare-net`'d (host loopback services like the memory DB are unreachable). The workspace is held as a handle and checked inside the jail, before the command, to be the folder that was judged (`vaf.core.folder_mount`; a link swapped in meanwhile is refused with rc -2). Without a bubblewrap that can start a namespace (one probe per process) it falls back to a container with only the workspace mounted and `--network none`, carrying the same check on a daemon that shares this kernel; with neither it **refuses** (never a raw host shell).
*   **Docker is refused:** the host docker socket is host-root-equivalent and cannot be safely policed by inspecting the command string, so `bash` refuses any `docker` invocation up front. Host/docker tasks go through `host_bash`, which the coder may call itself (see "Dispatch-side enforcement").
*   **Command classifier:** `vaf/core/command_policy.py` runs with the `jailed` profile - it refuses only what would reach the machine or the jail root (fork bomb, block-device write, recursive delete of a protected root), also when it is carried inside `bash -c '...'`, `eval` or behind a wrapper's options, and inside compound commands as bash reads them (braces, `if`/`for`/`while`/`case`, functions, past comments and heredocs, `env -S`, `find -exec`). A program named by an expansion (`$X -rf /`, a glob, `$'...'`), decoded text piped into a shell and PowerShell's encoded command are refused here too (`opaque_command`), with the plain form in the refusal. A network fetch piped into a shell is NOT refused here, because `--unshare-net` means it fetches nothing, and `rm -rf node_modules` is ordinary work in a disposable workspace. Defense in depth; the real safety is the jail. In a sandbox environment the same profile runs with the environment's network: the fetch is then real (the environment is the confinement), and a login to or an upload onto another machine is refused in addition (`remote_login`, `ftp_transfer`), so the deploy pin holds.

### `run_tests` (`vaf.tools.sandbox_test_runner`)
*   **Purpose:** Give the coder a sanctioned way to actually run its project's tests and get the **real** pass/fail, instead of guessing "tests pass".
*   **Execution (no environment bound; with one, see "Working in a sandbox environment" above):** Copies the project into a fresh `/tmp/vaf_tests_<id>` dir in the CALLER's scratch environment (`vaf/core/environments.py`, a container of their own; `identity_kwargs=("user_scope_id", "user_role")`), runs `python3 -m pytest -q` under an in-container `timeout -s KILL`, returns the summary, and removes the copy in a `finally`, so nothing the tests write reaches the project. The copy holds what a file tool would read for the caller (`walk_allowed`; the result says how many entries it left out), excludes `.git` and runs as an unprivileged user (the internet is reachable, so the command may pip or npm install what the tests need), so it is not a host shell: a `git ...` or OS-package-install command sent as the `command` is rejected up front with a redirect to `git_log`/`project_history`/`project_rollback` (real repo) or `edit_file`/`write_file`, instead of failing silently and burning loops.
*   **History budget:** `run_tests` output shares `read_file`'s larger char limit so the pytest summary is not truncated out of the LLM history.

### `render_check` (`vaf.tools.render_check`, core `vaf/core/browser_render.py`)
*   **Purpose:** The visual half of the verify loop: `run_tests` proves the logic, `render_check` proves the page. The coder opens an HTML file it just wrote (or a URL) in the sandbox browser and gets back a developer's report - page errors, console output, failed requests (HTTP 400+), requests to other hosts, final URL/title, and the rendered text - so "the page works" is an observation, not a claim. Text-first by design: the coder has no vision lane, and the report must carry the loop on its own.
*   **Registration:** `RenderCheckTool(base_dir, environment=..., owner_scope=...)` next to `run_tests`, unconditionally (the schema is advertised in every mode). Bound to a sandbox environment it renders inside that container (`EnvironmentManager.render`, a headless shell on the environment's own network; see "Working in a sandbox environment"), and what follows here is the unbound path. Relative targets resolve against the project directory. The same class is the main agent's registry tool (default constructor), so the account allowlist governs both lanes under one name.
*   **Execution:** Project files ride the existing workspace mirror into the browser container (`file:///home/browser/Workspace/...`, jailed to the caller's own project root); `localhost` URLs are rewritten to `host.docker.internal` and reach host dev servers that listen on `0.0.0.0`. While a user or agent run holds the browser it answers busy instead of hijacking the visible tab. See the render_check section in `BROWSER_AGENT.md`.
*   **The screenshot in the chat:** each look's picture is announced as a check picture (`purpose="check"`). The coder child inherits the `coding_agent` call's id as `VAF_TOOL_CALL_ID`, so the web UI draws the run's screenshots inside that step, or as one sideways strip when the turn is folded, instead of a pile of attachments under the answer.

---

## 5a. Deterministic guardrail phases (ORIENT → PLAN → BUILD → DOCUMENT)

Two always-run, deterministic phases wrap the planning/execution loop. They are guardrails (like the guided/template rails): fixed stages that lead even a weak model, rather than prompt hints it can ignore. Both are gated `not skip_template` (skipped in CONTENT_ONLY).

*   **ORIENT (before planning) - `_build_orientation_summary(base_dir)`:** a bounded, pure-Python project scan (no LLM). It lists the existing file inventory (`_project_walk`, depth/file caps: what a file tool would refuse and what lies outside the project are left out, here and wherever VAF itself reads project files into a prompt or returns a finished file of a content-only run; the project is the folder the run started with, so one that is replaced by a link during the run has nothing in it any more) and the heads of existing docs, then injects that summary into the planner's `system_prompt` via the `orientation_summary` variable in the `<context>` block. This supplies the existing-project file context through `existing_files_info`, so the planner sees the real files and edit tasks start grounded in the project rather than producing no changes. A fresh/empty project yields a short no-op notice. Deterministic by construction: the inventory is baked into the planner's first request, and the scan cannot loop.
*   **DOCUMENT (after the task loop, before `_final_commit`) - `self._run_document_phase(...)`:** creates or updates the README to reflect this run's real changes.
    *   **Change detection:** `_detect_run_changes(base_dir, run_start_sha)` diffs the working tree against `_run_start_sha` (HEAD captured right after `_ensure_git_repo`; the git-empty-tree when there is no baseline) plus untracked files - `git diff --diff-filter=ACMR` + `git ls-files --others`. If only docs changed, it is a no-op.
    *   **Single-shot, not a loop:** the model is asked **once** (`self.query_llm`) for the README content; Python then writes it. The model has **no tools** in this phase, so it cannot derail or touch source.
    *   **Positive allowlist:** writes only a top-level README (exact `readme` stem + doc extension via `_is_readme_name`) or `docs/**`; the target is symlink- and containment-checked (`_doc_target_is_safe`) so the write can never follow a link out of the project, and it is opened with `vaf.open_for_write`, which refuses a link at the name at the moment of the write and never writes VAF's own state. The coder's other host-side writes into the project (the default `.gitignore`, the `PARTIAL_` backup of a truncated `write_file`, the template files) open the same way: the project is `bash`'s bind-mounted workspace, where a jailed command can leave a link at any of those names.
    *   **Non-destructive:** create-mode without an LLM answer writes a minimal deterministic README; update-mode never overwrites a good README with a stub or a materially shorter/truncated regeneration (kept-existing guard). Leaked `<think>` reasoning and wrapping code fences are stripped only when unambiguous.
    *   The written doc lands in the same `_final_commit`. The whole phase is exception-isolated so a failure never skips that commit.

## 5b. Deterministic gates (dispatch-level, code not prompt)

The prompt has always stated these rules ("run_tests must be green before `task_done`", "read before you edit") and the measured reality is that models ignore stated rules under pressure - the linter gate exists as code for exactly that reason. Each gate's decision logic is a **module-level pure function** (the `_verify_task_goal` pattern), unit- and mutation-tested in `tests/test_coder_gates.py`; the dispatch hooks answer the pending tool call before `continue` (tool-call adjacency).

*   **Verify-before-done** (`_unverified_done_reason`): `task_done` is blocked while something was written after the last GREEN verification - `run_tests` answering `TESTS PASSED`, or a `render_check` report whose own `Page errors` line reads none (`render_check.report_has_no_page_errors`; the phrase in the page's title, text or console never counts). Order is tracked per task context (`ContextState.last_write_seq` / `last_green_verify_seq`, fed from the central result-append), so a retry starts clean. Two containment rules keep the gate from becoming a dead loop: it only demands lanes that exist (render_check when web pages were written, run_tests when the project has test infrastructure - `_project_has_test_infra`), and after two blocks it stands down with an explicit "passes as UNTESTED" system note instead of blocking forever (sandbox down, browser busy).
*   **Read-before-edit** (`_unread_edit_reason`): `edit_file` on an existing file this run has never read (or written) is refused with "read it first". Editing from memory produces search strings that do not match - the measured doom-loop opener on existing repos. The known-files set lives on the run (`loop.files_known`), so reading in task 1 and editing in task 3 is fine.
*   **Share paths before the loop's own checks** (`_remote_path_refusal`): a `write_file`, `edit_file` or `read_file` call whose `path` is a network share or device path (`vaf.is_remote_path`) is answered with the file tools' own `REMOTE_PATH_REFUSAL` in the local-tool refusal chain, next to `_deploy_refusal`, and the loop moves on. The loop touches those paths itself before the tool's screen runs (read-before-edit, search-before-build, the diff preview) and after it (the live-editor mirror, the write and guard tracking), and on Windows each of those probes opens the share. The regex fallback for a malformed `write_file` asks `_identical_rewrite`, which answers a share path from its text, so its duplicate check probes nothing. Only `path` is judged, never `content`.
*   **Refused or failed calls are not bookkeeping** (`_loop_call_failed`): the write tracking, the live-editor mirror of a `read_file`, the write and read guard tracking (verify-before-done's write order, read-before-edit's `files_known`) and the repeated-error history all judge a result with the shared rule `tool_call_failed` (`vaf/core/tool_dispatch.py`, which the workflow engine's step outcome asks too): `abort_kind` first (a timed-out or stopped call is never booked as done), then a tool's declared `failure_openers`, otherwise the shared classifier `tool_result_is_error` (`vaf/core/context.py`). The loop's three file tools answer with text the model controls, so they are judged by the start of the answer only: `write_file` and `edit_file` name the model's path in their success answer and open every failure answer with its shape, so the classifier runs content-carrying for them (a write to `failed_tool_calls.py` is a write); `read_file`'s answer is the file itself, so only the openers the read tool declares (`ReadFileTool.failure_openers`: `Access denied:`, `Invalid path`, `Error:`, `Error reading `) and the funnel's own (`FUNNEL_FAILURE_OPENERS`: `Tool Error:`, `Security Error:`, and the confirmation gate's `[ERROR] Tool '` and `[CANCELLED] Tool '`), case as written, make a failed read. A file that starts with "Failed", "Cannot" or "error" is still a read, so read-before-edit (which has no stand-down) lets it be edited; one whose first line starts with one of those openers exactly (a log that opens with `Error: `) is booked as a failed read and can only be rewritten whole in that run. A refusal the file tools give from inside their run (`Access denied: .env`, `Access denied: outside your own data`, ...) is dispatched as far as the funnel is concerned, so only the answer can tell: it reaches the model unchanged, the file is not listed as created, offered as a download or linted, and the same refusal three times in a row ends the run with the repeated-error stop, which names the refusal as a cause. The three hand-written error lists this replaced (the result check, the guard's write check and its read check) knew none of those refusals, so a refused write of an existing file was answered `Created <path>`, and the result check's `locked` substring counted a successful write of `blocked.html` as an error. Other tools are judged by the classifier as the chat lane judges them, so a failed `run_tests` (`TESTS FAILED`) or a `bash` answer with a traceback no longer clears the repeated-error history; only a call that did its work does.
*   **The loop's own file opens ask the screens first.** The loop opens files with the process's own rights at three places, and each through `_caller_text`, which asks what the tool asks, in the caller's file jail, and opens the very file that was judged (`walk_allowed`; one that becomes a link after the question is refused): the live-editor mirror shows only the name and text `_live_view_target` answers (the read screen); the `write_file` diff preview reads the old content only through `_preview_old_lines` (the read and the write screen); and the duplicate-write shortcut (`_identical_rewrite`, the regex fallback for a malformed `write_file`) first asks the dispatch refusal `_coder_dispatch_refusal` for `write_file` (the coder's and the account's allowlists), then the read and the write screen, before it opens a file; its `scope` and `role` are required keywords. A relative `read_file` path is joined to the project folder before the call (`_project_read_path`), as `write_file` and `edit_file` already were, so the tool, the mirror and `files_known` judge the same file; left to the tool it resolved against the process's working folder or a folder alias. The one deliberate exception to the shared judgement is the bash-echo check (`is_error`), which judges a command's printed output for echoed error words, not whether the call did its work.
*   **Search-before-build** (`_sibling_file_note`): creating a NEW file whose stem matches an existing one (case/`-`/`_`-insensitive) gets the sibling named in a post-tool note - once per basename, never blocking; `test_utils.py` next to `utils.py` is legitimate.
*   **Immediate lint feedback, both write lanes** (`_lint_feedback_message`): every successful `write_file` AND `edit_file` lints the file at once and posts the `LINTER CHECK PASSED`/`FAILED` verdict as a post-tool message (no verdict for `[INFO]` and `[ERROR]` answers: a file nobody judged must not block `task_done`; where an earlier version of the file had failed, `LINTER CHECK NOT POSSIBLE` takes that verdict back; the messages name the file by its place in the project, so `examples/app.js` says nothing about `src/app.js`). The run's caller is passed on, as at every direct call of a tool: the linter reads what that account may read - a hidden syntax error surfaces ONE reply after the write, not a whole task later (the loop-escape small local models need; `edit_file` previously stayed unlinted until `task_done`). The `task_done` linter gate decides on the LATEST verdict per file (`_active_lint_failure_files`): a fixed file (FAILED, then PASSED) stops blocking immediately instead of waiting for the stale message to scroll out of the window.
*   **Guards feed**: every gate block, loop intervention (stuck detection, context resets, inactivity auto-complete, premature-completion blocks) and note reports one row into the `coder_state` payload's `guards` list, rendered in the SubAgent window's bottom-panel **Guards tab** (see `WEBUI_WEBSOCKET_FLOW.md`). The run's self-corrections are a first-class UI signal, not terminal-only output.
*   **Code audit rounds** (`_audit_round_refusal`, `_audit_round_outcome`; engine `vaf.core.code_audit`, see [CODE_AUDIT.md](CODE_AUDIT.md)): once every task is done the run commits, reviews its change from `_run_start_sha` to HEAD with its own model and endpoint (`_coder_audit_ask`, the `_llm_verify_call` lane) on the run's resolved folder (`expect_folder=base_dir`: a folder swapped for a link during the review fails that round instead of reviewing another folder), and turns every verified problem into one more task via `TaskManager.append_task`, with the fix prompt as that task's context: stored with the task (`instructions`) and read into every fresh context of it, so a run stopped during a fix task and resumed still has the findings (see "The plan store" in section B). The task runs through every gate above; then the run commits and reviews again. Each finding gets one attempt: a fix task carries only what no earlier fix task of the run was pointed at (`_audit_attempted`: the same id, or the same lines in the same file, because the model words, quotes and labels one problem differently from round to round), and it keeps the original task's explicit requirements in force. It ends on a clean round, an incomplete review with nothing found (never read as clean), a round whose findings were all attempted before, or `coder_audit_max_rounds` (50) rounds; the model's own `code_audit` calls count toward the same limit. The outcome is one line in the final summary and one Guards row per round. Off with `coder_audit_enabled`; never in a content-only run. Every round's findings pass the engine's two-stage verification: the first check (four findings per call), then the deep check of what it confirmed, which searches the project's code and Markdown (its README and `docs/` included, so a documented decision is not "fixed") and reads files before it decides, up to `VERIFY_STEPS` (6) per confirmed finding, with a confidence floor and a major claim downgraded unless it names the path that reaches it. That is several model calls per confirmed finding on the coder's own model: `_coder_audit_ask` passes the whole message list, and a model that answers with DSML tool-call markup instead of the JSON protocol is read through `tool_call_recovery`.
*   **Lifecycle stepper**: the payload's `phases` list (plan → build → audit → document → commit, with live status; without the audit when it is off or the run is content-only) renders as a stepper above the Tasks section - the Tasks list shows WHAT is being built, the stepper shows WHERE the run is. Anchors: build on the first loop inside a task context (covers model plan, auto plan and retries through one line), audit when a round starts and build again when its fix task starts (a later phase that was running goes back to pending), document before `_run_document_phase`, commit around `_final_commit`. `run_tests` and `render_check` also set the live action line ("Running tests...", "Render check..."), so file-less verify stretches no longer read as frozen.

---

## 6. Cleanup & Exit
*   **The end of a run, in order** (a project run; a content-only run skips the audit, the document phase and the commits):
    1.  Per task, `task_done` passes its gates (section 5): files exist, no placeholders, no lint failure, verify-before-done (section 5b). A task stuck for 15 loops gets the goal verification of section 3.F instead.
    2.  The last task done is an all-done exit point: `_next_round()` runs the final retry round for failed tasks, once (section 3.F).
    3.  Then the code audit rounds (section 5b): commit, review `_run_start_sha..HEAD`, first check, deep check, one fix task per round with what is new; repeat until clean, nothing new, incomplete or the limit.
    4.  End-of-run cleanup of stale `PARTIAL_*` files.
    5.  DOCUMENT phase (section 5a): one model call writes or updates the README from what git says changed. It runs after the audit, so the README it writes is not reviewed.
    6.  Final commit, then the summary: files, task status, the commit line and the audit outcome line. With open or failed tasks, the task status ends with the call that continues the plan, `_continuation_call(base_dir, deploy_to)` (`resume=true`, and the run's deploy target when it has one; see "The plan store" in section B); the answer of a run that created no files carries the same section.
*   **Final Commit (every exit through the end of the loop):** a run that ends because the model could not be asked any further (section 3.E, `_unfinished_outcome`) leaves earlier: no README, no commit, no folder opened. Its work stays uncommitted in the folder and the plan stays open for `resume=true`. On every other exit, before the final summary is built, `_final_commit(base_dir, message)` runs `git add -A` and commits when changes exist. Each code audit round commits through the same helper first (`... Code audit round k: the state under review`), so the final commit may find nothing new besides the README. The commit message is `VAF Coder: <task excerpt>` plus a status line (`Status: COMPLETE|PARTIAL (n/m tasks)`); runs with failed or remaining tasks commit too, so no work is ever left untracked. If no git identity is configured, the commit retries once with a one-off VAF identity (`-c user.name=... -c user.email=...`, the user's git config is never modified); `commit_project_state` in `vaf/tools/project_git.py` holds that retry for both this commit and the rollback's own. Unsafe directories and CONTENT_ONLY temp dirs are excluded. The result line appears in the final summary. These commits are what powers the history/rollback delegation (section 3.A0).
*   **Logic:**
    *   The run's wrapper `_ends_with_the_run` publishes the run's `end` on every exit, a raising one included, so VAF's CLI closes the panel and gives the narration back to the terminal.
    *   Cleans up temporary handles.
    *   Returns the final string (list of created files + instructions + task status incl. failed tasks) to the user.

## 7. WebUI Live Feed (VS-Code SubAgent Window)

During a run the coder feeds the WebUI's VS-Code style SubAgent window through two emit closures in `run()`:

*   **`_emit_coder_state()`** - full project state: file tree (`_build_file_tree`, per-file status W/A/M), git state (`_build_git_state`: branch, dirty count, recent commits), the REAL task list from the TaskManager with live per-task status, loop count, task progress and linter flag. Sent at run start, every loop iteration, after each `write_file`, on task completion/failure and after the final commit. Published through `StatePublisher("coder_state", dedupe=True)`: duplicate payloads are not resent, and there is deliberately no time floor, because the payload itself is the change signal and a window could swallow the terminal emit. Event type: `coder_state`.
*   **`_emit_live_code()`** - the partial file content while the model is still streaming a `write_file` call (hooked into the same stream parser that drives the terminal code preview). Sent as a minimal `subagent_update` with only `file` + `code`; published through `StatePublisher("subagent_update", min_interval=0.35)`, tail-capped at 6 KB at the call site, plus one **forced** full-content post when `write_file` dispatches. `force` bypasses the clock and never a duplicate check; this publisher has none. This drives the live-typing editor pane.

Both resolve the session id through `vaf.core.progress.resolve_ui_session_id()` (the IPC context, and `VAF_SESSION_ID` only where no context was ever told, which is the child process) **before building the payload**, and stay silent without one. That ordering is load-bearing, not tidy: the state payload shells out to `git` six or more times per call, and a plain CLI run must not pay that for nobody.

Both publish through `vaf.core.progress.StatePublisher`, constructed per `run()`: `StatePublisher("coder_state", dedupe=True)` for the state (no clock at all - the payload IS the change signal, and `activity` is what keeps it moving in file-less phases, so a time window would swallow the terminal emit after the final commit) and `StatePublisher("subagent_update", min_interval=0.35)` for the live code feed. `force` bypasses the clock and never a duplicate check. The publisher is per run because a cell that outlived it would suppress the next run's first frame, and that frame is the one that opens the window.

A frame the publisher lets through is an event on the agent event port (`agent_events.publish`, type `coder_state` or `subagent_update`, the state as its data), so every listener hears it, an application's own included. VAF's web listener (`_deliver_live_view` in `vaf/harness/web_interface.py`) sends it to the chat's browsers, or, in a sub-agent child, relays it to the server's `/api/subagent/stream` (`vaf.core.parent_relay.relay`, off-thread). See `docs/web-ui/WEBUI_WEBSOCKET_FLOW.md` for the payloads and the frontend rendering.

## 8. Telemetry (logs/debug)
Loop-level telemetry (`loop_start`, `tool_start`, `coder_debug`, `task_stuck_verification`, `final_commit`, ...) persists as `logs/debug/<agent_type>/<run_id>/events.jsonl` in **every** run mode. `get_subagent_logger_from_env(create_fallback=True, agent_type=...)` no longer depends on the IPC spawn path: without a `VAF_TASK_ID` a local run id (`local-<timestamp>-<pid>`) is generated. The `vaf subagent run` CLI sets this id in its own (single-task) process environment so the runner and the hosted tool log into one directory. Run directories older than 14 days are swept best-effort on logger startup.
