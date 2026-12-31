# Workflow Selection & Recommendation Architecture

## Overview

VAF uses a **two-phase workflow system**: an LLM-powered router detects whether the user's request matches a workflow, and the **main agent** decides whether to actually execute it. This prevents false-positive auto-executions (e.g. triggering `create_website` when the user asks to *change* an existing site) while keeping the full power of multi-step workflows available.

With the **Agatic vNext** update, the Workflow Router is fully dynamic and "Plug & Play" - it discovers available workflows at runtime and maps user intent to capabilities without hardcoded rules.

The same router pass also covers **skills** as a second tier: if no workflow matches, the router checks whether an Agent Skill (SKILL.md) matches and, if so, suggests it. See [Skills](SKILLS.md).

---

## Architecture

### Old Flow (auto-execution)

```
User message
    → _try_workflow() [LLM router]
        → Match found → execute immediately → return result (agent never runs)
        → No match   → return None → agent LLM runs
```

**Problem:** The main agent - which has full conversation history, `[SESSION WORKSPACE]`, and user tone - was never consulted. A fast LLM call made a binary, irreversible decision. Paths containing words like "Create" in the folder name could trip the router even for pure edit requests.

### New Flow (recommendation)

```
User message + [SESSION WORKSPACE] context
    → _try_workflow() [LLM router - same detection logic]
        → Match found → store as self._pending_workflow_hint → return None
        → No match   → return None
    → Agent LLM runs WITH full context:
        - [SESSION WORKSPACE]      → "is this an existing project?"
        - [WORKFLOW SUGGESTION]    → "should I use this workflow?"
        - Conversation history     → "user said 'Farben ändern' → this is an edit!"
        → Agent decides: call execute_workflow() OR call coding_agent() directly
```

**Exception - `@workflow_id` explicit prefix:** If the user types `@create_website make me a site`, the workflow is still executed directly without going through the hint system. This is an unambiguous user command.

---

## Routing Process

### Step 1 - Skip Conditions

Before the LLM router runs, `_try_workflow()` checks cheap fast guards. If any matches, the function returns `None` immediately and the main agent handles everything.

| Condition | Reason |
|-----------|--------|
| The turn belongs to an automation (`subagent_ipc.in_automation_run`, declared per context, so a chat turn beside it is still routed) | Automation tasks have their own `workflow_steps`; routing would double-execute. |
| `"CURRENT DOCUMENT (Editor)"` in input | User is editing a document; use `replace_editor_selection` / `document_editor` tools instead. |

One step earlier, `chat_step` does not call `_try_workflow()` at all for a background thinking run, an internal step (`skip_input`), a caller that passes `disable_workflows=True` (the headless runner does for chat channels and mail), and while the agent has an allowed tool set (`set_allowed_tools`). The last one includes the explicit `@workflow_id` prefix: that lane runs a workflow with no model call in between, on an engine built from the whole registry plus the coder-only tools, so under a set it would run every step past the set (measured: `@youtube_summary <url>` reached `python_sandbox`, `coding_agent` and `write_file`). The workflow and skill suggestions are skipped with it. Guard: `tests/test_allowed_tool_set.py`.

### Step 2 - LLM Router

```
┌─────────────────────────────────────────────────────────────────┐
│                  DYNAMIC WORKFLOW ROUTING                       │
├─────────────────────────────────────────────────────────────────┤
│                                                                 │
│  ┌─────────────────┐      ┌──────────────────────────────┐      │
│  │   User Input    │      │  Workflow Registry (Live)    │      │
│  └────────┬────────┘      └──────────────┬───────────────┘      │
│           │                              │                      │
│           ▼                              ▼                      │
│  ┌──────────────────────────────────────────────────────┐       │
│  │  ROUTER LLM (Intent Analysis)                       │       │
│  │  "Does this input match any workflow description?"   │       │
│  └──────────────────────────┬───────────────────────────┘       │
│                             │                                   │
│              ┌──────────────┴──────────────┐                    │
│              ▼                             ▼                    │
│      [MATCH FOUND]                    [NO MATCH]                │
│   Store as _pending_workflow_hint     Return None               │
│   Return None (agent always runs)     (Main Agent handles it)   │
│                                                                 │
└─────────────────────────────────────────────────────────────────┘
```

The router prompt includes **negative examples** to catch vague phrasings that might otherwise match creation workflows:

```
- User: "Die Webseite ist buggy, schau dir das an"  → none  (fix/debug request)
- User: "Fix the layout issue on the site"          → none  (fix/debug request)
- User: "Analyze this website for errors"           → none  (analysis request)
```

The router returns a single token: `workflow:<id>`, `skill:<id>`, or `none`. A
`skill:<id>` result is surfaced as a `[SKILL SUGGESTION]` hint instead of a
workflow hint (the two are mutually exclusive). Skill matching is described in
[Skills](SKILLS.md); the rest of this document covers the workflow path.

### Step 3 - Workflow Hint Injection

If the router matched a workflow, `chat_step()` prepends a `[WORKFLOW SUGGESTION]` block to the user input before calling the LLM (built by `_build_workflow_suggestion_note`, a pure module-level function so tests can pin the exact note):

```
[WORKFLOW SUGGESTION] The workflow "Create Website" (create_website) looks relevant to this request.
Pre-extracted variables: description="Restaurant website"
To start it call: execute_workflow(workflow_id="create_website", variables={...})
IMPORTANT: If the user is asking to edit or modify an existing project
(see [SESSION WORKSPACE] above), use coding_agent with project_path instead -
do NOT start a creation workflow.

<original user message>
```

When the user's own message mentions a workflow (same shared detection as Step 3b, `_mentions_workflow`), the note additionally offers `create_agent_workflow(action="run_temp")` as the fallback: a WRONG template match must not eat an explicit workflow request. Live incident: the suggestion was the only workflow path shown, the model rightly declined the mismatched template - and then did every step manually, because the run_temp hint lived only in the no-match branch. Advisory wording, like everything this router emits.

The hint is **one-shot** - it is consumed and cleared immediately. The next message starts fresh with no pre-set hint.

