# Tool and Sub-Agent Supervision

VAF runs tools, sub-agents, and workflow steps under a supervision layer whose job is simple to
state: **a single tool, sub-agent, or workflow step must never be able to freeze the backend, and
the Stop button must always work.** A blocking call cannot be allowed to hang the worker, and a
sub-agent that dies or goes silent must be detected and reaped.

There is no single `Supervisor` class - the supervision is a set of cooperating pieces. This
document maps them so the behavior is understandable and maintainable as one system.

## Two kinds of supervised work

| Kind | What it is | How it runs | How it is stopped |
|---|---|---|---|
| In-process unit | a pure-Python tool that runs in the worker thread (`tool.run()`) | wrapped in `run_bounded` on a daemon worker thread | cooperative stop check + hard deadline; on timeout/stop the thread is abandoned (Python cannot force-kill a thread) |
| Subprocess unit | a heavy sub-agent (coding/research/document/librarian/browser) | spawned as a child process; result returned via the file-based IPC queue | killable: SIGTERM then SIGKILL of the process tree |

The rule of thumb: genuinely blocking or long-running work belongs in a subprocess, because a
subprocess can actually be killed. Pure-Python tools run in-process and are bounded.

## In-process units: bounded, stop-aware execution

`vaf/core/bounded_run.py` wraps every in-process tool call so it can never block the worker
forever. `run_bounded(fn, *, timeout, stop_check, poll)`:

- runs `fn()` on a daemon worker thread and waits with a hard deadline,
- polls `stop_check()` every `poll` seconds (default `tool_stop_poll_seconds`),
- on timeout or stop, returns a recognizable **sentinel string** (`[VAF_TOOL_TIMEOUT]` /
  `[VAF_TOOL_STOPPED]`) instead of hanging; callers detect it with `is_abort_sentinel(...)`.

Python caveat: a thread cannot be force-killed, so on timeout/stop the worker is freed but the
underlying thread is *abandoned* (it keeps running until it finishes on its own). The backend stays
responsive regardless. Long pure-Python tools should therefore check the stop flag at safe points
and return early - see "Cooperative cancel" below.

A caller that wants an exception instead of a sentinel - a model call with a fallback of its
own (the tool router, the validation call, the failover's first chunk, `complete()`, the
document agent's `generate_text`, the research agent's searches and sections) - uses
`run_on_worker(fn, *args, timeout=None)`, or `call_with_deadline(fn, *args, timeout)`, which
calls inline when there is no timeout: one daemon worker, `concurrent.futures.TimeoutError`
when the time is up (the worker is abandoned, not joined), the callable's own exception
otherwise. `run_coroutine_on_new_loop(coro)` drives a coroutine on a loop of its own on such
a worker (for sync code that may sit inside a running loop). Like `run_bounded` they run the
call in a copy of the caller's context, so the call keeps its session, cost lane, account and
background run. A bare `threading.Thread` or `ThreadPoolExecutor` worker starts with an empty
context: measured, a thinking run's router and validation calls were booked as lane `main` of
the machine owner and routed like a chat. In the code a run's model calls are made from, every
raw thread, pool and executor start that is left is listed with its reason in
`tests/test_thinking_run_context_isolation.py`.

Several independent calls that may hang, such as the DNS lookups behind the host a room
invitation names, go through `run_bounded_all(calls, *, timeout, pool, in_flight=None)` instead:
it returns the answers that arrived within the time in all, leaves out a call that raised or
was too slow, and, without `in_flight`, cancels the ones still queued, so they never start
(with one, they stay queued for the next caller, see below). Its `pool` is a
`DaemonPool(workers, name)`: at most `workers` daemon threads, started as work arrives and
shared by every caller of that pool, so calls that hang occupy that many threads however often
they are made, and none of them holds up the exit of the process (the workers of a
`ThreadPoolExecutor` are joined at exit: a process with a 3-second call left on one ended after
3.04 s, with the call left on a `DaemonPool` after 0.24 s, measured). A worker counts toward the
cap once it started, so a thread that could not start does not hold its place.

