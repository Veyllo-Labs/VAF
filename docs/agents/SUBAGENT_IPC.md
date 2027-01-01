# VAF Sub-Agent IPC System

## Overview

The **Inter-Process Communication (IPC)** system enables communication between the Main Agent and Sub-Agents (e.g. `librarian_agent`, `research_agent`, `document_agent`) that run as **separate processes**. Results flow back through a file-based task queue. A sub-agent only opens its own *terminal window* in CLI mode - see **Execution modes** below for how it actually runs in the WebUI/desktop app and inside workflows.

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                         VAF Sub-Agent Architecture                          │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                             │
│    ┌──────────────┐                              ┌──────────────┐           │
│    │              │         IPC Queue            │              │           │
│    │  Main Agent  │◄─────────────────────────────│  Sub-Agent   │           │
│    │   (Terminal  │                              │  (Separate   │           │
│    │    Window)   │─────────────────────────────►│   Terminal)  │           │
│    │              │       Task Creation          │              │           │
│    └──────────────┘                              └──────────────┘           │
│           │                                             │                   │
│           │                                             │                   │
│           ▼                                             ▼                   │
│    ┌──────────────┐                              ┌──────────────┐           │
│    │   User       │                              │   LLM        │           │
│    │   Interface  │                              │   Server     │           │
│    └──────────────┘                              └──────────────┘           │
│                                                                             │
└─────────────────────────────────────────────────────────────────────────────┘
```

**Cross-Platform Support:** Works on Windows, Linux, and macOS.

### Execution modes (important)

How a sub-agent actually runs depends on the context. The IPC queue described in this
document is used in the first two (separate-process) modes:

| Mode | How the sub-agent runs | Blocks the main turn? |
|------|------------------------|-----------------------|
| **CLI** (terminal session) | a new **terminal window** running `vaf subagent run …` | No - result picked up via IPC on the next turn (poll; no backend to push to) |
| **WebUI / desktop app** | a **piped child process** (no visible terminal); the parent drains its stdout (`stderr` is merged in) | No, but the result is **pushed back immediately** (see *Result push* below), so the main agent reacts as soon as the sub-agent finishes, not only on your next message |
| **Inside a workflow, `run_temp`** (`create_agent_workflow`) | a **killable child process** per heavy step: `engine.execute(..., wait_for_subagents=True)` spawns the tools in `SPAWNABLE_STEP_TOOLS` (coding, research, document, librarian, browser) and waits for their IPC result, bounded and stop-aware. `browser_agent` spawns through `VAF_SPAWN_BROWSER_SUBAGENT`, which `BrowserAgentTool.run` reads | Yes - the step waits (so step N can feed step N+1) |
| **Inside a workflow, an automation's run** | the three `SUBAGENT_STEP_TOOLS` run in-process, as in the next row. A tool that spawns on its own (`document_agent`) spawns its child, and the engine waits for that child's result (`in_automation_run()` at the pause point, then `_await_subagent`, bounded and stop-aware): nobody could go on with a paused run of an automation, whose record names no chat | Yes - the step waits |
| **Inside a workflow, every other lane** (resumed runs, `vaf workflow`) | `wait_for_subagents` stays off. The three `SUBAGENT_STEP_TOOLS` (coding, librarian, research) run **in-process**: the engine sets `VAF_IN_SUBAGENT_TERMINAL=1` to avoid nested spawns. A tool that spawns on its own (`document_agent`) hands off asynchronously and the run pauses until the drain resumes it | In-process steps: yes. A hand-off: the run pauses, the turn does not wait |

The ASCII diagrams below depict the **CLI terminal** mode. In WebUI/desktop the "Separate
Terminal" box is a piped child process without a window; an in-process workflow step has no
child at all.

**The child works where the caller works.** A terminal window does not inherit the
spawner's cwd on Linux (gnome-terminal is a D-Bus client of a long-lived server; children
start in `$HOME`) or macOS (Apple event to the running Terminal.app), so a coder spawned
from a project checkout never saw that project. `Platform.open_new_terminal` therefore
stamps the caller's cwd into the child env as `VAF_PARENT_CWD` (one producer for every
spawn site; an explicit `extra_env` value wins), and the sub-agent and workflow entries
adopt it early via `Platform.adopt_parent_cwd()` - a missing directory is a quiet no-op,
the child then starts in `$HOME` as before. When a folder is declared for the turn
(`vaf/core/work_folder.py`: VAF's service runs in a folder that belongs to no turn), it goes
along as `VAF_WORK_FOLDER`, and the child's tools and the coder work there. The child takes the
variable over and off its environment at the same place (`adopt_inherited_work_folder`), and
nobody else reads it: a command the child runs, and a `vaf run` typed in a shell that holds a
stale value, work in their own current folder. Two variables and
not one: the folder the child's process runs in also names the working memory of a run without
a chat, which stays the caller's. Both are sub-agent markers a main app drops at its start
(`_SUBAGENT_ENV_MARKERS`). The in-process workflow lane needs neither: it already runs in the
caller's process and context.

**A piped child's window and output lines are port events.** In the parent, the piped lane of
`Platform.open_new_terminal` publishes the child's status lines (`subagent_update`: running,
completed, an exit with an error) and each output line (`subagent_output_stream`) on the
event port (`agent_events.publish`, the chat named explicitly); its stream thread runs in a
copy of the spawning context, so the lines carry the spawning tool call's account and room
turn, and a room turn's child without a chat still reaches the room's proven tenant. In the
child, `vaf subagent run` publishes its completion and its error line, and, when it is
interrupted before its task was reported complete, fails its IPC task and sends an error line
before the interrupt goes on (`Stopped: interrupted in the window (Ctrl+C)` for a
`KeyboardInterrupt`, `Stopped` for anything else; the class name goes to its debug log); the
process then exits with a non-zero code (130 with the typer VAF installs). Ctrl+C reaches that
handler because `vaf subagent run` restores Python's own Ctrl+C first
(`signal.default_int_handler`): `vaf.cli.cmd.run`, which every `vaf` command imports,
installs at import a SIGINT handler that exits 0, and under it a window's Ctrl+C ended as if
the task had finished while its chat step stayed running. Every move of the window's task
in the queue is kept free of Ctrl+C, because each takes the task out of one list and puts it
into the next in two writes, and an interrupt between them left it in neither, where no
zombie check finds it. `mark_task_running`, `complete_task`, and `fail_task` on an ordinary
error or an unknown agent type run with Ctrl+C held back and raised once the move is done (a
Ctrl+C held back at the start then fails the task as stopped, before the agent runs). The
interrupt handler ignores every further Ctrl+C (a held key repeats it within milliseconds)
before it records the failure. An interrupt after the completion (while the window prints
its success line, a Ctrl+C held back during `complete_task`, or one inside it after the
result was written) fails nothing, sends no error line and ends the process like a finished run, with exit code
0: the piped lane's parent reports any other exit code as an error of the step. Whether the
result was written the handler asks the process's own record first
(`SubAgentIPC.completed_here`, set by `complete_task` right after it wrote the result), then
the queue: the parent may have consumed the result already, and the queue then no longer
knows the task. The record is in memory only, so no persisted format is added. Not covered:
an interrupt other than Ctrl+C between two writes (none is raised in that process today).
A Ctrl+C held back during a move whose call raises an ordinary error is dropped: that error's
own path fails the task anyway. The research agent
publishes its progress. Each is a `subagent_update`; the child's web listener relays them to
the parent like every live view. No sub-agent lane posts to the server by hand
(`tests/test_agent_events.py::test_only_the_listener_posts_to_the_server`).

**A piped coder child prints lines, not a panel.** The coder paints nothing: it publishes
`coder_output` events, and VAF's CLI listener (`vaf/cli/agent_panels.py`) prints the coder's
lines plain in a piped child (`VAF_SPAWN_MODE=piped`), one per line, with `Written: <file>
(<size> bytes)` for a finished file. The parent sends each line to the chat's Sub-Agent output
as written, through the shared `WebTicker` (at most 15 lines per quarter second, the rest
counted as `[... N lines skipped]`).

**Leak protection for `VAF_IN_SUBAGENT_TERMINAL`:** the flag lives in the long-lived main
process while a legacy in-process workflow step runs, and `coding_agent`/co. check it to decide
"run inline" vs "spawn the async child". A step that raised used to skip the restore and leak
the flag - after which every later `coding_agent` call ran inline INSIDE the chat turn,
serializing the whole session behind a minutes-long tool call. Two layers now prevent this:
the engine restores the step env on its exception paths too (`_restore_subagent_step_env`),
and the headless runner pops a stale flag before every chat turn, logging `[LEAK-GUARD]` so a
future leak is visible instead of silent.

### Result push (`<ipc-notification>`)

Writing the result to the queue is only half the story - the main agent still has to *notice*.
Historically it noticed via the headless runner's ~1s idle poll, which fired only when it was
free and was scoped to its "current" session, so a completion arriving while it was idle (or
after its current session had moved on) waited for the next user message. Now completion emits an
active **push**, modelled on the harness `<task-notification>`:

- `complete_task()` / `fail_task()` call `_push_result_ready()` after writing the result. From a
  sub-agent **subprocess** it POSTs `{type: "ipc_notification"}` to the parent
  (`/api/subagent/stream`, via the fire-and-forget `vaf.core.parent_relay.relay`, the same link
  the live views and a created file's record ride); **in-process** it sets a
  shared `threading.Event` directly.
- The parent's `receive_subagent_stream` handler calls `notify_result_ready()` on that type (and
  returns early - it is an internal signal, not a UI broadcast).
- The headless runner's idle maintenance consumes the event and runs the result check
  **immediately**, draining **every** session's results (routing each by its own `session_id`),
  with the ~1s poll retained as a fallback if a push is ever undeliverable.
- The summary turn that follows runs on the last result's own chat, bound as that chat's owner
  (scope and name from the session file, admin rights from the account,
  `config.is_admin_account`, because a session file carries no role) with that chat's source
  (`_drain_turn_binding`, `vaf/core/turn_binding.py`); it used to run with the role and the
  source the last queued turn left on the shared agent. Each result's own side effects (its
  window update and its `subagent_output`) go to the chat its record names (`_result_chat`).
  Everything the drain shows is an event on the port (`agent_events.publish`, the chat named
  explicitly): the window's status lines (`subagent_update`), the output block
  (`subagent_output`), the summary stream, the final message, the deterministic fallback and
  the failure notice (`agent_message_update`, `message_complete`). VAF's web listener turns
  each into the frame the drain used to send itself; an embedder's listener hears the same.
  The stored copy of the summary and the messenger send stay direct calls of the drain. A
  listener that raises cannot stop them (`publish` never raises); a slow one delays them,
  because every listener is called synchronously on the drain's thread, as the direct web
  call was before.
  The result's own processing (`_process_subagent_result`) runs after the chat's load and
  before the bind, which leaves only the role stale, and nothing in it reads the role.
  One drain pass takes the results of ONE chat and writes one summary turn for them; results
  of other chats are not consumed and stay pending for the next pass (a second later, or at
  the next push). Before, a pass took every chat's results and wrote all their texts into one
  summary on the last result's chat, bound as its owner, so one account could read another's
  results.
- **A result an automation ordered goes to that automation's account.** A scheduled run serves no
  chat, so its helpers' records name none. When the run's turn is over, `run_task` marks the
  helpers it leaves behind (`SubAgentIPC.mark_automation`: the automation's id, name and
  `user_scope_id` and `frequency`, in `SubAgentTask.automation`), and the drain hands a finished record that
  carries the mark to `automation.deliver_helper_result`, the automation's own way to the
  account's chat and messenger, without a model turn. Marked at the end of the turn and not at
  the spawn: until then the turn may still take the result into its own answer. Taking the result
  out of the queue (`consume_result`) is the claim, before anything is sent, so of two drains one
  delivers; a stop between the two loses that one result, the other order would deliver it twice.
  An account without access (`account_stands`) gets nothing, and the result is dropped. While a
  registered account directory names no account at all, a result for another account than the
  machine owner's stays in the queue (`account_unknown`). Whether the helper succeeded is read
  from its answer (`tool_call_failed`), and the person gets that answer in its version for a person
  (below).
- **One answer, two readers.** A helper's result also says what only the model can use: the call
  that continues a project, a status tag the lanes match on, what not to do again. The helper
  writes both texts itself (`helper_answer` in `vaf/core/helper_answer.py`): the string it
  returns is the model's, whole, and the text for a person travels beside it (`HelperAnswer`, a
  `str`). `complete_task` stores the second one in the record as `result_for_person`, and loading
  a record puts the two together again. Everything that shows a result to a person asks
  `person_text`, before it cuts or frames the text: the child's own window (its output is also
  the lines of the web Sub-Agent window), `subagent_output`, the drain's fallback message, a live
  tool card, the panels of `vaf run`, an automation's delivery, a workflow's report and the
  reason a workflow stopped. An answer without a second text (another helper, an older record) is
  shown whole. Nothing is marked inside a text, so what a helper repeats from a page or a file
  cannot hide a line from a reader. Any string operation keeps the model's text alone, so a place
  that forgets to ask shows too much, never too little. Named boundary: a chat's stored tool
  message is the model's, so a tool card rebuilt after a reload shows that text.
- A result that names neither a session nor an automation (started in an agent room's turn, which
  carries the room instead) is delivered into no chat. The drain leaves it pending,
  logged once as `[DRAIN] no chat for this result`, and shows its running state in no chat's
  window; it used to go to the chat the worker had loaded last, any account's (measured: a room's
  coder result in another account's chat, and with a contact's turn last, the contact's). No
  other lane takes it either: an in-lane check (`Agent._check_subagent_results` in a turn, the
  terminal's own check) asks `SubAgentIPC.get_pending_results_for`, which hands a turn its own
  chat's results and, when it serves no chat, only the tasks it started itself. Before, a turn
  with no session (a scheduled automation, any account's) took every pending result, a room's
  included, into its own prompt. The next start discards it.
- A chat that is gone (deleted while its sub-agent ran) or cannot be read gets no summary turn:
  bound as nobody, the turn would have run with the machine owner's freedoms. An account that
  no longer stands (`revocation.account_stands`) gets none either.

Guard: task_ids an **in-process workflow engine loop** (`engine._await_subagent`) is actively
consuming are marked owned (time-stamped, TTL, auto-expiring) so the all-sessions runner drain
never steals a step result the engine is waiting on. Only relevant with `parallel_main_workers > 1`.

In every mode the call is **time-bounded** (`vaf/core/bounded_run.py`, config keys
`subagent_timeout_seconds` / `tool_timeout_seconds`) and **stop-aware**: a stuck sub-agent
can no longer freeze the backend, and the Stop button cancels in-flight work. The legacy
`subagent_timeout_minutes` only governs IPC zombie cleanup, not the in-line wait.

**Live supervision (watchdog).** The active IPC units are exposed read-only at
`GET /api/supervisor/status` (agent type, runtime, heartbeat age, and staleness vs
`subagent_liveness_timeout_seconds`) and can be force-killed individually via
`POST /api/supervisor/cancel` `{task_id}` → `Platform.stop_webui_subagent_process_by_task`
kills the child process tree and the IPC task is failed so any engine wait unblocks. Both
endpoints are caller-scoped: admins (and the tokenless localhost desktop, which counts as the
local admin) see all units, while non-admins see and can cancel only units belonging to their
own sessions; details in [Tool Supervision](TOOL_SUPERVISION.md). The WebUI
shows this inline in the sub-agent's tool bubble (gated on a live unit, so it stays while the
delegated subprocess runs), and as lines in the Workflow Runtime terminal for sub-agents that have
no bubble (workflow steps). See [Workflow UI Components](../web-ui/WORKFLOW_UI_COMPONENTS.md).

---

### Several at once (a fan-out of reviewers)

The model may start up to `Agent.MAX_FANOUT` (4) `librarian_agent` or `research_agent` runs in
ONE round - reviewers of the same work with different focus, or independent topics. They are
one group: `Agent.execute_tool` wraps the dispatch in `fanout_scope("<round>:<agent type>")`,
`create_task` records it as the task's `fanout_id` (a context variable, so every spawn path
carries it and it crosses into the bounded-run worker thread), and `_check_subagent_results`
passes the results through `hold_open_fanouts`: a member's result waits while a sibling is
ACTIVE, or PENDING and younger than `FANOUT_PENDING_GRACE_S`, and the group is delivered in one
drain pass, as one answer. A crashed member is reaped by `check_zombies` into a failed result, so
it never holds the others. A member is not validated alone against the whole request (it covers
one part by design); the model reads the group together.

What stays exclusive: the coder and the document agent (they write into the chat's workspace,
and two would write over each other), any sub-agent of an EARLIER round (the anti-re-delegation
guard as before), and everything in local mode (Rule 4.6: one llama server, so no fan-out).
Guarded by `tests/test_subagent_fanout.py`.

## Workflow Diagram

### Step 1: Task Creation

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                            TASK CREATION                                    │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                             │
│   User: "Show me the files on my Desktop"                                   │
│                          │                                                  │
│                          ▼                                                  │
│                  ┌───────────────┐                                          │
│                  │  Main Agent   │                                          │
│                  │  recognizes:  │                                          │
│                  │  librarian    │                                          │
│                  │  needed       │                                          │
│                  └───────┬───────┘                                          │
│                          │                                                  │
│                          ▼                                                  │
│              ┌───────────────────────┐                                      │
│              │   IPC.create_task()   │                                      │
│              │   → task_id: "a1b2"   │                                      │
│              └───────────┬───────────┘                                      │
│                          │                                                  │
│                          ▼                                                  │
│   ┌──────────────────────────────────────────────────────────┐              │
│   │                 pending_tasks.json                       │              │
│   │  [                                                       │              │
│   │    {                                                     │              │
│   │      "task_id": "a1b2c3d4",                              │              │
│   │      "agent_type": "librarian_agent",                    │              │
│   │      "task_description": "Show files...",                │              │
│   │      "status": "pending",                                │              │
│   │      "created_at": "2025-01-01T12:00:00",                │              │
│   │      "session_id": "sess_xyz123", ◄── Tracks session     │              │
│   │      "user_scope_id": "6f9619ff-..."  ◄── The account    │              │
│   │    }                                                     │              │
│   │  ]                                                       │              │
│   └──────────────────────────────────────────────────────────┘              │
│                                                                             │
└─────────────────────────────────────────────────────────────────────────────┘
```