**Routing runs on the RAW user message.** The WebUI lane enriches the user input (the `[SESSION WORKSPACE]` preamble, front-office blocks) BEFORE `chat_step()`, and the router used to route on that enriched text: the preamble's wording (`coding_agent`, `projects`, `write_file`) steered a plain websearch request to a CODE workflow, and the variable extractor stuffed the entire preamble into `query=` (the same incident). `chat_step(raw_user_input=...)` now carries the pre-enrichment message; `_try_workflow(route_input=...)` uses it for the router match, variable extraction, the explicit `@workflow` parse, the workflow-mention detection, language detection and the intent lock. The LLM still sees the enriched text; gate checks that look for enrichment markers (the editor block) deliberately keep reading the enriched input. Lanes that pass the raw message as `user_input` already (CLI) omit the parameter. The TOOL router reads the same raw message, and never the `[WORKFLOW SUGGESTION]` this step prepends; `execute_workflow` is pinned into the turn's tool set instead, so the suggestion can be followed (TOOL_ROUTER_ARCHITECTURE.md, Hybrid Router). The files a person attached with `@path` at a terminal are part of that message: the router reads them in place, attached to the service as with an agent of the terminal's own.

### Step 3b - No SAVED Template Matched

When the router finds nothing (most requests), `_try_workflow()` appends a short system hint instead of the `[WORKFLOW SUGGESTION]` block. This hint is NOT a "workflows are usually unnecessary" note - a saved-template miss says nothing about whether an **ad-hoc** workflow (`create_agent_workflow(action="run_temp")`) would help, since the router only ever matches against saved templates.

The hint branches on whether the user's own message mentions a workflow at all (`_mentions_workflow` in `agent.py`, the ONE shared detection also used by the Step 3 suggestion advisory: prefix-matched on `workf`, excluding "workforce" - case-insensitive and typo-tolerant on purpose, since a live incident's real request had "workflow" transposed to "workflwo", which a whole-word match would have missed):

- **Mentions a workflow, no template fits**: `create_agent_workflow(action="run_temp")` is surfaced as the option to reach for, not `list_workflows` (which would only surface saved templates - the wrong tool here).
- **No mention**: a lighter hint still offers `run_temp` for genuinely multi-step work, alongside `list_workflows`.

The substring match is deliberately cheap and imprecise (it can also fire on an unrelated mention - small talk about "my daily workflow", a document literally named "workflow doc"), so **both branches stay advisory, not directive** - matching this file's own "agent decides" principle from the New Flow above. Neither branch instructs the model that it *must* call `run_temp`; both explicitly defer to its judgment and note the tool's own 2+-step requirement, so a false match cannot push an unwanted call and a genuine but single-step "workflow" request does not walk into the tool's own rejection with no warning. Domain examples are avoided entirely (the old fixed wording used "weather" as its example of something that never needs a workflow - directly contradicting a user who explicitly asked to run a weather lookup AS a workflow, and the model complied by doing every step manually instead of building one, per its own instruction).

### Step 4 - Main Agent Decides

The main agent sees:

- `[SESSION WORKSPACE]` - stable workspace path for this chat session
- `[ACTIVE PROJECT]` - most recently created/edited project
- `[WORKFLOW SUGGESTION]` - pre-detected workflow + pre-extracted variables
- Full conversation history

It can then make an informed decision:

| Situation | Agent action |
|-----------|-------------|
| User wants **new** creation, no workspace | `execute_workflow(workflow_id=..., variables={...})` |
| User wants to **edit** an existing project | `coding_agent(task=..., project_path=<workspace>)` |
| Not sure what workflows exist | `list_workflows()` |
| No workflow needed | Use any other tool directly |

---

## Agent Tools

| Tool | Purpose |
|------|---------|
| `execute_workflow(workflow_id, variables)` | Start a workflow by ID with optional pre-filled variables |
| `list_workflows()` | Browse all available workflows with descriptions |
| `create_agent_workflow(action, ...)` | Create and run workflows at runtime (see below) |

Both `execute_workflow` and `list_workflows` are available to the main agent. The agent can also **adjust the pre-extracted variables** before calling `execute_workflow` - the hint is a starting point, not a constraint.

### Where a workflow runs: in the background when it can