With an `InFlight` shared by the callers, a key whose call is still running or queued is not
started again; the caller joins it, and a queued call stays queued for the next caller
instead of being cancelled, at most one per key. A key counts only if its call finished by
the key's own limit: for a call the caller started, its own deadline; for a call it joined,
the earliest of its own deadline, the starter's deadline and, with `InFlight(join_wait=...)`,
the time it joined plus `join_wait`. The moment a call finished is taken where it ends, so an
answer that came after its limit does not count even when the caller looks only later. The
caller returns once every key is answered or past its limit, so while calls hang, with
`join_wait` set, a call costs its full time only to the caller that started it.

The per-call budget is DECLARED by the tool: `BaseTool.timeout_seconds`, or `budget_seconds(args)`
when it follows the call's own arguments (`vaf.core.bounded_run.tool_budget_seconds` resolves it;
without a declaration, or with one that fails or answers nonsense - zero, negative, infinity, NaN - it is `tool_timeout_seconds`).
A filesystem agent is not forced to wait the full research budget: the librarian declares
`librarian_timeout_seconds`, the sub-agents `subagent_timeout_seconds`, the browser
`browser_timeout_seconds`, and `host_bash` the command's own timeout (up to 600 s) plus a margin -
it used to be abandoned at the generic 120 s while it accepted a 300-second command. The coder's
inner tools declare theirs too, since the coder runs them through the funnel: `bash` its command's
timeout (up to 300 s) plus 30, and for a root command in a sandbox environment the 900 s the
hand-back of `/workspace` may take on top; `run_tests` its test timeout (default 180 s) plus
everything around it (`PREPARATION_SECONDS`: creating the run folder, copying the project in,
the pytest probe, installing pytest on the fallback image, removing the copy, each on its own
clock); `python_exec` its own timeout plus 15. `send_to_user` with a `file_path` has at least
360 s, because a long text in parts, a large file uploaded twice and a note about each can take
about that long over Telegram; an abandoned call would keep sending. These were
tool NAMES in `bounded_run.py` before, which a tool registered by an embedder could never join.
A small set of tools manage their own lifecycle and are deliberately **not** wrapped - each
declares `self_supervised = True` on its class: `browser_agent` (its own in-loop stop
monitor + `max_steps`, plus a `_stop_watchdog` THREAD that survives a starved event loop: it cancels
the whole run task from outside and, after a grace period, restarts the `vaf-browser` container to
sever a blocked CDP socket - see the stop section in `BROWSER_AGENT.md`), the workflow
orchestrators `create_agent_workflow` / `execute_workflow` (the engine
already bounds each step, so bounding them again would double-bound), `python_sandbox` (it runs
a stop-aware poll loop with its own deadline that kills the Docker exec the moment Stop is requested -
being abandoned by `run_bounded` would race that kill against the stop flag being cleared),
`sandbox_exec` (the same stop-aware bounded run inside the caller's sandbox environment, which ends
the command there by its marker), and `coding_agent` (a large edit legitimately takes many minutes; its loop polls `should_stop` each
iteration and commits on every exit path, so a flat timeout would abandon it mid-edit and leave the
file half-written).

**The workflow engine reverses this for one tool.** A workflow step computes the
declared self-supervised tools of its registry minus `browser_agent`, handed to its
`ToolCaller` (which passes it to `run_tool_bounded(self_supervised=...)`), so
`browser_agent` *is* bounded inside a workflow - at its declared browser budget - while it
stays self-supervised as a standalone `execute_tool` call. A workflow must not be able to
stall forever on one browsing step. Its `timeout_for` (`_workflow_step_timeout`) accepts
the `default` keyword, so it receives each tool's own budget and only raises the floor for
heavy sub-agent steps. The spawn branch (a sub-agent step run as a child and awaited over
IPC) and the executor's silence watchdog ask for the step tool's own budget the same way.

### Cooperative cancel

Because an abandoned thread keeps running, the longest in-process tools cut themselves short on Stop
rather than being abandoned, in one of two ways:

- `librarian` (wrapped by `run_bounded`): its filesystem walk is a pruned `os.walk` with a wall-clock
  deadline, so it returns before the bound would abandon it.