### Step 2: Sub-Agent Start

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                          SUB-AGENT START                                    │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                             │
│   Main Agent Terminal                    New Terminal                       │
│   ┌─────────────────────┐               ┌─────────────────────┐             │
│   │                     │               │                     │             │
│   │  > vaf run          │   ──────►     │  VAF Librarian      │             │
│   │                     │   opens       │  Agent [a1b2c3d4]   │             │
│   │  | Sub-Agent        │               │                     │             │
│   │  | started in new   │               │  | Analyzing...     │             │
│   │  | terminal         │               │  | Listing files... │             │
│   │  | [Task: a1b2]     │               │                     │             │
│   │                     │               └─────────────────────┘             │
│   │  | Async Task       │                                                   │
│   │  | Task [a1b2]      │  ◄── Task-ID is displayed                         │
│   │  | delegated to     │                                                   │
│   │  | librarian_agent  │                                                   │
│   │                     │                                                   │
│   │  "The librarian_    │  ◄── Main Agent does NOT fabricate                │
│   │   agent [Task:      │      answers, it clearly says: "working on it"    │
│   │   a1b2] is working  │                                                   │
│   │   on it. I'll let   │                                                   │
│   │   you know when     │                                                   │
│   │   the result is     │                                                   │
│   │   ready. Is there   │                                                   │
│   │   anything else I   │                                                   │
│   │   can do for you    │                                                   │
│   │   in the meantime?" │                                                   │
│   │                     │                                                   │
│   └─────────────────────┘                                                   │
│                                                                             │
│   IMPORTANT: Main Agent must NOT fabricate any answers!                     │
│                                                                             │
│   Tool-Response in History:                                                 │
│   ┌──────────────────────────────────────────────────────────┐              │
│   │  ASYNC TASK STARTED - NO RESULT AVAILABLE YET           │              │
│   │                                                          │              │
│   │  Task-ID: a1b2c3d4                                       │              │
│   │  Agent: librarian_agent                                  │              │
│   │  Status: Running in separate terminal                    │              │
│   │                                                          │              │
│   │  Result will be reported via IPC...                      │              │
│   │  UNTIL THEN: No data available!                          │              │
│   └──────────────────────────────────────────────────────────┘              │
│                                                                             │
│   Status changes: pending → running                                         │
│                                                                             │
└─────────────────────────────────────────────────────────────────────────────┘
```

### Step 3: Sub-Agent Result

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                       SUB-AGENT RESULT                                      │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                             │
│   Sub-Agent Terminal                                                        │
│   ┌─────────────────────┐                                                   │
│   │                     │                                                   │
│   │  ### Librarian      │                                                   │
│   │  Report             │                                                   │
│   │                     │                                                   │
│   │  Folder: Desktop    │                                                   │
│   │  Files: 15          │     ────────►  IPC.complete_task()                │
│   │  Folders: 3         │                                                   │
│   │  ...                │                                                   │
│   │                     │                                                   │
│   │  ✓ Result sent to   │                                                   │
│   │    Main Agent       │                                                   │
│   │                     │                                                   │
│   └─────────────────────┘                                                   │
│                                                                             │
│   Status changes: running → completed                                       │
│                                                                             │
│   ┌──────────────────────────────────────────────────────────┐              │
│   │                 completed_results.json                   │              │
│   │  [                                                       │              │
│   │    {                                                     │              │
│   │      "task_id": "a1b2c3d4",                              │              │
│   │      "status": "completed",                              │              │
│   │      "completed_at": "2025-01-01T12:00:15",              │              │
│   │      "result": "### Librarian Report\n..."               │              │
│   │    }                                                     │              │
│   │  ]                                                       │              │
│   └──────────────────────────────────────────────────────────┘              │
│                                                                             │
└─────────────────────────────────────────────────────────────────────────────┘
```