A workflow used to run INSIDE the chat turn that started it, for as long as it took, and one
chat worker serves every chat by default, so the whole app waited with it. Now every lane that
starts a workflow - `execute_workflow`, `run_temp` and the `@workflow_id` prefix - starts it as a
process of its own through ONE launcher, `vaf/workflows/background.py`, and the turn ends at
once: the tool result is the sub-agent async marker, the agent tells the person the run has
started, and the result arrives in the chat when the run ends (the child reports through the
sub-agent IPC, and the runner's drain delivers it once and lets the agent carry on). All of
these must hold, otherwise the workflow runs inline as before:

- `sub_agents_in_separate_terminals` is on (the default) and this process is not itself a
  sub-agent or workflow child;
- there is a chat session to come back to;
- the agent that starts it has no application authorizer (`set_tool_authorizer`): a callable
  cannot cross into the child, so a run the application must see stays inline, where the
  engine is handed it;
- every tool the plan names exists in the child. The child has the workflow primitives
  (`tool_overlay.PRIMITIVE_NAMES`, which cover every built-in template), not the agent's live
  registry: a plan that names a mail, calendar, custom or MCP tool runs inline. NAMED
  BOUNDARY: giving the child the full registry means constructing an Agent there, and none of
  the built-in templates needs it.

The process runs as the account that started it: the caller's scope and role are handed over as
data, so the account's tool and workflow lists hold there (`background.identity_for_child`). A process that has a chat but cannot tell whose it is stops,
and the chat hears that the workflow did not run. `vaf workflow run <id>` typed into a terminal
has neither and runs as the machine owner.

A saved workflow's values and a temporary plan reach the child the same way, as the task's stored
text, never on the command line (`vaf workflow run <id> --variables-from-task`,
`vaf workflow run temp --plan-from-task`). The plan arrives exactly as the chat normalised it:
repaired steps, the validation flags the chat turned on for its content steps, the variables,
`keep_files` and the user intent. The child runs the same per-step validation
(`vaf/workflows/step_validation.py`, the one validator, asking the model through `complete()`
there) and the same cleanup of throwaway files (`engine.remove_temp_intermediates`), and reports the same "THE WORK IS DONE" summary with every
step's result. A second launch of the same workflow in the same chat while one runs is refused
(register-then-verify, `spawn_subagent(exclusive=True)`), never run inline next to it.

NAMED BOUNDARY: a workflow's steps run one after another; there are no parallel steps. The
engine isolates a sub-agent step through process-wide environment variables (`VAF_AGENT_TYPE`,
`VAF_TASK_ID`, `VAF_IN_SUBAGENT_TERMINAL`, set and restored per step), and in a background run
such a step runs inside the workflow's own process. Two at once would need the step's identity
as data rather than environment, and an ownership mark the chat's result drain can see across
processes (`mark_engine_owned` is in-process only). What parallel steps were wanted for -
several reviewers of the same work, read together - is the chat lane's fan-out: up to four
`librarian_agent` or `research_agent` runs started in one round, delivered as one answer
([SUBAGENT_IPC.md](SUBAGENT_IPC.md), "Several at once").

A weak model can confuse the two: `execute_workflow`'s `workflow_id` must be a **saved template id** (from `list_workflows`), never the name of a tool - in particular never `"create_agent_workflow"` itself, which is the *other* tool (builds/runs a workflow, does not look one up by id). Both tools' descriptions now say this explicitly, and `execute_workflow` detects a live tool-name collision and redirects to the right tool instead of just repeating the template list (`vaf/tools/workflow_executor.py`).

The redirect is an ECHO-BACK when possible: a model that merged the two hints usually delivers a complete, correct run_temp payload inside `variables` (live incident: `execute_workflow(workflow_id="create_agent_workflow", variables={action: "run_temp", steps: [...]})` with perfectly good steps - after a prose-only redirect the model gave up on workflows and did every step manually). When `variables` carries `steps`, the error message hands back the exact `create_agent_workflow(...)` call to copy, with the model's own arguments verbatim (action defaulted to `run_temp`, oversized payloads fall back to the generic advice). Weak models copy reliably; they rephrase poorly. The redirect stays a MESSAGE - it never auto-forwards the call (dispatch gates and the "agent decides" principle stay intact).

### A workflow can end in THREE ways, not two

`WorkflowEngine.execute()` returns success, failure, or **paused**. A step that hands its work
to an async sub-agent (a document or browser step spawning a child) does not finish the run:
the engine saves the state and returns `WorkflowResult(success=False, error=None, paused=True)`.

Every consumer must branch on `paused` BEFORE it looks at `success`. A consumer that knows
only two outcomes reports a healthy run as a crash: on 2026-07-20 the user was told
`Workflow 'Research & Document' failed: None` (None because `error` is unset precisely when
nothing failed) while the document was still being written, and the assistant then apologised
for a crash that never happened. Three of the six consumers had the branch missing.

All lanes share one wording, `paused_tool_message()` in `vaf/workflows/engine.py`. It avoids
the words "failed" and "error" on purpose: both the repo's own result classifier
(`context.tool_result_is_error`) and a skimming local model key on them, and this text is the
opposite of a failure. `tests/test_workflow_paused_not_failed.py` pins the contract for every
consumer and freezes the consumer list, so a new lane cannot join without a paused branch.

Who continues a paused run is documented in
[SUBAGENT_IPC.md](SUBAGENT_IPC.md#who-resumes-and-how-far): the CLI drain runs the remaining
steps, while the Web UI drain currently only closes a run whose awaited step was the last one.

### How a step's outcome is decided

A step failed when its tool did not do its work, and the engine decides that with ONE rule,
`_step_answer_failed` in `vaf/workflows/engine.py`, which asks the shared
`vaf.core.tool_dispatch.tool_call_failed` (the coding loop asks the same function). It reads
the OPENING of the step tool's answer only, because a step's answer is data that later steps
receive: a page, a file or a report that mentions "Task Failed" or a `❌` further down did its
work.

- **A refusal is a failed step.** `Access denied: ...` (VAF's own data, a protected folder,
  outside your account's folders), `Invalid path`, `Source Error: ...`, the funnel's `Tool
  Error:` / `Security Error:`, `[ERROR] python_sandbox: ...` and the other openers of the
  shared classifier (`_ERROR_PREFIXES` in `vaf/core/context.py`). Before, the engine had a
  hand list of its own that knew none of the refusals: a `write_file` step refused with
  `Access denied:` was booked as done and the run reported success with nothing written.
- **A tool whose answer is content declares its failure openers.** `read_file` declares
  `failure_openers` (`Access denied:`, `Invalid path`, `Error:`, `Error reading `), so a file
  that begins with "Failed attempts" is a successful read; only those openers and the funnel's
  own refusals (`FUNNEL_FAILURE_OPENERS`: `Tool Error:`, `Security Error:`, the confirmation
  gate's `[ERROR] Tool '` and `[CANCELLED] Tool '`) fail it. A file whose first line opens with exactly one of them (a log that starts with
  `Error: `) is read as a failed step.
- **The coding agent's failure reports** open with `[VAF_CODING_AGENT_STATUS: FAILED]` or
  `### ❌` (`Task Failed`, `Repeated Error Detected`); both are shared openers. A `PARTIAL` or
  `COMPLETE` report is not a failure. After a workflow whose coder step ended without
  `[VAF_CODING_AGENT_STATUS: COMPLETE]` and with open tasks, `Agent._try_workflow` runs the
  coder once more on the folder the report names (its `Full Path` line), with `resume=true`
  and a short constant task: the coder keeps the plan stored there, its original request and
  its open tasks, and starts at the first open one (see "The plan store" in
  [CODER_ARCHITECTURE.md](CODER_ARCHITECTURE.md)). Before, it sent a hand-written task text,
  which the coder read as a new request and planned fresh. The continuation counts as done
  when its answer carries the `COMPLETE` signal; otherwise both answers are shown, with the
  call that continues the plan.
- **A spawned helper that failed or timed out in the queue is a failed step.** The sub-agent
  wait (`_await_subagent`) reads the IPC status and answers `Error: <tool> did not finish:
  <reason>`, whatever the child's text was.
- **A resumed run judges the awaited step the same way.** A child that finished but answered
  with its failure report fails the step: the run ends there, or, for an `optional` step, goes
  on and reports failed at the end. Its report is not handed to the next step. A run that
  pauses again keeps every earlier step in its record (`_completed_prefix`), so the final
  resume decides from all of them: an `optional` step that failed before the first pause, or
  an awaited one that failed before a second pause, still leaves the run failed. NAMED BOUNDARY:
  resume applies no `on_success` / `on_failure` jump for the awaited step, so a failed awaited
  step with `on_failure` ends the run rather than running the next step.
- **A failure is never retried.** The same arguments meet the same screen, and for a send or
  write tool a second run can double the effect. Assertions and validation retry only a
  SUCCESSFUL answer whose content is wrong. The context-overflow retry (truncated inputs, at
  most three runs) fires only on a FAILED answer that names the context; a successful answer
  that mentions a context size runs once (a send step whose message said so used to be sent
  three times). When those runs are used up, the last answer is booked as a failed step like
  any other.

The run's `error` is the failed step's answer in one line, at most 200 characters: a helper's
answer in its version for a person (`person_text`), without heading marks (`Repeated Error
Detected. The same error occurred ...`); an answer that does not open with `Error:` gets `Tool returned error message: `
in front. A failed step then does what the step says: the run stops (`stop_on_error`), goes on
(`optional`, the step stays failed and the run reports failed), or jumps (`on_failure`, the
step counts as handled and the run can still succeed).

NAMED BOUNDARY, its own change: a `bash` step whose command exits non-zero still counts
as done, because its answer opens with `$ <command>` and the exit line comes after the output
(and `grep`, `diff` or `test` exit 1 as an answer, not a failure; the exit status has to come
back as data, not as another text rule). A workflow automation whose run failed is recorded and
delivered as a failed run and is not counted as done (see "How a run's outcome is decided" in
[AUTOMATIONS.md](../platform/AUTOMATIONS.md)).

### `create_agent_workflow` - runtime workflow creation

The agent can define and run its own workflows at runtime without any human involvement. Two modes:

#### `run_temp` - ephemeral plan execution

```python
create_agent_workflow(
    action="run_temp",
    name="Research and summarize",
    steps=[
        {"input": "Search for {topic} news",        "tool": "web_search",   "output": "news"},
        {"input": "Write a 3-paragraph brief:\n{news}", "tool": "coding_agent", "output": "brief"},
    ],
    variables={"topic": "quantum computing"},
)
```

- No file is written to disk. Nothing is saved after execution.
- Ideal for complex one-off tasks: the agent designs a multi-step plan, executes it, and returns the result.
- Available to the agent in **any session** (not admin-only).
- It runs in the background when it can (see "Where a workflow runs" above); otherwise the `WorkflowEngine` runs inline in the turn, on the workflow primitives (`tool_overlay.workflow_primitives`, which include `bash` and `move_file`) with the agent's **full live tool registry** on top - all tools currently loaded, including custom ones - the same registry `execute_workflow` builds. Non-spawn steps run through the shared dispatch pipeline: the same `admin_only` block, account tool allowlist and embedder authorizer as chat (confirmation gate excepted - see [TOOL_ROUTER_ARCHITECTURE.md](TOOL_ROUTER_ARCHITECTURE.md)).
- Each step's `output` is available as `{variable}` in subsequent steps.
- **Weak-model step repair (`_repair_raw_step`):** the canonical step shape is `input` + `tool`,
  but a weak model reliably mangles the FIELD NAMES while getting the plan right - live incident:
  `{"action": "web_search", "description": "Wetter suchen (Berlin)", "name": "step_1_wetter"}`,
  which the old nested schema requirement (`required: ["input"]`) rejected wholesale
  ("'input' is a required property"); the model could not act on that message and regressed into
  planning spin until the loop guards ended the turn. Steps are now repaired before validation:
  `tool` also accepts step-level `action`/`agent_id`, `input` falls back through
  `code`/`task`/`prompt`/`instruction`/`query`/`description`/`name`, and an args-only step gets a
  synthesized label (the engine runs it via `args` anyway). A step with truly nothing usable
  still errors, now with a targeted message. Applies to `run_temp` AND `create`.
- **Weak-model safety net (auto-attach):** a weak model reliably NAMES step outputs but never
  references them - a live incident's final coding_agent step said "use the results from the
  previous searches" in prose, with no `{placeholder}` anywhere, so substitution had nothing to do,
  the coder received zero data, and the strict factual-data anchor made it render
  `[DATA NOT FOUND]` into every field of the deliverable. When a task-consuming agent step
  (`coding_agent` / `document_writer` / `document_agent` / `librarian_agent` / `browser_agent` -
  every agent tool whose primary arg is a free-text `task`; builders and analyzers alike)
  references NO prior step output in its template, the engine now appends a bounded
  "RESULTS FROM PREVIOUS WORKFLOW STEPS" digest of the actual results (3000 chars per result,
  9000 total) to the step's instruction. `research_agent` is deliberately excluded: its primary
  arg is a short `topic` query - attaching result data would pollute the search profile, and its
  job is to produce data, not consume it. Templates that DO reference an output - every saved
  template - are never touched. This applies in EVERY lane that runs the engine (run_temp, saved
  templates via `execute_workflow`, the CLI `@workflow` lane, automations with workflow steps).
  The full authored step list is logged as a `[RUN_TEMP]` line (backend log) so the next forensic
  is a grep, not an inference.
- **`input` + partial `args` merge:** a step may carry its instruction in `input` and only the
  EXTRA parameters in `args` (`{"max_results": 3}`) - exactly the shape the tool schema teaches.
  The engine used to build the call ONLY from `args` when present, silently dropping the input;
  web_search ran query-less and the whole run failed with "Error: No query provided." (live
  incident). The resolved `input` now fills the tool's missing PRIMARY parameter
  (`_PRIMARY_ARG_BY_TOOL`); steps whose `args` already carry it - every saved template - are
  untouched (their `input` stays a display label).
- **A JSON object as the step's input:** a step without `args` whose resolved `input` is a
  JSON object takes that object as the call's arguments. `engine.build_step_args` decodes it
  with the funnel's own decoder (`tool_dispatch.decode_arguments`). Two cases fail that step
  with the funnel's depth refusal (`too_deep_refusal`): an object that decodes and is nested
  deeper than 100 levels (`MAX_ARGUMENT_DEPTH`), and text the decoder gives up on with
  `RecursionError` (nested too deep to decode at all). The step's tool does not run, the
  step's result from an earlier pass is cleared, the progress callback gets its `error`
  event, and `optional`/`on_failure` apply as for any failed step. Every other decode
  failure makes the text the step's single argument: text that is not valid JSON, and an
  integer longer than Python's active digit limit (4300 by default, configurable with
  `PYTHONINTMAXSTRDIGITS`). The depth is measured only once the text has decoded, so an
  object 101 levels deep that also holds such an integer is text, not refused. Such input
  used to raise out of the engine and end the whole run with no result, measured with a
  fetched value chained into the next step through a `{placeholder}`. `_preflight_steps`
  refuses a literal one before anything runs; an input a placeholder can still change
  (`engine.template_may_substitute`, by the resolver's own rules) is left to the engine,
  because a substituted value can break the JSON and turn the input into text that runs.
  A `variables` string is decoded the same way
  (one that is not an object, or is too deep, is `{}`), and every later reader of
  `variables` sees the coerced mapping; a string there used to fail every step.
  `tests/test_workflow_step_args_decode.py` guards it, with a seeded fuzz against a
  reference decoder.
- **Completion carries every step's result:** both completion messages (saved workflows via
  `execute_workflow` and temporary ones) append a bounded "Step results" summary - one line per
  step with tool, status and result head (`engine.summarize_run_steps`). The completion used to
  show only the LAST step's output; when a template's final step produced garbage, the model read
  it next to "completed successfully", concluded the run produced nothing, and redid all the work
  manually (live incident; see also the removed librarian completion-message anti-pattern in the
  templates).
- **Step tool aliases.** A step may name `python_exec` or `python` (run as `python_sandbox`),
  `search` (`web_search`), `write` (`write_file`) or `read` (`read_file`); `_STEP_TOOL_ALIASES`
  in the builder, applied in `run_temp` AND `create`. An alias keeps the step's args, so the
  target must take every argument the source tool requires (`python_exec` and `python_sandbox`
  both take `code`; the sandbox is the lane a workflow may run without asking).
  `tests/test_workflow_step_preflight.py` guards that. `bash` is not an alias: it is a workflow
  tool of its own, and mapping it to the sandbox kept its `command` for a tool that needs
  `code`, so every such step failed in the background (live incident).
- **Checked before anything runs (`_preflight_steps`, `run_temp` AND `create`).** A temporary
  workflow usually runs in the background, so a step that cannot run used to fail there after
  the turn had ended. Every step is now checked in the same call: its args are built the way
  the engine builds them (`engine.build_step_args`, the one place that happens, with the
  `{placeholders}` left literal) and checked against the tool's schema the way dispatch checks
  them. Refused: a missing required field (a type mismatch alone never refuses, because a
  placeholder resolves at run time), a tool that does not exist (with `unknown_tool_hint`'s
  suggestion; `create` saves such a step and says so in its answer instead, because a saved
  workflow may run in a lane whose registry has the tool, such as the automation lane's
  channel tools), a `bash` step that downloads (`bash.command_needs_network`: pip, npm, pnpm,
  yarn when bare or with a fetching subcommand, so a package script such as `yarn dev` runs, the value of an option such as `--cwd app` never counting as the subcommand,
  git clone/fetch/pull/push, a system package manager, curl/wget), and any `host_bash`
  step. All problems of all steps come back as ONE `Error:` result that says nothing ran, one
  line per step, so a single retry can fix everything; a refused `create` writes nothing.
  The steps that download share ONE line (`steps 1, 2, ..., 20 (bash): these commands need
  the network, and the workflow shell has none.`) and ONE instruction, which names only the
  tools this caller may use (`vaf.advise_tools`, asked with the funnel's own stages) and
  hands exactly those to the turn, so the model can call them in the same turn even when
  the router did not offer them. With both: run them outside the workflow with
  `python_sandbox`, which has network and asks nothing but keeps what it installs or
  downloads in the sandbox (one call runs all of them, one `run(...)` per command in its
  code: every command runs even after one failed, and each prints OK or FAILED with its exit
  code and the end of its stderr, so the model reports each one as it came back. Output that
  is not UTF-8 is decoded with `errors='replace'` and any other exception is a FAILED line
  of its own, so one command cannot end the run for the rest; the command and the stderr
  tail are printed as `repr()`, so each command is exactly one line even when either holds a
  newline; each line is flushed, so the
  lines already printed survive a timeout of the whole call (the sandbox returns what a
  stopped run printed), and the instruction says that a missing line means that command did
  not finish; the call asks for `timeout=` 60 s plus 45 s per command, never less than the
  sandbox's 120 s default and at most its 600, both read from `PythonSandboxTool`), or with `host_bash(command="...")` (the
  command JSON-escaped, so a quote, a backslash or a newline stays one argument), one call
  per command that the user confirms,
  when the result must land on the user's computer. python_sandbox comes first because
  most of these commands (an install, a clone to work on) need nothing on the user's disk
  and it asks no question. Only python_sandbox (a regular account without the host_bash
  grant, a messaging channel): the sandbox sentence, then "Only if the user needs the
  result on their own computer, say that you cannot put it there from here." (not "tell
  them the commands", which sends a weak model straight to the by-hand answer). Only
  host_bash: one host_bash call per command, each spelled out. Neither: tell the user to
  run the commands themselves. Every command is spelled out, never only the first: a weak
  model copies the example and, shown one command, runs one and reports all done. The
  refusal is kept under the funnel's cut (`_REFUSAL_BUDGET`, 1900 characters): when both
  lists do not fit, host_bash points at the order of the sandbox code's `run(...)` calls;
  when even one list does not fit, as many commands as fit are spelled out (a binary search,
  not one rebuild per command, after trying all of them with the order reference first: the
  length is not monotonic at the top, because all but one shown adds the sentence that names
  the rest) and the rest are named by step number; when not even one
  command fits (a single command longer than the budget), no command text is shown and the
  commands are named by their step numbers only. Step numbers are capped at 30 per sentence
  ("1, 2, ... 30 and 970 more"), so no plan pushes the refusal past the cut. When the
  network steps are the plan's only
  problem, the instruction closes the refusal, because "call create_agent_workflow again"
  would send the model straight back into it; with other problems, "Fix the other steps and
  call create_agent_workflow again." follows. Measured on the live incident's plan, ten
  times `pip install vaf` and ten times `git clone https://github.com/Veyllo-Labs/VAF.git`,
  as `create_agent_workflow(action="run_temp")` answers it through a `ToolCaller` (the
  `run_as` fixture of `tests/test_workflow_step_preflight.py`, pinned by
  `test_the_live_incident_plan_spells_out_every_command`): 1891 characters with all twenty
  commands in the sandbox code (1811 for a regular account, sandbox only), where the
  per-step wording was 5369 and the chat funnel's 2000-character cut left the model only
  the first and last steps of it. Called
  outside a tool call (a direct run), every tool counts as offered. A `host_bash` step is
  refused because this lane runs its steps without the confirmation gate, while host_bash in
  chat asks for every command; the refusal points at host_bash in the chat only when the
  caller may run it, and otherwise says "host_bash is not available to you here; a command
  without network can be a bash step, otherwise tell the user to run it." NAMED BOUNDARY:
  the check is a private helper of the builder, the only planner that checks steps before
  they run; the facade's `ToolCaller` applies the same schema check at dispatch.
- **`bash` steps run in the workflow folder, without network.** The engine assigns the run's
  project directory as the shell's workspace (`_inject_workflow_paths`) and drops a
  step's own `base_dir` first, because the shell takes `base_dir` as the folder it may write;
  without a project directory, bash refuses. The jailed shell has no network, which is why
  the check above refuses a download there.
- **Minimum two steps.** A single-step `run_temp` is rejected with an error - a lone step has no output to chain and gains nothing from the engine, so the agent should call that tool directly instead. The only exception is a single `create_automation` step (scheduling a task, as the built-in "Create Scheduled Task" workflow does), which is allowed.

##### Step fields

| Field | Type | Description |
|-------|------|-------------|
| `input` | string | Prompt/instruction. Supports `{variable}` substitution. **Required.** |
| `tool` | string | Tool name (e.g. `coding_agent`, `web_search`). Default: `coding_agent`. |
| `output` | string | Variable name for this step's result. Default: `step_N_output`. |
| `description` | string | Label shown in progress display. |
| `on_success` | string | Jump to this step's `output` name on success. |
| `on_failure` | string | Jump to this step's `output` name on failure (suppresses abort); the failed step counts as handled (skipped), so the run can still succeed. |
| `optional` | bool | Go on after a failure instead of aborting; the step stays failed, so the run reports failed at the end. |
| `assertions` | list | Output checks - failed assertions retry only this step (not the whole workflow). |
| `max_assertion_retries` | int | How many times to retry on assertion failure. Default: `1`. |
| `validate` | bool | Opt-in: LLM-check this content/agent step's output against its goal, retry with a correction up to 3× then accept. See **Per-step output validation** below. Default: `false`. |

##### Available tools per step

| Tool | Best for |
|------|----------|
| `coding_agent` | Write/edit code, generate HTML/CSS/JS, structured files, analysis scripts. **Default.** |
| `research_agent` | Deep research (10+ sources), patent analysis, market studies, technical reports. |
| `document_writer` | Simple structured documents as .txt/.md/.docx ONLY (contracts, reports, letters); other extensions are rejected. Writes into the chat workspace (the injected `project_path` is ignored). |
| `librarian_agent` | File system: read/list/search files in directories. |
| `web_search` | Quick single lookup (news, facts, prices). |
| `write_file` | Write raw content to a specific path. |
| `read_file` | Read a file (e.g. output from a previous step). |
| `python_sandbox` | Data processing, calculations, Python scripts. |
| `send_to_user` | Delivery step: send the final message (plus optional produced file) to the user's main messenger, resolved at run time; Web UI fallback. See *Delivery steps* below. |

**Rule:** Use `research_agent` for patent/market/technical research needing many sources. Use `coding_agent` for file generation and scripts.

The table above lists the common ones, but a step can call **any tool the user has in chat - and may use there**: non-spawn steps pass the same hard policy, account allowlist and authorizer as a chat turn (confirmation gate excepted), and saved templates additionally pass the per-user workflow START gate - `search_tools`, `list_tools`, calendar/memory/GitHub tools, custom tools, etc. Both `run_temp` and **saved** workflows (`execute_workflow`) run on the agent's full live registry, plus the workflow primitives (`bash`, `move_file`) that the Main Agent normally delegates to sub-agents (`write_file` is registered to the Main Agent directly as well); both build it the same way, `workflow_primitives()` with the live registry on top. A step the model writes through `create_agent_workflow` (`run_temp` or `create`) cannot name `host_bash`: it is refused before the run (see above), and a model-written saved workflow (`# created_by: agent`) that still holds one from before is refused again whenever it is started: `execute_workflow`, the `@workflow_id` lane and `vaf workflow run <id>` (the person's command and the background child of both chat lanes) each call `agent_workflow_refusal` once. Inside a tool call (`execute_workflow`) its closing line points at host_bash in the chat only for a caller that may run it, and advises it; the `@workflow_id` lane and `vaf workflow run` ask outside any tool call, where nothing can be handed over, and keep that line as it was. NAMED BOUNDARY: `create_automation` has a second model call generate the steps of an automation's workflow from the task text (`vaf/tools/automation.py`); nothing checks those steps for `host_bash`, and automations run with the confirmation gate off, so such a step would run unasked. host_bash declares `accepts_call_confirmation` and reads such an unconfirmed step with the stricter `host_unattended` command profile, which refuses a network share or Windows device path ([SANDBOXING.md](../security/SANDBOXING.md)); refusing the whole unconfirmed call, as `python_exec`, `ssh` and `ftp` do for theirs, would cover every lane but changes what existing automations may do and is a feature of its own. (Saved workflows previously used a fixed subset, which is why a step like `search_tools` could report "Tool not found" - they now overlay the same live registry as `run_temp`.)

##### Shared project path (`{workflow_project_path}`)

At workflow start the engine creates **one shared directory** for the run (e.g. `VAF_Projects/<uid[:8]>/<session_id>/Patent Workflow/` - same user/chat scoping as coder projects) and injects it automatically as `project_path` for every `coding_agent` and `document_writer` step (`document_writer` currently ignores the injected `project_path` and writes into the session workspace itself). Relative new-artifact paths in `write_file` (`path`) and `move_file` (`src`/`dst`) steps are resolved against the same directory, so a bare filename like `draft.md` never resolves against the backend process cwd. Explicit absolute or `~`-anchored paths, folder aliases the filesystem tools resolve themselves (`Desktop/…`, `Documents/…`), and relative paths pointing at an existing file (in-place updates) are left untouched. All steps therefore write to the same folder - no scattered timestamp-suffixed directories. A `workflow_project_path` passed in the variables is used only when it lies below the run's own `VAF_Projects[/<uid[:8]>]` folder (the resume lane hands the folder of the run it continues back that way); any other value is replaced by a fresh folder, because the folder is bash's workspace and the place the temporary-file cleanup walks, and the variables of a temporary workflow are written by the model. When a supplied value was not used, the run's result says where the files are. `workflow_project_path` is also not allowed as a step's `output` name (`engine.ENGINE_OUTPUT_NAMES`, refused by the preflight and by `execute()` for saved templates too): a step result would overwrite the engine's value. The engine reports the folder as `WorkflowResult.project_path`, which is what the cleanup reads, inside the caller's own `VAF_Projects/<uid[:8]>` only.

The path is also available as `{workflow_project_path}` in step input templates:

```python
{"input": "Read the JSON from {workflow_project_path}/patent.json and build an HTML report.",
 "tool": "coding_agent", "output": "report"}
```

##### Built-in variables (`{date}`, `{time}`, …)

Every run seeds a fixed set of **temporal built-ins** into the variable scope, so a step template (or a model-generated workflow) can reference them without the caller declaring anything:

| Variable | Example | Notes |
|----------|---------|-------|
| `{date}`, `{today}`, `{current_date}` | `2026-06-29` | filename-safe |
| `{time}` | `14-05` | filename-safe (no `:`) |
| `{timestamp}` | `20260629_140512` | filename-safe; ideal for unique filenames |
| `{now}`, `{datetime}` | `2026-06-29 14:05` | human-readable |
| `{iso_date}` | `2026-06-29T14:05:12` | ISO 8601 |
| `{year}`, `{month}`, `{day}` | `2026` / `06` / `29` | individual parts |

A real user-supplied variable of the same name always wins (built-ins are seeded with `setdefault`). These exist because LLM-generated automation workflows routinely write filenames like `report_{date}.html`; without a value, the run used to abort.

**Unknown placeholders are non-fatal.** A simple `{var}` the engine cannot resolve (not a step output, not a built-in) is left **literally** in the text (`"{var}"`) instead of aborting the workflow, so one hallucinated placeholder can no longer fail an entire scheduled automation. Nested access to a missing object (`{step.field}`) still raises, surfaced as a per-step `Missing variable` error.

##### Delivery steps (`send_to_user`)

When a workflow should notify the user, the LAST step is `send_to_user(message,
file_path)` - channel-agnostic: the platform comes from the user's `main_messenger`
at run time (see [CONNECTIONS.md](../integrations/CONNECTIONS.md), *Channel model*),
never from the workflow definition.

**Rule:** send steps are deterministic - they deliver their arguments VERBATIM. No
LLM sits between template resolution and delivery, so a raw step output
(`{search_results}`) or an instruction ("summarize this") in `message` reaches the
user's phone as-is (live incident: a generated weather automation did exactly that).
Produce the final text in a preceding CONTENT_ONLY generation step, then send that
step's `{output}`.

**Rule:** never put `assertions` or `validate` on a delivery step - an assertion
retry re-sends the message to the user. Validation belongs on the step that
produces the content.

`file_path` is best-effort by contract (the text send decides success; the router
skips a missing file silently), and a relative `file_path` resolves against
`{workflow_project_path}` exactly like `write_file`'s `path` did, so a bare
filename written earlier in the run is found. If no messenger is configured the
step still succeeds: the tool reports the Web UI fallback honestly in its result.
In the automation lane, a confirmed in-run delivery suppresses the post-run
messenger push (no double message; see
[AUTOMATIONS.md](../platform/AUTOMATIONS.md), *Result delivery*).

##### Assertions (selective step-retry)

```python
{"input": "Write a patent valuation report for {patent_id}.",
 "tool": "research_agent",
 "output": "report",
 "assertions": [
     {"contains": "{patent_id}", "error": "Patent ID missing from report"},
     {"not_contains": "EP 3 456",  "error": "Wrong patent cited"},
 ],
 "max_assertion_retries": 2}
```

On assertion failure the engine retries **only that step** with a correction hint prepended - previous steps are not re-run.

##### Per-step output validation (opt-in, `validate: true`)

Assertions are deterministic substring checks. For content/agent steps you often want a *semantic* check: did the output actually fulfil the step's goal? Set `"validate": true` on the step and an LLM judges the output against the step's goal (its `description`/`input`). On a mismatch the step is re-run with a correction hint, up to **3** times (`workflow_step_validation_max_retries`); after that the last version is **accepted** and the workflow continues - validation never hard-fails the step, and a validator error is treated as a pass.

```python
{"input": "Write a one-page summary of {research} focused on pricing.",
 "tool": "document_agent",
 "output": "summary",
 "validate": True}
```

- **Eligible tools only:** `document_agent`, `document_writer`, `research_agent`, `coding_agent`, `browser_agent`, `librarian_agent` (a correction-retry can't change a deterministic tool's output, so `validate` is ignored elsewhere).
- **No lenient fast-path:** unlike the Main Agent's direct sub-agent validation, this judges the *content* - a step that merely reports "saved successfully" but produced the wrong/empty document is caught.
- **Auto-enable (was a confirmation gate):** if a workflow has eligible steps but **none** sets `validate`, `run_temp` now enables validation on those steps automatically and RUNS; `skip_validation: true` is the explicit opt-out. The old behavior returned a `[VALIDATION CHECK]` bounce asking the agent to re-call with flags - a live incident showed a weak model bouncing twice (retrying without the flags both times) and then doing every step manually while its correctly authored workflow never ran. Validation-on is exactly what the bounce text recommended, so the system decides it itself.
- Globally toggled via `workflow_step_validation_enabled` (default on). See [Sub-Agent IPC](SUBAGENT_IPC.md#per-step-output-validation-opt-in).

##### Variable Anchoring (automatic)

For `coding_agent`, `research_agent`, `document_writer`, and `librarian_agent` steps the engine **automatically prepends** all original workflow `variables` as `## IMMUTABLE DESIGN PILLARS` to the task text. This prevents later steps from losing track of values like `patent_id` or `genre` that were set at workflow start.

##### Living Document Pattern (for 5+ step workflows)

Instead of chaining `{prev_step_output}` (which causes drift in long workflows), write a shared file all steps read and update:

```python
steps=[
    {"input": "Read {patent_id} spec. Write findings to /tmp/{wf_id}/report.json",
     "tool": "coding_agent", "output": "step1"},
    {"input": "Read /tmp/{wf_id}/report.json, add valuation section, write it back.",
     "tool": "coding_agent", "output": "step2"},
    # Step N always reads the full, growing report.json - nothing is lost.
]
```

#### `create` - persistent workflow (admin-only)

```python
create_agent_workflow(
    action="create",
    workflow_id="daily_brief",
    name="Daily Briefing",
    description="Searches news and writes a daily brief",
    triggers=["daily brief", "morning summary"],
    steps=[...],
)
```

- Saves to `~/.vaf/workflows/{workflow_id}.py` with a `# created_by: agent` marker, through `templates.write_workflow_file`: the workflow dict is written as a Python literal (a step with `optional: true` loads) under a fixed comment header that carries no name or other text. User workflow files are read as DATA, never executed: the loader takes the `WORKFLOW = {...}` literal with `ast.literal_eval` (`_load_workflow_literal`), so the name, the description and the step texts cannot run code, and a `.py` placed there by any other means (a `write_file`, a restored backup) is data too - a file that is not a plain literal is skipped with a log line. Only the built-in templates in `vaf/workflows/workflows/` are Python the loader runs.
- Immediately reloads `WORKFLOW_TEMPLATES` - available via `execute_workflow()` and visible in the WebUI Workflows tab.
- Agent can only delete workflows it created itself (ownership enforced by first-line marker).
- Requires an **admin session** (same gate as `create_agent_tool`).

#### Other actions

| Action | Description |
|--------|-------------|
| `list` | List all agent-created persistent workflows |
| `delete` | Remove an agent-created workflow (admin-only) |

---

## System Prompt Guidance

The `workflow` module is activated in the system prompt whenever the conversation contains workflow-related keywords (`workflow`, `website`, `webseite`, `erstell`, `create`, `generate`, `build`, `automation`, etc.).

The module instructs the agent:

1. Check `[SESSION WORKSPACE]` - if a workspace exists and the user is asking to **edit/improve**, use `coding_agent`. **Do NOT start a creation workflow** that would discard the user's work.
2. If creating something new, call `execute_workflow` with the suggested (or adjusted) variables.
3. If unsure what's available, call `list_workflows` first.

---

## Dynamic Discovery

Workflows are discovered at runtime via `list_templates()`. Adding a new workflow file makes it automatically available to the router and to `list_workflows` - no code changes required.

---

## Intent Locking

After `execute_workflow` is called and a workflow begins execution, VAF applies an **Intent Lock**:

1. **Snapshot:** The original user prompt is saved to `user_intent.md` in the chat's folder below `~/.vaf/main/`.
2. **Guidance:** This "North Star" is injected into every step of the workflow.
3. **Drift Prevention:** Even if a sub-agent reports "Task Done", the main agent remembers *why* the task was started.

---

## Configuration

```json
{
  "workflows_enabled": true
}
```

- **`workflows_enabled`**: Toggle the entire workflow system. When `false`, `_try_workflow()` returns `None` immediately and the agent handles all requests with its standard tool set.

---

## Example Decisions

| User message | Workspace | Agent decision |
|--------------|-----------|---------------|
| "Erstelle eine neue Website für ein Restaurant" | none | `execute_workflow("create_website", {description: "Restaurant"})` |
| "Mach die Farben der Seite dunkler" | `/VAF_Projects/Webseite Foo` | `coding_agent(task="...", project_path="/VAF_Projects/Webseite Foo")` |
| "Kannst du den Titel ändern?" | `/VAF_Projects/Webseite Foo` | `coding_agent` - no workflow |
| "@create_website Portfolio-Seite" | any | Direct execution (explicit command, no hint) |
| "Welche Workflows gibt es?" | any | `list_workflows()` |

---

## Related Documentation

- [Skills](SKILLS.md) - Agent Skills (SKILL.md), the second routing tier sharing this router
- [Session Management](../memory/SESSION_MANAGEMENT.md) - `project_path` / `[SESSION WORKSPACE]`
- [Coder Architecture](CODER_ARCHITECTURE.md) - `coding_agent` tool internals
- [Context Management](../memory/CONTEXT_MANAGEMENT.md) - Intent Locking details
- [Sub-Agent IPC](SUBAGENT_IPC.md) - How workflows execute tasks
- [User Isolation](../security/USER_ISOLATION.md) - Per-user project directories

---

*Last updated: 2026-11-14*