- `python_sandbox` (self-supervised, so `run_bounded` does not wrap/abandon it): its execution is a
  stop-aware poll loop that checks `TaskQueue().should_stop(get_current_session_id())` and, on Stop,
  kills the Docker exec (and the in-container process) immediately instead of letting it run to the
  timeout.
- **Thread-local cancel event** (`bounded_run.cancel_requested()`): when `run_bounded` abandons a
  worker (Stop or timeout), it sets a cancellation event visible ONLY to that worker thread. Unlike
  the shared `should_stop` flag - which the main loop clears as soon as it honors the Stop, so a
  late-polling abandoned worker sees `False` and crawls on - the event stays set for that worker
  forever. Long-running tools check it between units of work and exit early: `web_search` does at
  every result page, before each per-page summary LLM call, and before the final synthesis (live
  incident 2026-07-16: an abandoned search kept feeding the single local llama-server for 40+
  seconds after Stop). New long-loop tools should adopt the same checkpoints.
- **Scoped cancel for other workers** (`bounded_run.cancel_when(check)`): a context manager that
  arms the same thread-local flag for a worker `run_bounded` did not start, such as a loop executor
  thread. Inside the block `cancel_requested()` and `cancel_check()` also answer True once
  `check()` does; an outer `run_bounded` flag keeps working, the previous flag is restored on exit,
  and a `check` that raises counts as False. The check must belong to the work that waits: the
  browser run arms it with its own end (its task is done) around the jar handover and its own CDP
  resolve, not with a counter another run's end also moves. `resolve_cdp_ws_url` and the
  handover's waits (previous holder's transfer, the handover mutex, another process's page check)
  honour the flag, so a stopped run no longer leaves a thread dialing the DevTools port until the
  30 s deadline or holding the handover; only the container commands of a cross-user wipe still
  run to their end (named in BROWSER_AGENT.md, "Stopping a run"). Internal, not on the facade: two sites use it, both in the
  browser lane.

## Background host commands (`vaf/core/processes.py`)

A command that runs longer than anybody wants to wait - a local test server, an upload, a
build - used to block the whole turn, and past the tool's budget it was abandoned.
`host_bash(background=true)` starts it detached instead and returns its id at once; the
agent works with it through `host_process` (`list`, `log`, `write` a line to its input,
`stop`). When the command ends on its own, the chat that started it gets a **wake turn**
through the same lane a fired timer uses (`task_queue.enqueue_wake_turn`, `metadata.wake =
"process"`), carrying the person's identity and the end of the output.

Boundaries, each deliberate:

- **One chat, one person.** Every lookup takes the user scope AND the session; an id from
  another chat or another person reads as unknown.
- **A private log** under `<config dir>/processes/<session>/`: owner-only folder, 0600 file,
  never the project folder. This run's logs are removed when VAF ends the commands.
- **At most 8 running per chat** (`MAX_PER_CHAT`).
- **They end with an orderly VAF shutdown**: an atexit hook, and the tray's quit calls
  `terminate_all()` before its hard exit, which runs no atexit hooks. A crash that bypasses
  both leaves them running; the registry is in memory.
- **Not where nobody can be woken**: one check for every background lane
  (`processes.background_refusal`, asked by `host_bash`, `sandbox_exec` and
  `python_sandbox`), refusing four cases:
  - a messaging-channel chat, which has no wake delivery;
  - a sub-agent's own process, which ends before the command (the answer says to report that
    the main chat should start it);
  - a call without a chat. This is stricter than before for `host_bash`: such a call used to
    start a command whose end nobody heard of;
  - a process where no lane runs wake turns. The prompt interfaces (`tui_mode: modern`,
    `--classic`) read nothing from the queue (see [TUI.md](../platform/TUI.md)), so a background
    start there is refused instead of promising a report that never comes; `set_timer` refuses
    there for the same reason. The full-screen app and VAF as a service run them:
    each declares itself (`task_queue.declare_wake_runner`).