### Team State Synchronization

In addition to the IPC queue, Sub-Agents synchronize their status with the **Main Persistence Layer** (`team_state.json` in the chat's folder below `~/.vaf/main/`). This ensures the Main Agent's "brain" (System Prompt) is always aware of the team's status, even if the IPC message hasn't been processed yet.

**Synchronization Bridge:**
1. IPC receives result.
2. Main Agent's `_process_subagent_result` reads result.
3. **Result validation** - direct sub-agent calls only (see [Context Management](../memory/CONTEXT_MANAGEMENT.md)): An LLM judges whether the result fulfills the user's intent. If not (`</false>`), a retry instruction is injected and the Main Agent calls the sub-agent again. Max 20 retries; then the agent is instructed to inform the user of the actual status. (Sub-agents *inside a workflow* use the separate opt-in per-step validation described under [Workflow Integration](#per-step-output-validation-opt-in).)
4. Automatically updates `team_state.json`:
   - `status`: `completed` (or `failed`)
   - `result_summary`: first 500 chars of result
   - a completion timestamp. The entry then renders in the System Prompt's team section as `done HH:MM` (or `failed HH:MM`) with its live "Doing:" line dropped, so the Main Agent can see the sub-agent has stopped instead of believing it is still running. A finished entry lingers for `TEAM_DONE_PRUNE_TURNS` (3) main-agent turns - counted down once per user turn by `MainPersistenceManager.tick_team_state()` - then it is removed from the team list. A stuck entry that never reports completion is still pruned by the `TEAM_STATE_TTL_SECONDS` wall-clock safety net.

**Clarification Flow:**
Sub-Agents can now request help instead of failing blindly:
1. Sub-Agent calls `request_clarification(question="...")`.
2. Updates `team_state.json` with status `needs_clarification`.
3. Main Agent sees this status in the next turn and asks the user.

**Team-await gate (don't declare done early):** When a Main Agent reply asserts overall completion, it checks the live running state via `get_active_tasks_for_current_session()` and bounces the claim while any sub-agent is genuinely running, so it waits for the real result instead of finishing early. It is anti-stuck by design: `check_zombies()` reaps crashed/stale sub-agents first (so they never block), a finished sub-agent has already left `active_tasks.json`, and a per-turn block cap lets the claim through after a few bounces. See the plan-enforcement section in [Context Management](../memory/CONTEXT_MANAGEMENT.md).

### Step 4: Non-Blocking Processing (Chat Mode)

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                    NON-BLOCKING CHAT MODE                                   │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                             │
│   Main Agent responds IMMEDIATELY and does NOT block:                       │
│                                                                             │
│   Main Agent Terminal                    Sub-Agent Terminal                 │
│   ┌─────────────────────┐               ┌─────────────────────┐             │
│   │                     │               │                     │             │
│   │  | Sub-Agent        │               │  VAF Librarian      │             │
│   │  | librarian        │   ──────►     │  Agent [a1b2c3d4]   │             │
│   │  | [Task: a1b2]     │               │                     │             │
│   │  | running in       │               │  | Analyzing...     │             │
│   │  | background       │               │  | Listing files... │             │
│   │                     │               │                     │             │
│   │  "The librarian_    │               │                     │             │
│   │   agent is working  │               │  ...                │             │
│   │   in the background.│               │                     │             │
│   │   The result will   │               │  ### Report         │             │
│   │   be displayed when │               │  Size: 3.39 GB      │             │
│   │   it's ready."      │               │                     │             │
│   │                     │               │  ✓ Result sent to   │             │
│   │  "What else can I   │               │    Main Agent       │             │
│   │   do for you in     │               │                     │             │
│   │   the meantime?"    │               └─────────────────────┘             │
│   │                     │                                                   │
│   └─────────────────────┘                                                   │
│                                                                             │
│   The user can IMMEDIATELY ask other things!                                │
│                                                                             │
└─────────────────────────────────────────────────────────────────────────────┘
```

**Adapted behavior while a sub-agent runs (API mode):** chatting during a run has always
been mechanically possible; in API mode the main agent now also *knows* about it. While a
sub-agent genuinely runs for the session (heartbeat-verified via
`Agent.get_live_session_subagents()`, the shared liveness helper), the system prompt gets a
`<subagent_active>` block (keep replies light; do not start heavy work; do not re-delegate;
hands off the session workspace; the result arrives automatically), a hard guard refuses a
duplicate same-type spawn (a fan-out started in one round is not a duplicate, see "Several at
once" below), the workflow router is suppressed pre-LLM, and the web UI keeps typing and
sending unlocked (no banner - the SubAgent window already shows the work). A Stop press while a reply streams stops ONLY the
generation - killing the sub-agent requires pressing Stop again when nothing is streaming
(explicit `scope: "all"`). Completed results are delivered exclusively by the headless
runner's drain (full side effects: SubAgent window, `subagent_output`, messenger summaries; the
window, the output block and the summary's display are events on the port, the stored copy
and the messenger send are the drain's own calls) -
a user chat turn no longer consumes them mid-reply. The drain's summary turn runs as the chat's
owner with that chat's source; a result that names no chat stays pending (Result push above). Drain messenger summaries pass the SAME
outbound sanitizer chain as normal headless replies (`_prepare_channel_outbound`: VAF's own file link shown as its path (`own_links_as_labels`),
the marked-reasoning strip `strip_think_blocks`, tool-JSON strip, workflow-async strip, internal-phrase net, untagged-CoT prefix guard) and carry
the summary the chat shows: the drain's stored copy of the streamed turn (`stored_turn_copy`),
the stream as the chat showed it, with reasoning and leaked tool-call JSON removed and VAF's
own file link shown as its path (`_clean_drain_text`); a reply a guard retracted is cleared from that copy as in the chat
lane, and the stream, the stored copy and the messenger all address the chat the turn was bound to. When
sanitization empties the summary, a deterministic localized fallback (head + result excerpt,
one helper for the chat and the messenger, `_drain_fallback_message`, with VAF's own file
link shown as its path and the version for a person taken before the excerpt is cut at 2000 characters) is sent instead - never a noise placeholder, never a skipped send (the drain owns delivery).
The WebUI/session lane is exempt from the new guard: the browser already streamed the
original text and must not see it retro-edited. On `provider=local` the block and hint
are simply absent (no new gating of messages): the single llama server would otherwise serve
two inferences at once. Kill-switch: `subagent_concurrent_chat_enabled`. See
[PROVIDER_MODES.md](../llm/PROVIDER_MODES.md).

### Step 5: Status Banner & Result Display

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                   STATUS BANNER & RESULT DISPLAY                            │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                             │
│   At each new input, the system automatically checks:                       │
│                                                                             │
│   Main Agent Terminal                                                       │
│   ┌─────────────────────────────────────────────────────────────┐           │
│   │                                                             │           │
│   │  ╭──────────── Active Sub-Agents ──────────────╮            │           │
│   │  │   librarian_agent [a1b2c3d4] running        │            │           │
│   │  │      for 25s                                │            │           │
│   │  ╰─────────────────────────────────────────────╯            │           │
│   │                                                             │           │
│   │  Message: _                                                 │           │
│   │                                                             │           │
│   └─────────────────────────────────────────────────────────────┘           │
│                                                                             │
│   When Sub-Agent is finished:                                               │
│                                                                             │
│   ┌─────────────────────────────────────────────────────────────┐           │
│   │                                                             │           │
│   │  ╭──────────── Sub-Agent Complete ─────────────╮            │           │
│   │  │   ✓ Sub-Agent result received!              │            │           │
│   │  │                                             │            │           │
│   │  │   Task: a1b2c3d4                            │            │           │
│   │  │   Agent: librarian_agent                    │            │           │
│   │  │   Duration: 28s                             │            │           │
│   │  │                                             │            │           │
│   │  │   Result:                                   │            │           │
│   │  │   ### Folder Size                           │            │           │
│   │  │   Path: /home/user/Downloads                │            │           │
│   │  │   Total size: **3.39 GB**                   │            │           │
│   │  │   ...                                       │            │           │
│   │  ╰─────────────────────────────────────────────╯            │           │
│   │                                                             │           │
│   │  Sub-Agent results shown above.                             │           │
│   │     Tell me what you'd like to do with them!                │           │
│   │                                                             │           │
│   │  Message: _                                                 │           │
│   │                                                             │           │
│   └─────────────────────────────────────────────────────────────┘           │
│                                                                             │
└─────────────────────────────────────────────────────────────────────────────┘
```

---

## File Structure

```
~/.vaf/                              (or %APPDATA%\vaf\ on Windows)
└── subagent_queue/
    ├── pending_tasks.json           # Waiting tasks
    ├── active_tasks.json            # Running tasks
    ├── completed_results.json       # Completed results
    ├── paused_workflows.json        # Paused workflows waiting for sub-agents
    └── task_payloads/               # The text every sub-agent works on
        └── {task_id}.txt            # Its task, a job spec or a workflow's values, whole
```

**At rest:** the queue files and `task_payloads/*.txt` go through the shared
at-rest primitive (`data_files.write_bytes_atomic` / `write_text_atomic`), so they are
owner-only (`0600`) and, while `file_encryption_enabled` is on, `VAFENC1:` containers
rather than readable JSON or text. Read them back through `data_files` (or `ipc.get_task_payload`),
never with a plain `cat` or `json.load`.

**Reads:** `_read_json` takes no lock. A write replaces the file by rename, so a reader
sees the old file or the new one, and a reader-side lock protected nothing; on Windows it
did harm, because msvcrt's "read lock" is an exclusive, mandatory byte-range lock: a second
reader's read failed while the first held it, and the failure read as an empty queue (the
Windows-only flakes of the workflow duplicate guard). A read that meets a transient
Windows sharing violation is retried (`_READ_ATTEMPTS`) before it falls back to empty.

**Mutation serialization:** the queue JSONs are mutated by read-modify-write
sequences, and neither `_read_json` nor `_write_json` locks anything (the write hands
the payload to `data_files.write_bytes_atomic`, whose temp-file-plus-rename replaces
the file underneath any reader) - two concurrent mutators could interleave and silently drop
one side's update (live-caught: two concurrent `mark_task_running` calls erased
each other's active entry, letting two workflow launches both past the duplicate
guard). Every registry mutation therefore runs inside `SubAgentIPC._mutation_guard()`:
one reentrant in-process RLock plus a bounded cross-process lock on
`.mutation.lock`, held by the outermost guard level only (flock is not reentrant
across a second file descriptor in the same process) for the whole
read-modify-write, degrading to the old best-effort behavior after a 5s timeout
rather than wedging a chat turn. New mutators MUST wrap their read-modify-write in
this guard.

**Task Payloads:** The text a child works on is stored in `task_payloads/{task_id}.txt`, for every
task a child is started for and whatever its length: the task or topic of a sub-agent, the job spec of the learn agent,
the values of a saved workflow, the plan of a temporary one. The child is started with
`--task-id` and reads it with `ipc.get_task_payload(task_id)`. So it arrives whole (several lines,
quotes, any character), has no length limit, and shows neither in a process list nor in VAF's
start log. `spawn_subagent` is its one writer (`create_task` keeps the first 500 characters of the
description in the record). A text that cannot be written starts nothing, and the caller is told:
most then do the work themselves, the web interface's learn button reports that nothing started.
A child that cannot read it fails its task and says so ("The task's text could not be
read. Start the task again."). An empty stored text is a text. These files are not deleted when the
task ends.

---

## Status Transitions

```
                    ┌─────────────────────────────────────────┐
                    │           TASK STATUS FLOW              │
                    └─────────────────────────────────────────┘

                              create_task()
                                   │
                                   ▼
                           ┌───────────────┐
                           │    PENDING    │
                           │   (waiting)   │
                           └───────┬───────┘
                                   │
                          mark_task_running()
                                   │
                                   ▼
                           ┌───────────────┐
                           │    RUNNING    │
                           │  (executing)  │
                           └───────┬───────┘
                                   │
              ┌────────────────────┼────────────────────┐
              │                    │                    │
     complete_task()          fail_task()         (timeout)
              │                    │                    │
              ▼                    ▼                    ▼
      ┌───────────────┐    ┌───────────────┐    ┌───────────────┐
      │   COMPLETED   │    │    FAILED     │    │    TIMEOUT    │
      │   (success)   │    │   (error)     │    │   (expired)   │
      └───────────────┘    └───────────────┘    └───────────────┘
```

---

## API Reference

### Main Agent Methods

```python
from vaf.core.subagent_ipc import get_ipc

ipc = get_ipc()

# Create a task (its record keeps the first 500 characters of the description)
task_id = ipc.create_task("librarian_agent", "Show files...")

# Mark task as running
ipc.mark_task_running(task_id)

# Query results
results = ipc.get_pending_results()  # every session's: the runner's drain only
# What one lane may take: its chat's, or with no chat only the tasks it started
mine = ipc.get_pending_results_for(session_id, own_task_ids=agent._async_subagent_tasks)

# Consume a single result (remove from queue)
task = ipc.consume_result(task_id)

# Check status
has_results = ipc.has_pending_results()  # bool
status = ipc.get_task_status(task_id)    # "pending", "running", "completed", etc.
task = ipc.find_task(task_id)            # the SubAgentTask record, or None once consumed

# Liveness, and optionally how far along the run is
ipc.update_heartbeat(task_id)                    # pulse only
ipc.update_heartbeat(task_id, progress=(2, 5))   # pulse + counts
```

### The child's provider on the record

`SubAgentTask.provider` is the provider the child process was started with. `spawn_subagent`
decides it once (`subagent_spawn._child_provider`) and hands it to the child as `VAF_PROVIDER`, so a
setting saved before the child is up changes neither. A switch of the local engine stops the one local
server, so `agent.local_replies_running` counts the running tasks on `local`. It is None for a
record without a process of its own (`execute_workflow` registers its run inside a reply) and for
one written before the field.

### The account on the record

`SubAgentTask.user_scope_id` is the account the work is for. `create_task` takes it as an argument
(the spawn hands it over); without it the record gets the account the calling helper process works
for, else the owner of the chat. `is_task_of(task, scope)` answers whose a task is, and None for a
record written before the field, which is then judged by its chat. So the owner can still see and stop
a helper whose chat was deleted, and ending an account stops its helpers. The field decides whose a
task is and gives nobody a right; it goes to no client.

### Progress counts on the record

`SubAgentTask` carries `progress_done` / `progress_total`, both `Optional[int]`. They ride
the heartbeat write and never get one of their own: the record is rewritten every 3 seconds
per child either way, so two more integers cost nothing measurable, while a second writer at
a producer's loop speed would multiply the mutation rate on a file whose guard degrades to an
unlocked read-modify-write under contention.

A child parks its counts with `vaf.core.progress.set_run_progress(done, total)` - an
in-memory assignment, armed only inside a sub-agent child - and the heartbeat thread picks
them up on its next pulse. This is the only up-channel a child has: it is constructed with
no agent object, so it has no event sink, and a callable does not cross a process boundary.

Three rules that are contract rather than commentary:

- **Counts, never a percentage.** `total == 0` or `None` means *no plan yet*, which a
  percentage can only express as a lie.
- **`done == total` is not completion.** The coder counts only `completed`, while its
  terminal set also holds `failed` and `skipped`, so a run can legitimately end at 4/5.
  Completion is the record LEAVING `active_tasks.json`, never the counts meeting.
- **Integers only, never a phase string.** This file is global to every user, and the
  runner's sub-agent loop reads it unfiltered and attributes a session-less record to
  whichever session the current worker serves. The natural phase values are the coder's
  task title and the browser's next goal - model text derived from a user's prompt - so a
  text field here would be a cross-user leak with a long fuse.

Three of the six sub-agents populate the counts (the coder, the document agent and the
learn agent - the latter's unit is the BATCH: `set_run_progress(batches_done,
batches_total)`, which is what the TUI TasksLine shows as `N/M` and the Web UI's
learning banner renders as a bar). The research agent plans as it goes, the librarian
has no work unit and the browser agent's `max_steps` is a ceiling rather than a plan,
so those three report nothing instead of inventing a denominator.

### Spawning (one implementation)

Every spawner goes through `vaf.core.subagent_spawn.spawn_subagent(agent_type, task,
...)`: IPC task creation, the text into the task store, child env as data (never the parent's
`os.environ`), the `[SUBAGENT_ASYNC:<task_id>:<agent_type>]` marker, and `cancel_task` when the
text cannot be stored or the spawn fails (`None`: the caller decides what that means).
Agent-specific behavior stays at the
call site as DATA (extra env like the coder's `VAF_TURN_ID`/`VAF_TOOL_CALL_ID`/`VAF_ALLOWED_TOOLS`,
extra argv like `--project-path`, or `payload=` for a machine-readable spec the child reads
instead of the task). Five tools used to carry this block copy-pasted;
the sixth consumer (the learn agent) is what proved the primitive's shape.

**The child's command line holds ids, paths and options**, never the text it works on.
`Platform.open_new_terminal(argv, ...)` takes the program and its arguments as a list (a string
raises `TypeError`) and hands that list to the program without a shell: piped, in a console of its
own on Windows, through `env NAME=value ...` in a Linux terminal program. Two things to know:

- **Names show.** The window title carries the name of an automation or a workflow, as one line of
  plain text, and a terminal program on Linux gets the title and the values of `extra_env` as
  arguments. `VAF_AGENT_TYPE` holds a temporary workflow's name (`workflow:temp:<name>`); the web
  interface's Sub-Agent window shows it.
- **macOS uses a shell.** Terminal only types a line into one. That line is `/bin/sh` and the path of
  a launch file (`Platform._launch_file`: owner-only, values and arguments quoted with
  `shlex.quote`, deletes itself).

A task, a topic or a value belongs in `task` or `payload=`. The nine places that spawn are run in
`tests/test_spawn_without_a_shell.py`; `tests/test_shell_starts.py` lists the uses of a shell in
`vaf/` that it can recognise, and says which it cannot.

**The marker counts only for a task the call started.** Any text can carry
`[SUBAGENT_ASYNC:<id>:<type>]`: a refusal echoes the tool name the model chose, and a fetched
page, a file or a contact's message can hold it. Measured on the real `chat_step` before the
check, each of those (the name with no allowed set, the same name under the Front Office set,
and the text of a tool that ran) registered the id in `_async_subagent_tasks`, wrote a
"running" team-state entry, replaced the real result in history with "TASK DELEGATED" and
ended the turn with `[ASYNC_ACK]` for a task that did not exist; a workflow step's text paused
the run on it. So the marker has one reader, `delegated_task(text)` in
`vaf/core/subagent_spawn.py`, and it answers `(task_id, agent_type)` only when:

- the task was started inside the caller's open `spawn_ledger()`: `spawn_subagent` records
  every task it starts into the ledger of its context, and a tool's worker thread
  (`run_bounded`) shares that ledger through the copied context. The chat lane opens one per
  tool call (`Agent._execute_tool_and_spawns`), a workflow run one per run. Every ledger starts
  empty and hands its ids to the enclosing one when it ends: a workflow run inside a chat call
  never counts a task the call started before it, and the call still recognises the task the
  run started. This is what keeps another lane's REAL task out: `_async_subagent_tasks` is
  the "tasks this agent started" list `get_pending_results_for(own_task_ids=...)` trusts for a
  lane with no chat, and a room's coder names no chat while its id is shown to the room, so
  the queue and the session alone would have accepted its planted marker;
- the queue holds it (`SubAgentIPC.find_task`: pending, active or completed, not consumed;
  read under `_mutation_guard`, because a move writes the file it leaves before the one it
  enters - in-process that gap is closed, across processes the guard is best-effort and a
  reader can still meet it, so a genuine marker is then not acknowledged and its result
  arrives through the drain);
- when the record and the calling context both name a session, it is the same one.

The `agent_type` comes from the queue. Text without the marker never reads the queue; a queue
that cannot be read answers None and logs `[ASYNC-MARKER]` (fail-closed: a real spawn is then
not acknowledged with the canned text, the model sees the marker and its note, and the drain
still delivers the result). Anything else that carries the marker is the tool's own answer
and stays in history as it is. Three consumers ask it: the chat lane's acknowledgement, the
workflow pause, and the wait of a wait-mode step (`WorkflowEngine._await_subagent`, where a
spawn that fell back to in-process returns the tool's real output; measured with a shape-only
read, such a step took another lane's completed result out of the queue, and a Stop failed
another lane's running task). No other module parses the marker (guard in
`tests/test_subagent_spawn.py`). Guards:
`tests/test_async_marker_needs_its_task.py`, `tests/test_workflow_marker_needs_its_task.py`.

Two arguments cover the whole-workflow lane (`vaf/workflows/background.py`): `command` replaces
the child's CLI verb (a workflow runs as `workflow run <id>`, with its own lifecycle and the
same IPC contract), and `exclusive=True` does the register-then-verify claim INSIDE the spawn:
after the task is registered, `claim_task_slot` decides, and a loser's task is cancelled and
`SpawnRefused` raised, which the caller must answer with "already running", never with an
inline run. A terminal launch that raises counts as a failed spawn (task cancelled). The test
suite stubs `Platform.open_new_terminal` for every test (`tests/conftest.py`,
`_no_child_processes`), so no test ever starts a real child; a test about spawning patches it
itself.

### The learn agent (batched document learning)

`learn_agent` is the sixth dispatcher branch (`vaf/cli/cmd/subagent.py`): its stored text is a
JSON job spec (`{path, document_title, doc_tag, resume, force_relearn}`), and it runs
`vaf/tools/learn_job.run_learn_job`. The account crosses in `VAF_USER_SCOPE_ID` and
`VAF_USER_ROLE`: the job installs that account's file jail and judges the document at every
read; a scope that names no account learns nothing. Durable per-batch progress lives in a
**LearnLedger** (`subagent_queue/learn_ledgers/<doc_tag>__<uid8>.json`, one file per
document and user, single writer, atomic tmp+rename, written AFTER each batch's DB
commit). Graceful cancel is a flag file under `subagent_queue/learn_cancel/<task_id>`
polled at batch boundaries - deliberately NOT a field on the task record, which the
heartbeat rewrites every 3 seconds. A hard kill is already safe: committed batches
are in the ledger, and the next run resumes after soft-deleting any crash orphans
past the ledger's cut line. Details: `docs/memory/MEMORY_SYSTEM.md` (Document
memories).

### Sub-Agent Methods

```python
from vaf.core.subagent_ipc import get_ipc

ipc = get_ipc()

# The text this child works on
task_text = ipc.get_task_payload(task_id)  # None if there is none or it cannot be read

# Report success
ipc.complete_task(task_id, result="### Report\n...")

# Report failure
ipc.fail_task(task_id, error="Connection timeout")
```

### Paused Workflow Methods

```python
from vaf.core.subagent_ipc import get_ipc, PausedWorkflow

ipc = get_ipc()

# Save paused workflow state
paused_wf = PausedWorkflow(
    workflow_id="abc123",
    waiting_for_task_id="task_xyz",
    current_step_index=1,
    outputs={"step1_result": "..."},
    variables={"query": "..."},
    steps_data=[...],  # Serialized workflow steps
    workflow_name="deep_research",
    created_at="2025-01-01T12:00:00",
    # Ownership. All optional, all defaulted so older records still load.
    session_id="sess_123",        # the session that started the run
    user_scope_id=None,           # owning user on multi-user installs
    username=None,
    template_id="deep_research",  # template key
    ui_workflow_id="wf-12d75fb9", # id the Web UI panel knows this run by
    awaiting_agent_type="document_agent",
)
ipc.pause_workflow(paused_wf)

# Check for paused workflow waiting for a task (read-only)
paused = ipc.get_paused_workflow_for_task("task_xyz")

# Take ownership: returns the record AND removes it in one locked step, or None if
# another drain got there first. Both drains MUST go through this.
claimed = ipc.claim_paused_workflow("abc123")

# Session-scoped listing (Rule 4.4). A falsy session yields nothing, never everything.
mine = ipc.get_paused_workflows_for_session("sess_123")

# All paused workflows, process-global - prefer the session-scoped variant above
all_paused = ipc.get_all_paused_workflows()

# Remove a paused workflow without taking it (e.g. its helper failed)
ipc.remove_paused_workflow("abc123")
```

**Why the claim exists.** Two drains can see the same finished sub-agent: the interactive
CLI TUI drain and the headless/web drain. Reading the record and removing it in a second
step let both resume the same run and replay its remaining steps. `claim_paused_workflow`
pops it atomically, so exactly one of them wins. Atomic against threads via the mutation
guard, and against other processes as far as the queue's file lock reaches (advisory
`flock` on POSIX, a byte-range lock on Windows) - the same guarantee the rest of the queue
operates under.

**Session ownership.** Paused records used to carry no session, so a session switch wiped
every one of them, discarding runs that were still waiting for their helper. They now carry
`session_id` and the cleanup keeps the current session's records. Records written before
this existed have no session and are dropped by that cleanup, because they cannot be routed
to anyone.

### Session Tracking

Sub-agent tasks are now **session-aware**. Each task stores the session ID that created it,
preventing stale tasks from previous sessions from appearing in the current session's banner.

```python
from vaf.core.subagent_ipc import (
    get_ipc, 
    set_current_session_id, 
    get_current_session_id,
    cleanup_other_sessions
)

# Set the current session ID (called when a new session starts)
set_current_session_id("session_abc123")
```

**The session context is PER-THREAD.** It lives in a `ContextVar`, and a value
set on one thread is invisible to independently started threads - each begins
with a fresh context. Two forms, chosen by ownership:

- **A thread you OWN** (a worker lane, a poll loop you started) declares its
  session once with `set_current_session_id(...)` at thread start. A switch through
  `CoreAgent.load_session_context` declares the new session on the calling thread
  itself, so the lanes that switch that way carry no declaration of their own, and the
  facade's `Agent.run()` declares its chat for the turn on whatever thread runs it.
  "Told `None`" is a declaration too, and it is remembered:
  the env fallback (`VAF_SESSION_ID`, the child-process case) fires only for a
  thread that was NEVER told.
- **A thread you only BORROW** for one session-scoped read or write uses
  `session_context(sid)` (a context manager) - it restores the thread's context
  EXACTLY as it was, including the never-told state, which a save-and-restore
  from outside cannot do (told-`None` and never-told answer differently, and
  `get_current_session_id()` cannot tell a caller which of the two it saw).

Both are on the facade, for embedders: `vaf.set_current_session_id` and
`vaf.session_context` (with `vaf.set_current_turn_id` / `vaf.get_current_turn_id` for the
turn), the same objects as in `vaf.core.subagent_ipc`.

The live failure this contract comes from: the terminal app's worker lane was
never told its session, tools on it read `None`, working-memory writes landed
in the legacy GLOBAL store, and the plan gate - reading the empty session
store - bounced a fully-planned model until its loop-cap gave up. The
follow-up failure: a PERMANENT stamp on a borrowed thread leaked the session
onto it and killed the env fallback for every later reader there.

```python

# Clean up tasks from previous sessions
cleanup_other_sessions()

# Get only active tasks for current session
ipc = get_ipc()
tasks = ipc.get_active_tasks_for_current_session()

# Or explicitly filter by session
tasks = ipc.get_active_tasks(session_id="session_abc123")

# Created-but-not-yet-running tasks (create_task done, spawn in flight)
tasks = ipc.get_pending_tasks(session_id="session_abc123")

# Duplicate-delegation predicate (see below)
already = ipc.has_live_task("workflow:research_and_document", "session_abc123")
```

**Duplicate-launch guard (`has_live_task` + `claim_task_slot`):** the ONE shared
predicate pair behind every "is this workflow already running for this chat?"
check - used by both the async terminal lane in `agent.py` and
`execute_workflow`'s in-process lane (`vaf/tools/workflow_executor.py`).
`has_live_task` counts a task as live when it is RUNNING for the session, or when
it is PENDING and young (default grace 120s): between `create_task` and the
spawned process's own `mark_task_running` lie terminal spawn and Python import, so
an active-only check had a real blind window in which a second identical launch
slipped through. Stale pending entries (crashed spawns; only active tasks are
reaped by `cleanup_stale_active_tasks`) age out of the predicate and can never
wedge future launches. Without a session id it always returns False - the guard
must never block on another user's run (Rule 4.4).

Because `has_live_task` alone is check-then-act (adversarial review: two
barrier-synced concurrent calls both passed it and both executed), every launcher
also calls `claim_task_slot` AFTER registering: winner = the smallest
(created_at, task_id) among all live tasks of the type, a total order every racer
computes identically, so exactly one proceeds and losers deregister themselves and
report a duplicate. When it runs inline (see WORKFLOW_SELECTION.md, "Where a workflow
runs"; the background lane registers through `spawn_subagent`), `execute_workflow` registers
ITSELF (`create_task` + `mark_task_running`, deregistered via `cancel_task` on every exit
path) for the duration of its synchronous run so the guard can see it, and runs a 5s HEARTBEAT
thread while executing - without one, `check_zombies` (fired ~1s by the runner
drain, 90s timeout) reaped the registration mid-run, silently reopening the guard
for exactly the multi-minute runs it protects and enqueueing a spurious CRASH
result. It deliberately does NOT use `complete_task`, because its result returns
synchronously as the tool result and must not ALSO be enqueued for the drain
(single-delivery INTENT: a result is either returned synchronously or queued for
the drain, never both. The queue's own uniqueness is best-effort under
cross-process contention - see "Mutation serialization" above: `_mutation_guard`
proceeds without its cross-process half after a 5s timeout, and `_lock_file` uses
LOCK_NB and swallows a failed lock, so the real residual risk is a DOUBLE
delivery, not a lost one); its finally additionally consumes any result another
actor (stop-all's `fail_task`, a reaper) queued for its task id while it ran. A
failed terminal spawn in the async lane cancels its task and falls back to inline
execution instead of returning the async marker for a run that never started
(that inline fallback runs unregistered, like the lane's normal inline path -
an accepted residual).

**Startup cleanup:** `cleanup_other_sessions()` runs at exactly two places, the startups
of the two single-user terminal lanes: the classic `vaf run` loop and the terminal app's
boot (`boot_bridge`), both through `_cleanup_stale_subagent_tasks` in `vaf/cli/cmd/run.py`,
and only while no VAF service runs (`vaf.core.instance.find_service`). It moves any active
tasks of every other session to the results queue with status `timeout` and an appropriate
error message, drops their results and pending tasks, and drops other sessions' paused
workflows. With the service running, the other sessions' entries are the web chats' live
work, which its runner still delivers, so a terminal start leaves the queue as it is (before,
a `vaf run` while the tray ran timed those tasks out and dropped their results). The terminal
app attached to the service (`vaf run` while one runs) never runs it. It never runs on a session
switch (the terminal app's `session <id>`, a web chat switch, `vaf.Agent.load_session_context`
or `new_session`): the queue is shared under the VAF home, so on a switch in a process that
shares it with VAF's server it would end other chats' and other accounts' running work.
The web server and the queue runner never call it. What the service still delivers at its next
start (below) stays: a finished result that names a chat or an automation, an automation's own
tasks, and a paused workflow that waits for a kept result.

**What a start of the service keeps:** the runner's first worker clears what no process works on
any more (`SubAgentIPC.clear_unfinished`): every pending and active task (but an automation's
that still shows life, below), and every result that names neither a chat nor an automation. A
finished result (`completed` or `failed`) of a chat or an automation stays and the drain delivers it, with the paused workflow that waits for it, so
what was finished before a restart or while VAF was off is not lost. Results older than seven days
(`RESULT_KEEP_HOURS`) go first. A chat's `timeout` record does not stay: a clean-up wrote it about
work that never ended. An automation's does, and its unfinished tasks become failed results
(`INTERRUPTED`): its run said that the work had started, and nobody watched the helper. One
exception: an automation's active task with a heartbeat inside
`subagent_heartbeat_timeout_seconds` stays active, because a helper is a process of its own and
may have outlived the restart. `check_zombies` judges it from then on (`CRASH DETECTED` once it
is silent that long), and a late answer is delivered under its automation. One log line says what
was kept and dropped.

---

## CLI Commands

```bash
# Show sub-agent status
vaf subagent status

# Clear all queues (for debugging)
vaf subagent clear

# How VAF starts a sub-agent: the task is read from the queue by its id
vaf subagent run librarian_agent --task-id "a1b2c3d4"

# By hand: the task on the command line, the window stays open
vaf subagent run librarian_agent --task "..." --no-auto-close
```

---

## Workflow Integration

Workflows support **async sub-agents with pause/resume**. When a workflow step calls a
sub-agent running in a separate terminal, the workflow **pauses** and returns control to the
user. It pauses only on a task one of its own steps started (`delegated_task`, see
"Spawning" above): a step whose text merely carries the marker - measured, a forged one paused
the run waiting for a task that did not exist and step two never ran - is ordinary step
output. A paused run is **not** a failed run: the engine returns
`WorkflowResult(success=False, error=None, paused=True)`, and every consumer must branch on
`paused` before it looks at `success`. A consumer that knows only success and failure reports
`failed: None` for a run that is still going (live incident 2026-07-20); this is pinned by
`tests/test_workflow_paused_not_failed.py`, which also freezes the list of consumers.

### Who resumes, and how far

| Execution mode | What happens when the awaited sub-agent reports back |
|---|---|
| Interactive CLI (`vaf run`) | The TUI drain claims the record and runs the remaining steps in the foreground. |
| Web UI / headless (tray, messengers) | The result drain closes the run when the awaited step was the **last** one. That is pure bookkeeping, so it is safe to do inline. |

A run in the Web UI that still has steps **ahead** of the awaited one is deliberately not
continued from the drain, and its record is left intact. Running those steps there was
designed and rejected: on a worker thread the engine's process-global `os.environ` handling
would race the main thread's chat turn (the Rule 4.5 incident, where a leaked
`VAF_IN_SUBAGENT_TERMINAL` made every coder run execute in-process), and a bare thread
inherits no contextvars, so the session ContextVar would be unset and sub-agents would
register under the wrong session. Inline on the drain thread is no better, because that
drain is a single loop serving every session. Those steps need a proper owner, a child
process with its own environment, heartbeat, stop support and panel events, the way
`vaf/cli/cmd/workflow.py` already runs a whole workflow. That is open work; the deliverable
still reaches the user in the meantime, because the sub-agent delivers its own result.

### Per-step output validation (opt-in)

A workflow step can opt into an LLM check that its **output actually fulfils the step's goal** -
distinct from the Main Agent's direct-call validation above (which workflow steps bypass). Set
`"validate": true` on a content/agent step (`document_agent`, `research_agent`, `coding_agent`,
`browser_agent`, `document_writer`, `librarian_agent`). After the step runs,
`Agent._validate_step_output` judges the output against the step's goal (its `description`/`input`);
on a mismatch the step re-runs with a correction hint up to `workflow_step_validation_max_retries`
(default 3) times, then the last version is **accepted** and the workflow continues. It never
hard-fails on validation, and a validator error is treated as a pass. Unlike the direct-call
validator there is **no** lenient "saved successfully → accept" fast-path - the content is judged.
If a workflow has content steps but none set `validate`, `run_temp` enables validation on those
steps automatically and runs (`skip_validation: true` is the explicit opt-out; the old
`[VALIDATION CHECK]` bounce cost weak models the whole run). See
[Workflow Selection](WORKFLOW_SELECTION.md).

### Step execution and conditions

Steps run in **strict sequence** by default. Each step supports three optional control-flow fields:

**`condition`** - skip a step unless the expression is truthy. Supports AND / OR / NOT operators (left-to-right, no parentheses):

```python
# Simple: run only when research_content is non-empty
"condition": "{research_content}"

# AND: both must be truthy
"condition": "{research_content} AND {user_wants_report}"

# OR: at least one truthy
"condition": "{step1_ok} OR {fallback_data}"

# NOT: invert
"condition": "NOT {error_occurred}"

# Combined
"condition": "{a} AND NOT {b} OR {c}"
```

**`on_success`** - after a step succeeds, jump to the step whose `output` name matches (or a 0-based index string). Normal sequential flow if omitted.

**`on_failure`** - after a step fails, jump to the named step instead of aborting the workflow. The failed step is reclassified as *skipped* so the workflow is not marked failed overall. Requires no `optional: true`.

```python
"steps": [
    {
        "tool": "web_search",
        "input": "{topic}",
        "output": "research",
        "on_failure": "notify_empty",       # jump here when search fails
    },
    {
        "tool": "quality_check_agent",
        "input": "{research}",
        "output": "quality_ok",
        "condition": "{research} AND NOT {skip_check}",
        "on_success": "write_report",       # skip straight to write when check passes
        "on_failure": "notify_quality",
    },
    {"tool": "notify", "input": "Quality check failed for {topic}", "output": "notify_quality"},
    {"tool": "write_file", "input": "{research}", "output": "write_report"},
    {"tool": "notify", "input": "No results for {topic}", "output": "notify_empty"},
]
```

An infinite-loop guard aborts the workflow if the number of step-jumps exceeds `len(steps) × 3`.

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                    WORKFLOW WITH ASYNC SUB-AGENT (PAUSE/RESUME)             │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                             │
│   Main Agent Terminal                    Sub-Agent Terminal                 │
│   ┌─────────────────────┐               ┌─────────────────────┐             │
│   │                     │               │                     │             │
│   │  Workflow Step 1    │               │                     │             │
│   │  ✓ Done             │               │                     │             │
│   │                     │               │                     │             │
│   │  Workflow Step 2    │   ──────►     │  Research Agent     │             │
│   │  → Sub-Agent        │   opens       │  [Task: abc123]     │             │
│   │                     │               │                     │             │
│   │  Workflow paused    │               │  | Searching...     │             │
│   │  You can continue   │               │  | Analyzing...     │             │
│   │  using VAF!         │               │  | Writing...       │             │
│   │                     │               │                     │             │
│   │ ╭── Background ────╮│               │                     │             │
│   │ │ deep_research    ││               │                     │             │
│   │ │ waiting abc123   ││               │                     │             │
│   │ ╰──────────────────╯│               │                     │             │
│   │                     │               │                     │             │
│   │  User: "What's 2+2?"│               │                     │             │
│   │  Agent: "4"         │               │  ✓ Result ready     │             │
│   │                     │◄─── IPC ──────│                     │             │
│   │  (next user input)  │               └─────────────────────┘             │
│   │                     │                                                   │
│   │  ╭── Resuming ──────╮                                                   │
│   │  │ ✓ Got result!    │                                                   │
│   │  ╰──────────────────╯                                                   │
│   │                     │                                                   │
│   │  Workflow Step 3    │                                                   │
│   │  ✓ Done             │                                                   │
│   │                     │                                                   │
│   │  Workflow Step 4    │                                                   │
│   │  ✓ Done             │                                                   │
│   │                     │                                                   │
│   │  ╭── Complete ──────╮                                                   │
│   │  │ Workflow done!   │                                                   │
│   │  ╰──────────────────╯                                                   │
│   │                     │                                                   │
│   └─────────────────────┘                                                   │
│                                                                             │
│   KEY: Workflows are now NON-BLOCKING!                                      │
│   - User can ask other questions while workflow is paused                   │
│   - Workflow resumes when the sub-agent finishes (see "Who resumes" above)  │
│   - Status banner shows paused workflows                                    │
│                                                                             │
└─────────────────────────────────────────────────────────────────────────────┘
```

### Both Modes are Now Non-Blocking:

| Feature | Chat Mode | Workflow Mode |
|---------|-----------|---------------|
| **Blocking** | No (non-blocking) | No (pause/resume) |
| **User Interaction** | Immediately possible | Immediately possible |
| **Result Display** | On next input | Resumes the workflow (CLI: fully; Web UI: closes a run whose awaited step was last) |
| **Status Banner** | Yes (active tasks) | Yes (paused workflows) |
| **On Complete** | Shows result panel | Continues the workflow where a resumer exists |

---

## Full Workflow in Separate Terminal (NEW!)

When `sub_agents_in_separate_terminals` is enabled, **entire workflows run in a separate terminal** - not just individual sub-agents. Every lane that starts one (`execute_workflow`, `run_temp`, the `@workflow_id` prefix) goes through the one launcher, `vaf/workflows/background.py`; the conditions and the temporary-plan payload are in [WORKFLOW_SELECTION.md](WORKFLOW_SELECTION.md#where-a-workflow-runs-in-the-background-when-it-can). This prevents context overflow because large intermediate results (like HTML reports) **never touch the main agent's context**.

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                    FULL WORKFLOW IN SEPARATE TERMINAL                       │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                             │
│   Main Agent Terminal                    Workflow Terminal                  │
│   ┌─────────────────────┐               ┌─────────────────────┐             │
│   │                     │               │                     │             │
│   │  User: "Research    │               │                     │             │
│   │  topic X"           │               │                     │             │
│   │                     │   ──────►     │  VAF Workflow:      │             │
│   │  | Brain matched:   │   opens       │  deep_research      │             │
│   │  | deep_research    │               │  [Task: abc123]     │             │
│   │                     │               │                     │             │
│   │  | Workflow running │               │  Step 1/4: filename │             │
│   │  | in separate      │               │  ✓ Done             │             │
│   │  | terminal         │               │                     │             │
│   │                     │               │  Step 2/4: research │             │
│   │  [>>] Workflow:     │               │  | Searching...     │             │
│   │  deep_research      │               │  | Analyzing...     │             │
│   │  [abc123] 15s       │               │  ✓ Done             │             │
│   │                     │               │                     │             │
│   │  (User can still    │               │  Step 3/4: repair   │             │
│   │   interact!)        │               │  ✓ Done             │             │
│   │                     │               │                     │             │
│   │  User: "What's 2+2?"│               │  Step 4/4: write    │             │
│   │  Agent: "4"         │               │  ✓ Done             │             │
│   │                     │               │                     │             │
│   │                     │◄─── IPC ──────│  [OK] Workflow done │             │
│   │                     │   short       │  Result sent!       │             │
│   │  [OK] Workflow      │   summary     │                     │             │
│   │  completed          │   only!       │  [*] Terminal       │             │
│   │                     │               │  closing in 5s...   │             │
│   │  Result: Report     │               │                     │             │
│   │  saved to: X.html   │               └─────────────────────┘             │
│   │                     │                                                   │
│   └─────────────────────┘                                                   │
│                                                                             │
│   KEY BENEFITS:                                                             │
│   - NO context overflow (full HTML stays in workflow terminal)              │
│   - Main agent receives SHORT summary only                                  │
│   - User can interact while workflow runs                                   │
│   - Each workflow has its own LLM context                                   │
│                                                                             │
└─────────────────────────────────────────────────────────────────────────────┘
```

### CLI Command

```bash
# How VAF starts a saved workflow: its values are read from the queue by the task's id
vaf workflow run deep_research --variables-from-task --task-id abc123

# By hand: the values on the command line
vaf workflow run deep_research --variables '{"topic": "AI"}'

# List available workflows
vaf workflow list
```

### How it Works

1. **Workflow Matched**: Brain detects user wants `deep_research`
2. **Spawn Terminal**: Opens new terminal running `vaf workflow run ...`
3. **Execute All Steps**: All 4 workflow steps run in the separate terminal
4. **Return Summary**: Only a short summary is sent back via IPC:
   ```
   Workflow 'Deep Research' completed successfully.
   Output saved to: C:\Users\...\Documents\topic_research.html
   ```
5. **Main Agent Receives**: Shows completion message, no full content!

### Configuration

Enable in settings:
```bash
vaf settings
# → Enable "Sub-Agents: Separate Terminals"
```

Or in config file (`~/.vaf/config.json`):
```json
{
  "sub_agents_in_separate_terminals": true
}
```

---

## Auto-Close Feature

The Sub-Agent terminal **automatically closes after 5 seconds** when the task is complete:

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                          AUTO-CLOSE COUNTDOWN                               │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                             │
│   Sub-Agent Terminal                                                        │
│   ┌─────────────────────────────────────────────────────────┐               │
│   │                                                         │               │
│   │  ### Folder Size                                        │               │
│   │  Path: /home/user/Downloads                             │               │
│   │  Total size: **3.39 GB**                                │               │
│   │  ...                                                    │               │
│   │                                                         │               │
│   │  ✓ Result sent to Main Agent [Task: a1b2c3d4]           │               │
│   │                                                         │               │
│   │  Terminal closing in 5 seconds...                       │               │
│   │  Terminal closing in 4 seconds...                       │               │
│   │  Terminal closing in 3 seconds...                       │               │
│   │  Terminal closing in 2 seconds...                       │               │
│   │  Terminal closing in 1 second...                        │               │
│   │  ✓ Terminal closing.                                    │               │
│   │                                                         │               │
│   └─────────────────────────────────────────────────────────┘               │
│                              │                                              │
│                              ▼                                              │
│                    [Terminal closes]                                        │
│                                                                             │
│   Cross-Platform: Works on Windows, Linux, macOS                            │
│                                                                             │
│   Disable: Use --no-auto-close flag                                         │
│                                                                             │
└─────────────────────────────────────────────────────────────────────────────┘
```

---

## Sequence Diagrams

### Chat Mode (Non-Blocking)

```
┌─────────┐          ┌───────────┐          ┌───────────┐          ┌─────────┐
│  User   │          │   Main    │          │    IPC    │          │   Sub   │
│         │          │   Agent   │          │   Queue   │          │  Agent  │
└────┬────┘          └─────┬─────┘          └─────┬─────┘          └────┬────┘
     │                     │                      │                     │
     │  "Show Desktop"     │                      │                     │
     │────────────────────►│                      │                     │
     │                     │                      │                     │
     │                     │   create_task()      │                     │
     │                     │─────────────────────►│                     │
     │                     │                      │                     │
     │                     │   task_id: "a1b2"    │                     │
     │                     │◄─────────────────────│                     │
     │                     │                      │                     │
     │                     │           Open new terminal                │
     │                     │───────────────────────────────────────────►│
     │                     │                      │                     │
     │  "Sub-Agent running │                      │                     │
     │   in background.    │◄──────────┐          │                     │
     │   What else?"       │           │          │                     │
     │◄────────────────────│           │          │    Working...       │
     │                     │ IMMEDIATE!│          │◄────────────────────│
     │  (other question)   │           │          │                     │
     │────────────────────►│◄──────────┘          │                     │
     │                     │                      │                     │
     │  (answer)           │                      │   complete_task()   │
     │◄────────────────────│                      │◄────────────────────│
     │                     │                      │                     │
     │  (new input)        │                      │                     │
     │────────────────────►│                      │                     │
     │                     │                      │                     │
     │                     │  check_results()     │                     │
     │                     │─────────────────────►│                     │
     │                     │                      │                     │
     │  ╭─────────────╮    │  [Task a1b2 result]  │                     │
     │  │ Result      │    │◄─────────────────────│                     │
     │  │ displayed!  │◄───│                      │                     │
     │  ╰─────────────╯    │                      │                     │
     │                     │                      │                     │
     │  "Here are the      │                      │                     │
     │   files"            │                      │                     │
     │◄────────────────────│                      │                     │
     │                     │                      │                     │
```

### Workflow Mode (Pause/Resume)

```
┌─────────┐        ┌───────────┐        ┌───────────┐        ┌─────────┐
│  User   │        │ Workflow  │        │    IPC    │        │   Sub   │
│         │        │  Engine   │        │   Queue   │        │  Agent  │
└────┬────┘        └─────┬─────┘        └─────┬─────┘        └────┬────┘
     │                   │                    │                   │
     │  start workflow   │                    │                   │
     │──────────────────►│                    │                   │
     │                   │                    │                   │
     │                   │  Step 1: ✓ Done    │                   │
     │                   │                    │                   │
     │                   │  Step 2: sub-agent │                   │
     │                   │───────────────────────────────────────►│
     │                   │                    │                   │
     │                   │  pause_workflow()  │                   │
     │                   │───────────────────►│                   │
     │                   │                    │                   │
     │  "Workflow paused"│◄──────────┐        │    Working...     │
     │◄──────────────────│           │        │◄──────────────────│
     │                   │ IMMEDIATE │        │                   │
     │  (other question) │           │        │                   │
     │──────────────────►│◄──────────┘        │                   │
     │                   │                    │                   │
     │  (answer)         │                    │   complete_task() │
     │◄──────────────────│                    │◄──────────────────│
     │                   │                    │                   │
     │  (new input)      │                    │                   │
     │──────────────────►│                    │                   │
     │                   │  check_results()   │                   │
     │                   │───────────────────►│                   │
     │                   │                    │                   │
     │                   │  [result + paused  │                   │
     │                   │   workflow found]  │                   │
     │                   │◄───────────────────│                   │
     │                   │                    │                   │
     │                   │  resume_workflow() │                   │
     │                   │                    │                   │
     │                   │  Step 3: ✓ Done    │                   │
     │                   │  Step 4: ✓ Done    │                   │
     │                   │                    │                   │
     │  "Workflow done!" │                    │                   │
     │◄──────────────────│                    │                   │
     │                   │                    │                   │
```

---

## Error Handling

### Timeout (Sub-Agent not responding)

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                           TIMEOUT HANDLING                                  │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                             │
│   After the configured timeout without a result:                            │
│                                                                             │
│   cleanup_stale_active_tasks() is called                                    │
│                                                                             │
│   ┌─────────────────────┐                    ┌─────────────────────┐        │
│   │   active_tasks      │                    │  completed_results  │        │
│   │                     │                    │                     │        │
│   │   Task a1b2c3d4     │ ──── timeout ────► │  Task a1b2c3d4      │        │
│   │   (stale > timeout) │                    │  status: "timeout"  │        │
│   │                     │                    │  error: "Sub-agent  │        │
│   └─────────────────────┘                    │   task timed out"   │        │
│                                              └─────────────────────┘        │
│                                                                             │
└─────────────────────────────────────────────────────────────────────────────┘
```

### Error During Execution

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                           ERROR HANDLING                                    │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                             │
│   Sub-Agent Terminal                                                        │
│   ┌─────────────────────┐                                                   │
│   │                     │                                                   │
│   │  Error: Connection  │                                                   │
│   │  refused to LLM     │     ────────►  ipc.fail_task(task_id,             │
│   │  server             │                  "Connection refused")            │
│   │                     │                                                   │
│   └─────────────────────┘                                                   │
│                                                                             │
│   Main Agent receives:                                                      │
│   ┌─────────────────────┐                                                   │
│   │                     │                                                   │
│   │  ✗ Sub-Agent        │                                                   │
│   │  [a1b2c3d4]         │                                                   │
│   │  failed:            │                                                   │
│   │  Connection refused │                                                   │
│   │                     │                                                   │
│   └─────────────────────┘                                                   │
│                                                                             │
└─────────────────────────────────────────────────────────────────────────────┘
```

The drained failure message carries more than the raw error: both drains
(`Agent._process_subagent_result` and the CLI TUI drain in `vaf/cli/cmd/run.py`,
which consumes results before the runner drain in `vaf run` mode) append the
original task description (coerced to `str` at the boundary - persisted records
can carry `None`) and the failed tool's learned Whare Wananga know-how via the
shared `runtime.async_failure_hint` (relaxed gate, `UNVERIFIED`-tagged for
gate-failing records; novel errors feed the background re-learn). This is the
reactive know-how lane for ASYNC failures, which never produce an error-shaped
tool result - see `docs/memory/WHARE_WANANGA.md` (Delivery). The lookup is
hard fail-safe and runs before `consume_result`, so a Whare Wananga error can
never cause a result to be dropped or re-delivered: it cannot abort the drain
before `consume_result` runs.

---

## Configuration

In `~/.vaf/config.json`:

```json
{
  "sub_agents_in_separate_terminals": true,
  "subagent_timeout_enabled": true,
  "subagent_timeout_minutes": 120
}
```

### Settings:

| Setting | Default | Description |
|---------|---------|-------------|
| `sub_agents_in_separate_terminals` | `true` | Run sub-agents in separate terminal windows |
| `subagent_timeout_enabled` | `true` | Enable/disable timeout for stale sub-agents |
| `subagent_timeout_minutes` | `120` | Timeout duration in minutes (1-480) |

### Configuring via Settings Menu:

```
vaf run → S (Settings) → Sub-Agents: Timeout [ON - 120 min]
```

Options:
- **Toggle timeout**: Turn timeout on/off
- **Set duration**: 1-480 minutes (0 = disable)

### When to Disable Timeout:

Disable timeout (`subagent_timeout_enabled: false`) for:
- Very long research tasks
- Large codebase analysis
- Complex multi-step operations

The sub-agent will run indefinitely until it completes or is manually stopped.

---

## Technical Details

### File Locking

The IPC system uses platform-specific file locking mechanisms:

| Platform | Method |
|----------|--------|
| Linux/macOS | `fcntl.flock()` |
| Windows | `msvcrt.locking()` |

### Atomic Write Operations

Write operations run through `data_files.write_bytes_atomic` and are atomic through:
1. Writing to a temporary sibling created with `mkstemp` (`.tmp-*.part`, mode `0600`; the suffix is deliberately not `.json`, so a crashed write leaves nothing the queue globs try to parse), then `fsync`
2. Atomic rename via `os.replace()`

### Queue Files

| File | Purpose |
|------|---------|
| `pending_tasks.json` | Waiting tasks (not yet started) |
| `active_tasks.json` | Running tasks |
| `completed_results.json` | Completed results |

---

## Related Files

- `vaf/core/subagent_ipc.py` - IPC Implementation
- `vaf/cli/cmd/subagent.py` - CLI Commands
- `vaf/tools/librarian.py` - Librarian Sub-Agent
- `vaf/tools/research_agent.py` - Research Sub-Agent
- `vaf/tools/coder.py` - Coding Sub-Agent
- `vaf/core/agent.py` - Main Agent Integration
- `vaf/workflows/engine.py` - Workflow Engine (paused/resume integration for async sub-agent steps)