- **Stopped as a tree and as its process group**: `Platform.terminate_process_tree`, the one
  kill used for sub-agent children too - a command run through a shell is only the shell's
  child, and a grandchild that detached (`( server & )`) is nobody's child any more but keeps
  the group the command started. The group id is recorded at start, because once the shell
  has exited a lookup of its group fails, and a detached server is then all that is left.
  After the shell has ended only the GROUP is signalled (`Platform.terminate_process_group`),
  never the recorded pid: that pid may belong to an unrelated process by then, while a group
  id is not handed out again while a member lives. Without psutil the same order holds:
  SIGTERM, the grace period, then SIGKILL.
- **The wake is not an unattended turn.** A fired timer is the person's own scheduled order,
  so what it sends leaves at its time; a finished command orders no send, so anything the
  agent drafts after it stays behind the outward hold like any chat turn
  (`_unattended_turn`, set by the queued task's turn binding, `_task_turn_binding` in
  `headless_runner.py`).
- **The Stop button leaves them running**, deliberately: it stops the turn, and a command the
  agent put in the background on purpose is not part of the turn. `host_process(stop)` is
  how one ends early.

## Subprocess units: bounded IPC wait, liveness, real kill

Heavy sub-agents run as their own process and report back through the file-based IPC queue
(`vaf/core/subagent_ipc.py`; see [Sub-Agent IPC](SUBAGENT_IPC.md)). Inside a workflow,
`WorkflowEngine._await_subagent` waits for the result **bounded and stop-aware**, in priority order
each tick:

1. return as soon as the IPC result arrives (`consume_result`); a result whose IPC status is
   `failed` or `timeout` comes back as `Error: <tool> did not finish: <reason>`, so the step
   fails whatever the child wrote (see "How a step's outcome is decided" in
   [WORKFLOW_SELECTION.md](WORKFLOW_SELECTION.md)),
2. on Stop, kill the child and abort,
3. **liveness**: a spawned sub-agent pulses a heartbeat roughly every 3 s; if none arrives for
   `subagent_liveness_timeout_seconds`, the unit is treated as dead/stuck and reaped
   (`subagent_ipc.check_zombies`),
4. a worst-case hard deadline (the per-agent budget) as the absolute ceiling.

The kill is real: spawned children are tracked in `Platform` and stopped with a SIGTERM then SIGKILL
of the process tree (`Platform.terminate_process_tree`) (`Platform.stop_webui_subagent_processes(session)` for a whole session,
`Platform.stop_webui_subagent_process_by_task(task_id)` for one unit). On kill the IPC task is failed
so any waiter unblocks.

## Stopping work (`stop_session`, `revoke_account`)

The Stop button is one framework function, `vaf.core.revocation.stop_session(session_id)`
(the WebSocket handler in `vaf/harness/web_server.py` calls it; it is on the facade as
`vaf.stop_session`):

1. `TaskQueue.stop_chat(session_id)` - drops the queued (not yet running) follow-ups and, in the
   same lock hold, sets a stop flag that the in-process bounded waits and the engine's subprocess
   wait both poll, so in-flight work aborts within roughly the poll interval. The flag is set only
   while the chat runs (a task a worker took, a drain claim, or a `chat_step`/`run()` declared
   with `TaskQueue.turn_running`) and is taken away when the chat goes idle (`task_done`, the
   release of a claim, the end of the turn): a stop that found nothing running does not stop the
   chat's next turn. The one hold means a stop and a worker's `get` never miss each other: the
   task is either still queued (dropped) or already taken (flagged).
2. A turn a worker took but has not started yet sees the flag at the runner's start check and does
   not run.
3. A confirmation dialog the session is waiting on is answered "cancel"
   (`vaf.core.confirmation_store.cancel_gate`). The wait itself runs in half-second slices and checks
   the stop flag and a revoked account too, so it never holds a stopped turn for its five
   minutes.
4. `Platform.stop_webui_subagent_processes(session_id)` - kill-tree of that session's child
   processes, and their IPC tasks are failed - unless sub-agents are running and the Stop was
   not the explicit "all" (`include_subagents=False`): then the generation stops and the
   sub-agents keep working.

A command the agent runs in the FOREGROUND (`host_bash`, `python_exec`) goes through
`vaf.core.processes.run_foreground`: its own process group, a wait in half-second slices, and
on Stop - or at its timeout - the whole tree is ended, not only the shell. `ssh` keeps its own
wait (it streams uploads and downloads under a byte cap) and ends its process group the same way
(`bounded_run.cancel_check`). `ftp` runs no process: it checks the same `cancel_check`, and its
own time limit, between the blocks of a transfer and ends it there. Background commands
(`host_process`) are spared by Stop, as above.

A call that was stopped or ran out of time is not reported as finished: the funnel's
`tool_end` carries `aborted: "stopped" | "timeout"` (`tool_dispatch.abort_kind` reads the
sentinel), the timeline records `status="unknown"` and the chat bubble says the outcome is
unknown - the worker thread was abandoned, so a send may have left and a write may be half done.

Taking an account's access away (`revoke_account(user_scope_id)`, called by the admin routes on
deactivation and deletion; `stop_account_work` on a demotion or a narrowed allowlist) runs
`stop_session` for every session the account has queued or running, ends its background
commands as well, and tells the registered listeners (the web server closes the account's
sockets, which carry the old role). While an account is marked revoked, the tool funnel refuses
its calls BEFORE the admin exemption (a queued turn still carries its old role), the funnel's
own stop check ends a tool call already running in any lane, the runner drops its queued turns,
and automations neither start nor deliver. The lanes that start work without a token in hand
(queued turns, automations) also ask `account_stands`, which reads the application's account
directory, so a deactivation outlives a restart.

## Watchdog: live status and per-unit kill

The currently-running subprocess units are exposed read-only and can be killed individually
(`vaf/api/supervisor_routes.py`):

- `GET /api/supervisor/status` - live units from the IPC active queue: agent type, runtime,
  heartbeat age, and whether a unit is stale (no heartbeat for longer than the liveness window).
- `POST /api/supervisor/cancel {task_id}` - kill one unit's process tree and fail its IPC task.

Both endpoints are caller-scoped (unit payloads carry user-authored task text, and a task id is
enough to cancel a unit, so the unfiltered listing was a cross-user leak): an admin - including
the tokenless localhost desktop, which resolves to the local admin - keeps the full watchdog view
with `?session` as an optional filter, and each unit is attributed with the owning username for
the Logs Overview panel. A non-admin only ever sees (and can only cancel) units whose session is
owned by their own scope; a foreign or unowned `?session` yields an empty list rather than a 403
because the web tool bubble polls generically. Sessions without a recorded scope count as
admin-only, matching the WebSocket ownership policy. Guarded by `tests/test_supervisor_scoping.py`.

The WebUI shows this **inline in the sub-agent's own tool bubble** - gated on a live supervised unit
(matched by task id), so it stays visible while the delegated subprocess runs even though the tool
call itself already returned. A sub-agent that has no tool bubble (a **workflow step**) instead
surfaces its heartbeat and runtime as lines in the **Workflow Runtime terminal**, emitted by the
engine's wait loop. See [Workflow UI Components](../web-ui/WORKFLOW_UI_COMPONENTS.md).

## Worker and queue model

Requests are processed by worker threads pulling from a single shared `TaskQueue`
(`vaf/core/task_queue.py`):

- **Per-session serialization.** The queue tracks in-flight sessions (`_session_inflight`) and never
  hands the same session to two workers at once - a session's turns run strictly in order.
- **Order.** First the priority band (lower first: `RELOAD_CONFIG` at 1, turns at 10, a compaction
  at 15). With `queue_policy: weighted_fair`, interactive / automation / background task classes
  then share the workers by the budget `queue_weight_*` (5/3/1); the default `legacy` policy has one
  lane. Inside every band (and class) the next task goes to the **person served least recently**
  (`vaf.core.fair_queue.FairOrder`, round robin), so one person with turns in three chats no longer
  holds up somebody else's one turn (measured before: A1, A2, A3, B1; now A1, B1, A2, A3). One
  person's own turns stay in arrival order, and a task whose chat is in flight is skipped and keeps
  its place, as before. The fair key is the canonical scope (`enqueue_user_scope_id`, else
  `user_scope_id`; the local admin's aliases are one key, a task without a scope is `default`); a
  session command is keyed `HOUSEKEEPING_KEY`, never its sender's scope.
- **Place report.** `TaskQueue.add(..., on_wait=...)` hears the task's place (`WaitInfo`, resource
  `chat`) whenever it changes, and position 0 when a worker takes it after a wait; a task removed by
  Stop hears nothing more and those behind it move up. The place is the place in line, in-flight
  chats ignored: a turn behind its own chat's running turn also waits for that one. The web chat
  and regenerate enqueues pass it and send `chat_wait` to that chat's subscribers, after a grace of
  0.5 s (`CHAT_WAIT_GRACE_S`) so a turn an idle worker takes right away shows nothing, and only
  while the chat still has a turn queued (a Stop within the grace sends nothing).
  `wait_for_session` gives the same place to a reload (`history_update.chatWait`).
- **Bounded cost.** One chat reports one place, its first queued turn's; a later turn of the same
  chat starts reporting when it becomes the first. Places are counted up to `PLACES_COUNTED` (20);
  a turn further back hears `PLACES_COUNTED + 1`, place 21 or later, shown as "at least 20 ahead",
  without an ETA. A change
  works out at most 20 picks on copies limited to each person's first 20 turns, and looks only at
  the chats within the counted places now or at their last report. Measured on 2000 queued turns
  of one account: before these bounds every other person's enqueue simulated 2001 picks and fired
  2000 callbacks (about 9 ms under the queue lock, on the event loop for a web turn); after them,
  20 picks and at most 21 callbacks (about 0.15 ms), pinned by counts in
  `tests/test_task_queue_fair_order.py`.
- **Fairness starts at the second waiting turn.** `FairOrder` forgets who was served when a band
  runs empty, so with one worker a turn taken from an empty queue does not count against its
  person: alice's A1 taken at once, then A2 and B1 queued, gives A2 before B1. From then on the
  round robin holds.
- **ETA and numbers.** The runner tells the queue its effective worker count (`set_workers`). The
  ETA is `ceil(position / workers) * p50(service time)` over the last 15 minutes, None below three
  turns (session commands are no samples). `TaskQueue.metrics()` feeds the `chat` entry of the
  `queues` health row (counts, never who).
- **Named boundaries.** The queue never refuses and has no cap per person: a dropped chat message is
  worse than a wait, and the round robin bounds one person's cost to another at one turn per round
  per band. Channel turns (Telegram, WhatsApp, Discord, email) get the fair order but no waiting
  message, which would be an extra outbound message on someone's messenger. Thinking and automation
  runs use their own `Agent` and never enter the queue (a thinking run on the local model yields to
  every queued or running turn); moving automations in would change their timeout, room binding and
  tool stripping, a change of its own. The voice call reply goes to the model directly, because a
  live call cannot wait behind a chat turn (it refuses as `busy_local` while the model is exclusive).
- **Pool.** `vaf/core/headless_runner.py` runs up to the **effective** worker count: the configured
  `parallel_main_workers` clamped per provider - API providers to `max_parallel_api_workers` (default 5),
  `provider=local` to `max_parallel_local_workers` (default 2, further clamped to the llama-server
  `--parallel` slots) to avoid VRAM exhaustion. Default is 1 (serialized). With more than one worker,
  **different** sessions are processed concurrently while each session stays serialized - the per-session
  lock holds in **both** policies, so `weighted_fair` only adds lane fairness across task classes (recommended
  alongside `parallel_main_workers > 1`).

Stop requests are per-session (`stop_chat` / `should_stop` / `clear_stop`), so stopping one
session never affects another, and they live only while that session runs.

Known limitations with more than one worker (only worker #1 owns the web-interface registration):
editing a **custom tool** in Settings hot-reloads worker #1 only - workers 2..N keep the old tool
definition until the next restart; and the "session active" hint on reconnect reflects worker #1's last
task (cosmetic - live status comes from `manager.latest_state`, and Stop is per-session).

### Concurrency and session isolation

`parallel_main_workers` defaults to 1, but that does NOT mean one turn at a time. Three
tool-dispatching lanes are unconditional daemon threads in the web-server process: the chat worker,
thinking (enabled by default) and the automation scheduler. Different sessions therefore dispatch
concurrently on a stock install, and the session context must not leak between them. It does not,
because:

- **User context is per worker.** Each worker has its own `Agent` instance; the per-task user scope,
  username, and role live on that instance, not in shared globals.
- **Session id is per context, with no process-wide fallback.** `subagent_ipc` keeps it in a
  `ContextVar` whose default is a sentinel, so "nobody has said" is distinguishable from "this run
  belongs to no session". A module-global fallback used to sit beside it for helper threads that
  read without a context; it was a tenant selector where the last writer won, and it is gone. A lane
  that owns no session says so - the automation scheduler declares `None` before it dispatches
  anything - and a lane that was never told resolves nothing rather than borrowing. `run_bounded` runs each in-process tool inside a
  copy of the caller's context, so the session id propagates into the tool's worker thread, and an
  *abandoned* (timed-out/stopped) thread keeps its own session, so its late writes are tagged
  correctly rather than with whatever a later turn is doing.
- **Sub-agent spawns carry context explicitly.** The spawn sites pass session/task/agent context to
  the child through `Platform.open_new_terminal(..., extra_env=...)` (the child's own environment)
  instead of mutating the parent's process-global `os.environ`, so concurrent spawns cannot clobber
  one another. A child is registered and killed under the session it was actually spawned for.

`VAF_SESSION_ID` is the PROCESS BOUNDARY channel and nothing else: a spawn writes it into the
child's environment, the child declares it into its own context at bootstrap, and no lane in the
parent writes it at all. `get_current_session_id()` consults it only when a context was never told,
which in the parent means a helper thread nobody assigned to a run - and such a thread has no
business addressing a browser.

That ordering used to be the other way round at about a dozen readers, and it was not merely a
mis-tagged notification. `get_session_workspace_dir` resolves a WRITE DESTINATION through it, the
coder's self-supervised loop resolves its STOP check through it, and `record_created_file` persists
the resolved path into the addressed session's record. The document tools write with a raw `open()`
and call `is_safe_path` zero times, so the per-user file jail never sees those writes - it is
reached only from inside `is_safe_path`.

## Timeouts and configuration

| Key | Default | Governs |
|---|---|---|
| `tool_timeout_seconds` | 120 | generic in-process tool call |
| `librarian_timeout_seconds` | 60 | filesystem agent (should be fast) |
| `subagent_timeout_seconds` | 300 | coding / research / document sub-agent |
| `workflow_agent_step_timeout_seconds` | 1800 | **floor** for a coding/research/document step inside a workflow |
| `browser_timeout_seconds` | 1800 | worst-case browser ceiling (liveness is the real guard) |
| `subagent_liveness_timeout_seconds` | 60 | no-heartbeat window before a child is reaped |
| `tool_stop_poll_seconds` | 0.5 | how often the bounded wait checks stop/deadline |
| `parallel_main_workers` | 1 | number of worker threads |
| `queue_policy` | `legacy` | `legacy` or `weighted_fair` |

## Source files

| File | Role |
|---|---|
| [vaf/core/bounded_run.py](../../vaf/core/bounded_run.py) | bounded, stop-aware in-process execution + per-agent timeouts |
| [vaf/workflows/engine.py](../../vaf/workflows/engine.py) | `_await_subagent` - bounded IPC wait + liveness + kill for subprocess steps |
| [vaf/core/platform.py](../../vaf/core/platform.py) | spawned-child registry; `stop_webui_subagent_processes` / `_by_task` kill-tree |
| [vaf/core/subagent_ipc.py](../../vaf/core/subagent_ipc.py) | IPC queue, heartbeats, `check_zombies`, active-task status |
| [vaf/api/supervisor_routes.py](../../vaf/api/supervisor_routes.py) | watchdog status + per-unit cancel API |
| [vaf/core/task_queue.py](../../vaf/core/task_queue.py) | per-session serialization, fairness, per-session stop flags |
| [vaf/core/headless_runner.py](../../vaf/core/headless_runner.py) | worker pool (`parallel_main_workers`) |

See also [Sub-Agent IPC](SUBAGENT_IPC.md) and [Browser Agent](BROWSER_AGENT.md).
