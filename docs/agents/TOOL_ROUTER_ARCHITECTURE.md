# Dynamic Tool Routing Architecture

This document details the **Dynamic Tool Router** and the three **Tool Calling 2.0** features of the Veyllo Agentic Framework (VAF). All features are **provider-agnostic** - they work with OpenAI, Anthropic, Google, local models, and OpenRouter without any provider-specific API extensions.

---

## 1. The Problem: Context Saturation

Modern agents often have access to dozens of tools (File System, Web Search, Git, Automation, Coding, etc.).

1. **Token Cost:** Defining a single tool in a JSON Schema (required for function calling) takes 150–500 tokens.
2. **Scale:** With 20+ tools, the definitions alone can consume 4,000+ tokens.
3. **Distraction:** Overloading the system prompt with irrelevant tools increases the chance of the model hallucinating tool calls or getting confused.

### The "Phantom Consumption"
Before the Router was implemented, the Agent had to reserve aggressive amounts of space for tools, often triggering "Proactive Compression" even when the conversation was short.

---

## 2. Tool Calling 2.0 - Three Provider-Agnostic Features

VAF implements all three concepts from Anthropic's "Advanced Tool Use" research, but in a **provider-agnostic** way so every backend benefits equally.

| Feature | Anthropic API variant | VAF provider-agnostic variant |
|---|---|---|
| **Tool Search** | `defer_loading: true` + tool search tool (beta) | Hybrid Router + `search_tools` tool |
| **Programmatic Tool Calling** | `code_execution` + `allowed_callers` (beta) | `python_sandbox(with_vaf_tools=True)` + `ToolBridgeServer` |
| **Tool Use Examples** | `input_examples` in tool JSON (beta) | `input_examples` embedded in description text |

---

## 3. Feature 1 - Tool Use Examples (`input_examples`)

### What it does
Every tool can optionally declare 1–3 concrete example calls. These are embedded as plain text into the tool's description so **every provider sees them** via the standard description field - no API change needed.

### How to add examples to a tool

```python
from vaf.tools.base import BaseTool

class MyTool(BaseTool):
    name = "my_tool"
    description = "Does something useful."
    input_examples = [
        {"query": "Berlin weather today"},
        {"query": "population of Tokyo", "language": "de"},
    ]
```

`BaseTool.get_description_with_examples()` renders this as:

```
Does something useful.

Examples:
  my_tool({"query": "Berlin weather today"})
  my_tool({"query": "population of Tokyo", "language": "de"})
```

### What the TOOLS property does with it

`agent.py`'s `TOOLS` property calls `get_description_with_examples()` instead of the raw `.description`. For small context windows (`n_ctx < 32000`) descriptions are truncated to 150 chars; the budget widens to 300 chars when examples are present so at least one example survives. (Note: `Config.load()` clamps `n_ctx` to at least 32768, so the small-context branch is effectively inactive on standard installs.)

### Tools that already have examples

| Tool | Examples |
|---|---|
| `python_sandbox` | basic calc, `with_vaf_tools`, `packages` |
| `webfetch` | Python docs URL, GitHub repo |
| `send_mail` | plain email, email with attachment |
| `get_contact` | `name="Max"`, `name="Anna Müller"` |
| `search_tools` | calendar, whatsapp, read file |

To add examples to any other tool, just add the `input_examples` class attribute - no other changes needed.

---

## 4. Feature 2 - Tool Search (provider-agnostic)

### Hybrid Router (`_route_tools`)

VAF already solves the "load only relevant tools" problem without any Anthropic-specific API. The `_route_tools` method runs before every main model call, inside `_select_turn_tools` (the whole per-turn selection: route, recent tools, riders, cap, safety net, pins):

**One LLM call chooses, ranked and recall-first.** The router LLM reads the request, the last three exchanges of the conversation (`_router_history`: each user message and final answer cut to 300 characters, plus the tools that exchange used; a user message keeps its END, because what a lane or a note adds is prepended) and every visible tool grouped under its `category` (`## mail`, `## whatsapp`, ...). It is asked for EVERY tool that could be needed, including the steps on the way (a contact lookup before a send, a read before an edit), the most important first, at most `router_max_tools`, because its list is the only tool set the assistant gets for the turn. The categories are a soft structure: the router takes tools from as many areas as the request needs. A hard category step first ("pick the area, then the tool") was the weakest shortlist in the one study that measured it at scale, because a missed area cannot be recovered afterwards.

**The keyword table only hints.** Its matches go into the router prompt as "Keyword hints (often wrong)" and become the answer only when the router gives none: the call raises, times out, answers nothing, or answers text with no tool name in it. Measured before, over a month of router log lines: the table forced tools into 197 of 347 turns, 52 times eight at once, on stems inside words ("report" forced the git tools, "antwort" the mail tools on a WhatsApp reply), and the router, told only to list names, picked a single tool in 164 of 272 turns. Deliberate exception: `store_credential` stays forced whatever the router answers, and first in the list, because a credential handed over in the chat must be storable in that very turn.

**It classifies the person's own words.** `chat_step` routes on `raw_user_input` (the message before the lane's enrichment) and never on the suggestion notes it prepends itself (`[WORKFLOW SUGGESTION]`, `[SKILL SUGGESTION]`). Their wording used to choose tools for the turn: a workflow note carrying `description="..."` reads as "script" to the substring heuristics below and forced `coding_agent`, `git_status` and `git_add_commit` into three of three server-setup turns in a live measurement, and one of them lost `host_bash` to the cap. The tool a note tells the agent to call (`execute_workflow`, `use_skill`) is pinned into the capped set instead, for that turn only (`_note_tools_this_turn`). The keyword checks still match inside words on purpose, for German compounds (`Monatsrechnung`); since they only hint, a false stem costs a line in the router prompt and no longer a place in the set.

```mermaid
graph TD
    A[User Input] --> B{Keyword Check}
    H[Recent conversation] --> F
    K[Tools grouped by category] --> F
    B -- "matches become hints" --> F(Router LLM Call)
    F -- "ranked answer" --> G[Router's tools, most important first]
    F -- "no usable answer" --> E[Keyword matches as the answer]
    G & E --> I[+ recent tools + riders in priority order]
    I --> J{Cap: router_max_tools, pins on top}
    J --> L[Tool set of the turn]
    L --> M[Main Model Inference]
```

**Keyword hints** (the answer only when the router gives none; `store_credential` always):

| Keywords | Hinted tools |
|---|---|
| "folder size", "disk usage", "storage" | `librarian_agent` |
| "Google Drive", "OneDrive", "cloud" | `librarian_agent` |
| "calendar", "termin", "meeting", "event", "reminder" | `list_calendar_events`, `create_calendar_event` |
| "termin ändern", "reschedule" | `update_calendar_event` |
| "termin löschen", "cancel" | `delete_calendar_event` |
| "code", "script", "bug", "fix" | `coding_agent`, `git_status`, `git_add_commit` |
| "code review", "code audit", "prüf den Code", "check my code" (deliberately not "review" or "audit" alone: they sit inside "preview" and "audit log") | `code_audit` (reads and reports; changing code stays `coding_agent`, after the person said yes) |
| "sandbox environment", "sandbox-umgebung", "dev server", "test environment", "testumgebung", "isolated environment", "in a container" (deliberately not "sandbox" alone: it names `python_sandbox` output too) | `sandbox_manage`, `sandbox_exec`, `sandbox_files` |
| "git", "commit", "push", "pull" | `git_status`, `git_add_commit`, `git_log` |
| "research", "recherche", "analyse" | `research_agent`, `web_search` |
| "mail", "inbox", "posteingang", "nachricht", "newsletter", "rechnung" | `inbox`, `find_mail`, `list_email_accounts` |
| "draft", "entwurf", "gesendet", "abgeschickt", "verschickt", "rausgegangen", "went out" | `list_drafts` (the draft wake turn says "Draft", so a woken agent can look up the chat's other drafts) |
| "search", "find", "news", "weather" | `web_search` |
| "passwort", "password", "zugangsdaten", "api key", ... (`user_secrets.CREDENTIAL_WORDS`, the one list; the observer masking reads the same words) | `store_credential` (forced always, see above) |
| "ssh", "sftp", "scp", "vps", "putty" (whole words), or an IPv4 address | `ssh` (deliberately not "server" alone: every Minecraft sentence says it) |
| "ftp", "ftps", "webspace", "web space", "filezilla" (whole words) | `ftp` |

### `search_tools` - on-demand discovery tool

In addition to the router, the model can itself call `search_tools` to discover tools it doesn't know about:

```
Model: search_tools(query="calendar appointment")
→ Returns:
    Tools matching 'calendar appointment':
      create_calendar_event: Create a new calendar event or appointment.
          create_calendar_event(title: string, start: string, [duration: integer])
      list_calendar_events:  List upcoming events from the calendar.
      update_calendar_event: Modify an existing event.
```

**Scoring:** +2 per query token matching the tool name, +1 per token matching the description. Results capped at 10. The top 3 matches additionally carry a compact call signature (required parameters first, optional ones bracketed; rendered by `format_tool_signature` in `vaf/tools/base.py`) so a discovered tool is callable without guessing parameters. If no matches, shows first 20 tools alphabetically with a "… and N more" trailer (signature-free).

**What it lists joins the turn:** `run()` advises every tool it lists (`vaf.advise_tools`, below), the up to ten matches or the browse list of up to twenty, and the chat lane adds the ones this caller may run to the turn's set. The names come from the code that renders them, never from parsing the text back, so the output format is free to change; a listed tool the caller may not run (`host_bash` for a regular account without the grant) is shown but does not join. The query echo in the header is capped and the total output self-caps under `execute_tool`'s 2000-char truncation (signature lines are dropped first). Guard: `tests/test_search_tools_signatures.py::test_search_advises_what_it_lists`.

**Result truncation and the deliverable exemption:** the dispatch funnel caps every result (`max_result_chars`, 2000 in the chat lane) to protect the model's context from unbounded output. The cut leaves out the MIDDLE (`clip_middle` in `vaf/core/tool_dispatch.py`: six tenths of the budget for the start, the rest for the end): a head-only cut threw away exactly what sits at the end of a command's output, `host_bash`'s `Exit <code>` and a build's error; the history prune (`ContextManager.process_tool_output`) and `host_bash`'s own stream caps use the same helper. A tool whose result IS the deliverable declares `result_is_deliverable = True` on its class and is returned to the model whole, promising in exchange to keep its own output bounded (`use_skill`, `read_skill`, `room_invite` - all three measured in one live incident where the cap cut a skill body mid-instruction and an invitation briefing inside a block the result text orders the model to pass on "unchanged and complete" - and `read_file`, whose windowed reads the cap reduced to blind 2,000-char cuts with the line count and the start_line continuation facts destroyed; its `_cap_result` ceiling is the bounded-output promise, pinned by `tests/test_read_file_window.py`). `read_file` also declares `failure_openers` (`Access denied:`, `Invalid path`, `Error:`, `Error reading `): the loops that book a call as done (the workflow engine's step outcome, the coding loop, both through `tool_call_failed`) count a read as failed only when its answer opens with one of those or with the funnel's own (`FUNNEL_FAILURE_OPENERS`: `Tool Error:`, `Security Error:`, the confirmation gate's `[ERROR] Tool '` and `[CANCELLED] Tool '`), so a file that starts with "Failed" is still a read. The event stream stays capped independently (`event_result`), so observation never inherits the exemption.

The declaration travels the WHOLE path, not just the funnel - exempting only the funnel was measured insufficient (the seamless-compression stage became the new cut at 1500 chars, and the whole-content error belts painted the now-visible briefing vocabulary as a failure). Three further consumers ask the same resolver (`Agent._tool_is_deliverable`): `ContextManager.process_tool_output` never prunes a deliverable before it enters history, `tool_result_is_error(..., content_carrying=True)` judges it by the position-anchored belts only (step chip, timeline status), and `summarize_tool_turn(content_tools=...)` does the same for later turns' summaries. Guards: `tests/test_deliverable_results.py`, `tests/test_tool_result_error_detector.py`.

**Always available:** `search_tools` (and `list_tools`) are part of every tool set the chat turn narrows: the router's own set (pinned through the cap, below), the discovery-only fallback (router found no tools), CORE_TOOLS (tight context), the internal-step subset and the context-pressure subset of the local server lane (Section 7), so the model always has a discovery path. An agent with an allowed set (`set_allowed_tools`) is the deliberate exception: the set is the turn's whole tool set and nothing is added to it, discovery included. The Front Office allow-list on a contact's turn is that case (see [FRONT_OFFICE.md](FRONT_OFFICE.md#tool-restriction)). Guard: `tests/test_tool_router_cap_and_fallbacks.py`.

**Tool cap (`router_max_tools`):** After the router selects tools and the riders are added, the list is capped at `router_max_tools` (default: **12**). The cap counts the tools chosen for the turn and the riders. `list_tools` and `search_tools` are **always kept and come on top of it** (with the default, at most 14 tools), and so do a thinking run's exit tools (`_apply_tool_cap`). A pinned tool is the way out of a narrowed set, not a choice about the turn, so it takes no place from the turn's tools: counted against the cap, the two discovery tools left ten places, a one-tool weather turn already filled all twelve, and a turn whose router picked twelve tools lost the two that sort last (`send_mail`, `web_search`). The tool a suggestion note names (`execute_workflow`, `use_skill`) is added after the cap as well, and what a call's answer advises during the turn (what `search_tools` lists, the tool a refusal points at) joins the set on top. The cap prevents context pollution when many tools are registered. Guard: `tests/test_tool_router_cap_and_fallbacks.py`.

**What the cap cuts first (`_task_tools_first`):** the tools the router chose for THIS task come first, in the router's ranking, then the tools of the recent turns, then the riders that are added on every turn, in the priority order of `_TURN_RIDERS`: `update_working_memory`, `ask_user`, `memory_search`, `memory_save`, `memory_update`, `update_intent`, `set_timer`, `update_user_identity`, then `analyze_image` (only when a vision backend exists: `vision_available()`), the send tool of every connected messenger, and `user_phone` while a Veyllo App of the account is connected (a task for the phone is asked in the words of any task, "add it to my calendar", which the router cannot tell from the task itself; the system prompt names the phone's reported capabilities in a `phone:` line). The cap therefore cuts the router's last picks and the least needed riders, never by name. Sorted by name, the task's tools were cut by their first letter (a research turn lost `web_search` because "w" sorts last), and `update_working_memory`, the tool that stores the plan the plan gate asks for before any write tool, was the first rider cut: missing in 7 of 20 measured turns, 5 of them turns that needed a write tool. `ask_user` rides along because a question with options comes up in the middle of a task, when the router has picked tools for the task and never for asking; `analyze_image` for the same reason, for a screenshot or a rendered page looked at along the way (measured in a long build session: 162 of 168 file reads were images).

**`host_process` is not a rider, and that is measured.** `host_bash(background=true)` points the agent at `host_process` for the running command's log, input and stop, and the router picks the task before that need exists. In three live turns of "set up a local test server and test it", the router offered `host_process` once; the agent reached it all three times anyway, twice through `search_tools` and once by calling it directly. Riding along on every turn would cost a slot the task tools need; revisit if a turn is measured to fail on it.

**Measuring the router (`scripts/router_eval.py`).** Twenty fixed cases run through `_select_turn_tools` with the configured provider: ten single messages in a fresh chat (set A) and ten follow-ups whose earlier turn is in the history (set B), synthetic people and addresses throughout. Only the router's own LLM call is made; no tool runs. A case passes when every group of expected tools has one member in the final set; the script also reports whether the router LLM alone (without the keyword table) would have passed, whether `update_working_memory` is in the set, and which task tools came in beyond the expectation. Measured with the change to the ranked, conversation-aware router: pass 20/20 before and after; the router alone 19/20 before (a mail reply to "Bob wrote yesterday ..." went to WhatsApp and only the keyword "antwort" rescued it) and 20/20 after; `update_working_memory` offered in 13/20 before and 20/20 after; extra task tools 23 before, 12 of them off-topic (the git tools for "report", the mail send tools on Telegram, WhatsApp and room turns), and 14 after, each a step of the task (a contact lookup, a listing before a create). The cases pass on a capable router model; a weaker one is exactly what the script is there to compare.

```json
// ~/.vaf/config.json
{ "router_max_tools": 12 }
```

Suggested range: 1–100 (the value is not clamped). Raise it if agents report missing tools; lower it to reduce token overhead.

**Reasoning model compatibility:** When the router uses a reasoning model (DeepSeek Reasoner, R1) the tool selection often lands inside `<think>…</think>` blocks rather than in the response content. The parser strips think-tags first, then falls back to scanning the full raw response (including reasoning) for tool name substrings, so routing works correctly regardless of model type.

### Hidden from the model: `visible_tools()`

Scoping (`_active_tools`) is what the router chose for this turn. Hiding (`_excluded_tools`)
is a harder thing: a tool the model must not be offered at all, whatever the router says,
the way the editor-write tools are hidden while no editor document is open. The one answer
to "may the model see this tool" is `Agent.visible_tools()`, the registry minus the hidden
set and, while the agent has an allowed set (`set_allowed_tools`), inside that set. Every
model-facing surface reads it: the schema (`TOOLS`, which passes every name of the turn's
scope through it, so no pin, rider or narrowed subset can carry a tool past it), `list_tools`,
`search_tools` (both handed the agent by the dispatcher), the router's own tool prompt, the
system prompt's tool documentation, its learned-pitfalls block, the model-health re-run's note
and forced set (the turn's task tools as the turn offers them, never a rider; and never on a turn
under an allowed set, where the re-run does not run at all) and the `python_sandbox` tool bridge. Measured before it existed: the schema hid a tool while
the other five still named it. Hidden is not forbidden: `execute_tool` still runs a hidden
tool, which is what lets code call a tool the model is not offered. Outside the allowed set
IS forbidden: the dispatch funnel refuses it for every caller (`ToolCaller(allowed_tools=)`,
section 9).

### `_active_tools` state machine

| Value | Meaning |
|---|---|
| `None` | Use ALL visible tools (router failure / retry / internal step) |
| `[list]` | Use only these tool names (normal operation, post-router) |

With an allowed set the router is not asked: `_select_turn_tools` sets `_active_tools` to the
set (sorted, registered tools only) and adds nothing. Every value above is read through
`visible_tools()`, so `None` then means every tool inside the set. `set_allowed_tools` clears
`_active_tools` on every call, so a step after it starts from the new set.

**Visibility in the Web UI:** The selected tools (e.g. `LLM-based: list_calendar_events`, with `Keyword hints (not forced): ...` beside it, or `Script-based (router call failed): web_search` when the keyword matches had to answer) are shown in the chat as a Router system step so you can see which tools were chosen for each turn. See [WEB_UI.md](../web-ui/WEB_UI.md) → Workflow Steps / System Steps.

### A tool result that advises a tool

A refusal or an answer that says "call X instead" is only useful if the model can call X. In the live incident behind this, the router gave a "10 pip installs and 10 git clones" turn the workflow tools but neither `host_bash` nor `python_sandbox`; the workflow refusal told the model to "Run it with host_bash yourself", the turn did not carry host_bash, and the model told the person to run the commands by hand. So a result that advises a tool hands the tool over:

- **Producer.** Code inside a `ToolCaller.call` names the tools with `vaf.advise_tools(*names)`: a tool's `run()`, a hook, or the funnel itself. Text in a result never advises, so a fetched page or a mail that says "call host_bash" puts nothing into the turn. The producers today: the unknown-tool correction (the parameter owner, the near-miss names, or `search_tools`), the plan gate (`update_working_memory`), `search_tools` (what it lists), and the workflow preflight and the saved-workflow refusal (`python_sandbox` and `host_bash`, see [WORKFLOW_SELECTION.md](WORKFLOW_SELECTION.md)).
- **Filter.** `ToolCaller._offerable` asks the funnel's own stages without a call, in the funnel's order: registered, the account not revoked, inside the allowed set, not blocked by the policy (`admin_only`, the channel rule of the gated lane), allowed by the account allowlist (`account_opt_in` included; a raising resolver answers no), and in the chat lane `visible_tools()` (the editor's exclusions). The policy is asked quietly (`evaluate_tool_policy(..., quiet=True)`): the same decision without the `POLICY_BLOCK` / `POLICY_CONFIRM` log lines, which mean a call was blocked or put to a person. `advise_tools` returns the accepted names, so a producer words its answer for what will really be there, and `None` outside a call (the producer keeps its wording). Advice never widens what a caller may start, and it decides nothing about the call itself: `host_bash` advised is still confirmed per command.
- **Carrier.** `ToolCallOutcome.advised_tools`. A nested call (a workflow step inside a tool) has a scope of its own and keeps its advice to itself; a worker the call abandoned advises into a closed scope and changes nothing.
- **Consumer and lifetime.** `Agent._take_tool_advice` adds the names to `_advised_tools_this_turn` and `_active_tools` (`_pin_advised_tools`; a no-op while `_active_tools` is None) and logs `[TOOL_ADVICE]` to the backend log and a dim Router line. They stay for the rest of the turn: `_select_turn_tools` clears the advice when the next turn is routed. A tool the model actually used stays two more turns through the router's recency (`_record_tool_used`), an advised tool it did not use is not carried. Under an allowed set nothing changes: the set already is the turn's whole tool set, and a name outside it is refused by the filter.
- **Both backends, and the count.** `TOOLS` (local and plain API) and the resident array with `tool_choice.allowed_tools` (`_tools_and_choice`) both read `_active_tools` per request, so the next request of the same turn carries the schema; `_counted_tool_schemas` follows `_tools_and_choice`, so the loop-top count includes it. Nothing is appended to the history (Rule 4.1): only the next request's tool set changes.
- **Narrowings.** The internal-step subset and the context-pressure subset of the local server lane put the advised tools back (`_pin_advised_tools` right after `_ensure_thinking_exit_tools`), because the turn was told to use them.

NAMED BOUNDARIES: only an outcome of `ToolCaller.call` carries advice; the chat loop's own strings outside the funnel (loop protection, malformed arguments) name no tool the turn does not pin already. The suggestion-note pins (`_note_tools_this_turn`) stay as they are: a note is not a tool result. The confirmation gate and an authorizer's verdict are not predicted. The workflow engine, the coder and the librarian read `.result` and ignore the field, because their answers go to a planner, not to the model of this turn. Guard: `tests/test_tool_advice.py`.

---

## 5. Feature 3 - Programmatic Tool Calling (`with_vaf_tools=True`)

### Concept

The model calls one tool (`python_sandbox`) with a code block that internally calls multiple other VAF tools. Only the **final `print()` output** of the script returns to the model context. Intermediate tool results are consumed entirely inside the running script - they never become chat messages.

This matches Anthropic's "Programmatic Tool Calling" semantics and works with **every backend**.

### Usage

```python
python_sandbox(
    code="""
import vaf_tools

# Call any VAF tool - results stay inside the script
weather = vaf_tools.call("web_search", {"query": "Berlin weather"})
contact = vaf_tools.call("get_contact", {"name": "Max"})

# Only this line reaches the model context
print(f"Weather: {weather[:200]}\nContact: {contact}")
""",
    with_vaf_tools=True,
)
```

To see all callable tools from inside the script:
```python
import vaf_tools
print(vaf_tools.available())
```

### Architecture

```
Host (VAF process)                          Docker sandbox
──────────────────────────────────────────  ──────────────────────────────
ToolBridgeServer (random port, daemon)  ←── vaf_tools.call("web_search", …)
  token check (per-execution secret)         HTTP POST /call  (JSON)
  → agent.execute_tool("web_search", …)      ← JSON {"result": "..."}
  → return str result                        script continues with result
                                             …
                                             print("final answer")  → model
```

**Files:**
- `vaf/core/tool_bridge.py` - `ToolBridgeServer` + `_BridgeHandler` + stub source
- `vaf/tools/python_sandbox.py` - `with_vaf_tools` parameter + `_run_with_bridge()`

### Security

| Property | Detail |
|---|---|
| Token | `secrets.token_hex(16)` per execution - rejected on mismatch (HTTP 403) |
| Binding | `0.0.0.0` on host, random free port - not exposed beyond local network |
| Trust gates | All calls go through `agent.execute_tool()` - full VAF gate pipeline applies |
| Whose call | The server runs in a copy of the caller's context, so a call belongs to the chat, the account and the background run that started the script |
| Cleanup | `bridge.stop()` in `finally` block - no port leak even on crash |

### Host gateway resolution

| OS | Bridge address |
|---|---|
| All | `host.docker.internal` (built in on Docker Desktop / Colima on Mac/Win; `extra_hosts: host-gateway` injection on Linux via `docker-compose.memory.yml`) |

---

## 6. Context Consumption Analysis

### Without Router (legacy)
User: "What is the weather?"
- All 25+ tools in context → **~3,500–6,000 tokens**

### With Hybrid Router (current)
User: "What is the weather?"
1. Heuristic matches "weather" → forces `web_search`
2. Router LLM confirms `web_search`
3. Only `web_search` schema sent → **~200 tokens**

**Result:** >90% reduction in system prompt overhead.

---

## 7. Fallback Mechanisms

A failed router call never loads ALL tools. The keyword matches answer in its place; with none, the model gets the discovery path, finds the rest through `search_tools`, and what `search_tools` lists is advised, so a found tool is callable at the next step.

Every row below is capped by the agent's allowed set when it has one: the schema passes every name through `visible_tools()`, so "ALL tools" means every tool inside the set, and a subset that names a tool outside it (`memory_search`, `coding_agent`) offers only what the set allows.

| Situation | Behaviour |
|---|---|
| Router LLM call raises (provider error, local server unreachable) | The keyword matches are the answer (`Script-based (router call failed)`), handled as a normal turn; with no match the result is empty and the safety net applies. |
| Router LLM call times out (API backend only, 15 s) | The keyword matches plus `list_tools` and `search_tools`; the recent tools and the riders are added as on a normal turn. |
| Router answers nothing, or text with no tool name in it | The keyword matches when there are any, handled as a normal turn; otherwise empty, and the safety net applies. |
| Safety net: router result empty, context OK | Discovery-only: `list_tools`, `search_tools`, plus the tools used in the last two turns of this chat (`_get_recent_tools`; a chat switch or a fresh conversation drops them, `Agent._reset_chat_state`). No riders. |
| Safety net: router result empty, context tight (>75% at a context of 20k tokens or less, >85% above) | CORE_TOOLS subset (below). |
| Main model retry, internal step | `_active_tools = None` → ALL tools. Context >80% (20k or less) / >90%: the internal subset (`web_search`, `memory_search`, `list_tools`, `search_tools`, `update_intent`, `read_file`, `list_files`). |
| Context pressure in the local server lane (still over its limit after compression, with ALL or more than 15 tools active) | The context-pressure subset: `web_search`, `memory_search`, `memory_save`, `list_tools`, `search_tools`, `update_intent`, `read_file`, `list_files`, `librarian_agent`, `coding_agent`. |

In a thinking run, `thinking_done` and `ask_user` are pinned after every one of these narrowings (`_ensure_thinking_exit_tools`); a tool advised earlier in the turn is put back after the two mid-turn ones (`_pin_advised_tools`). Guard for the failed-call and context-pressure rows: `tests/test_tool_router_cap_and_fallbacks.py`.

**CORE_TOOLS** (used when context is tight and router returns nothing):
`web_search`, `memory_search`, `memory_save`, `list_tools`, `search_tools`,
`update_intent`, `update_working_memory`, `read_file`, `list_files`,
`coding_agent`, `librarian_agent`, `research_agent`

---

## 8. Tool-use debug log (user-scope isolation)

When **Debug Logs** are enabled (on by default; disable via `debug_logs_enabled: false` in `~/.vaf/config.json`), each tool call ATTEMPT is written to `logs/tool_use_YYYY-MM-DD.log` with:

- `tool` - tool name
- `session_id` - current session ID
- `user_scope_id` - user-scope UUID used for RAG/memory isolation (may be empty on local/single-user)
- `args_preview` - sanitized arguments, truncated to 200 chars (heavy fields such as `write_file.content` or `bash.command` appear as length + digest + a bounded excerpt, the same treatment the event stream gets)

Use this to verify which user scope UUID is used for each tool call when debugging local vs multi-user or isolation issues. Log files are dated and cleaned by the garbage collector like other app logs.

Two properties are deliberate:

- **Attempts, not executions.** The line is written by `ToolCaller._audit_log` as the first step of the funnel, before the policy check - so a call refused by the allowed set, the tool policy, the account allowlist, an embedder's authorizer or a cancelled confirmation gate still leaves a line. For a file whose purpose is tenant isolation, the rejected cross-tenant attempt is the most valuable entry it can hold. (The event stream behaves the opposite way on purpose: a blocked call emits nothing, so no consumer reports it as run.)
- **Every lane that uses the funnel.** Chat, the workflow engine, the librarian, the training runner, and any tool an embedder registered through `add_tool()`. The coder's inner tools too (`_coder_funnel`), except the two calls it answers inline (`web_fetch`, `web_deep_search`), which run no tool object. `multi_tool_use.parallel` returns before the funnel, so its inner tool calls are logged individually and the wrapper itself is not.

---

## 9. Declarative Tool Contract

VAF tools declare a centralized contract directly on the class. All fields have safe defaults so they're opt-in, but every tool should set them explicitly for clarity.

### Fields

| Field | Type | Default | Description |
|---|---|---|---|
| `permission_level` | `"read"` \| `"write"` \| `"dangerous"` \| `"system"` | `"read"` | Access level. `dangerous` → confirmation gate. `system` → skips the legacy confirmation gate entirely (for internal/agent tools where prompting would be disruptive). For the **main agent**, `write`/`dangerous` (except `python_sandbox`) also require a plan in working memory before running - see the plan gate in [CONTEXT_MANAGEMENT.md](../memory/CONTEXT_MANAGEMENT.md). |
| `side_effect_class` | `"none"` \| `"reversible"` \| `"irreversible"` | `"none"` | Impact of the tool. Added to the confirmation message when `dangerous`. |
| `admin_only` | `bool` | `False` | When `True`, the tool is **hard-blocked** for non-admin users in the shared dispatch pipeline (`vaf/core/tool_dispatch.py`) and in the coder's own dispatch (`_coder_dispatch_refusal` in `vaf/tools/coder.py`), so it applies to every caller and not only to chat. The check uses the caller's role and scope; in a chat turn those are `_current_user_role` and `_current_user_scope_id`, set on the agent before each turn. This is a role-based check - distinct from `channel_restrictions` which is source-based. |
| `channel_restrictions` | `tuple[str, ...]` | `()` | Sources where the tool is blocked. Write `("channel",)` to block it on every chat channel: the sentinel matches whatever source `is_channel_session` recognises, and that answer comes from the channel registry (`vaf/core/channels.py`), so a channel added there is blocked from its first day. A single channel's name (`"telegram"`) blocks that channel alone; listing every channel by name fails open for the next one, which is why `tests/test_channel_registry_sync.py` refuses a tool that does. |
| `category` | `str` | `"general"` | Which bundle the tool appears under in human-facing tool lists. Presentation only - no policy stage reads it. The in-tree vocabulary is `TOOL_CATEGORIES` in `vaf/core/tool_contract.py` and is pinned by `tests/test_tool_category_registry_sync.py`; at runtime the field is open, so an unknown value (a third-party tool, an MCP server) is kept and rendered as its own bundle. Read it via `tool_category(name, tool)` - never with a hand-rolled `getattr`, which is how six surfaces came to answer the same question separately. The `custom` / `custom_*` namespace is reserved: `load_custom_tool_class()` moves the declared bundle of a user-uploaded tool into it (`"github"` becomes `"custom_github"`), at that boundary and nowhere else, so no surface has to know the rule and none can forget it. |
| `agent_request` | `"allow"` \| `"refuse_work"` \| `"refuse_standing"` \| `"refuse_person"` \| `"hold"` | `"allow"` | How the tool answers a turn another agent asked for (a request of the Veyllo App's agent, `vaf/core/agent_origin.py`): refused and hidden there with the reason, or (`"hold"`) parked for the user's approval where `outbound_hold` has a lane for it. A `"refuse_work"` or `"refuse_standing"` tool that declares `agent_request_confirm_kind` is not refused and stays offered: its call is parked for the user's confirmation card on the phone that asked. A value outside the five refuses. A tool whose answer depends on its arguments overrides `agent_request_for(args)` (`mcp_call`, `cloud_storage` by its action); that answer may also be `"refuse_write"`, for a call that writes files. A `file_access = "write"` tool is refused there whatever its arguments, unless it declares `"hold"` and `outbound_hold` parks the call. `tests/test_app_link_agent_ask.py` makes every non-read tool of the categories that start or steer later work, and every sub-agent spawner, declare it or name its reason. |
| `agent_request_confirm_kind` | `""` \| `"coder"` \| `"automation"` \| `"workflow"` \| `"skill"` \| `"identity"` | `""` | For a `"refuse_work"` or `"refuse_standing"` tool: the kind of the confirmation card the user answers on the phone that asked (`vaf/core/app_link/confirmations.py`). In a request of the Veyllo App's agent such a call is parked, not run and not refused, the turn ends, and only the user's Yes on the card runs exactly that call once (`agent_origin.agent_request_decision`, `confirmed_call_scope`). `""` keeps the refusal, and so does any value outside the list (normalised to `""` in `ToolContract`), so a typo never opens a tool. Ignored for every other `agent_request` value. `tests/test_app_link_confirm.py` pins the set of tools that declare it. |
| `agent_request_confirm_whole_args` | `tuple[str, ...]` | `()` | The arguments that card shows whole in its top block, because their tail is their meaning (a target path, a host, an address, an id); every other argument's first line is cut at 80 there and continued below (`agent_origin.card_lines(whole=)`, read on the instance by `confirm_what`). Anything but a tuple or list of names counts as none. Not part of `ToolContract`: it changes how a card lays out a call, never what runs or who may run it. `tests/test_app_link_confirm.py` makes every carded tool declare it in its own class. |
| `identity_kwargs` | `tuple[str, ...]` | `()` | Which parts of the CALLER's identity the dispatcher assigns into `run()` before dispatch. Valid keys: `user_scope_id`, `username`, `user_role`, `request_origin` (who wrote the turn's request when that was another agent, else None: a tool that stores what the turn says marks it with this), and `session_id` (WHICH CHAT the call belongs to, None in a lane with no chat, for a tool whose answer depends on the conversation: `list_drafts`, `analyze_image`, `learn_attached_knowledge`). Declare exactly what the tool consumes - a tool that declares nothing receives nothing: an identity key the model wrote is removed unless the tool declares it (then it is assigned) or lists it in its own `parameters`, also inside `allOf`/`anyOf`/`oneOf` (then it is the tool's own argument and stays the model's). This is what makes identity work for a tool registered through `Agent.add_tool()` and not only for built-ins; before it, the dispatcher matched on hardcoded tool NAMES. Values are **assigned, never defaulted** - the arguments start out as whatever the model produced. Declaring says who is calling; confining file access to them is `vaf.tools.filesystem.user_jail` (see [USER_ISOLATION.md](../security/USER_ISOLATION.md)). |

### Evaluation order

Two things happen on a tool call, and they belong to different owners. The **shared
pipeline** (`ToolCaller` in `vaf/core/tool_dispatch.py`) is what the chat turn gets, and what
an embedder holding nothing but a tool registry gets. The **chat lane** adds turn-specific
stages on top, and it adds them as hooks at the points below rather than by keeping a
dispatcher of its own - a second dispatcher is how identity assignment came to exist in five
places and be correct in one.

**The workflow engine IS on this pipeline for non-spawn steps.** It builds ONE
`ToolCaller` per run, carrying this lane's differences as arguments (`timeout_for` = the
workflow step floor over each tool's own budget, the declared self-supervised tools minus `browser_agent`, its own `stop_check`,
`max_result_chars=None` because step outputs are chained, `gate_enabled=False`). A
non-spawn workflow step therefore gets the `admin_only` block, the channel check, the
account allowlist, the embedder's authorizer, argument repair and declared identity -
the same answers as a chat turn. What stays off, each deliberately: the confirmation
gate (deliberate: a workflow runs unattended and a dialog would stall it, so gated tools
such as `host_bash` run in a workflow step without being asked; a `run_temp` or `create`
workflow the model builds itself is refused before it runs when a step names `host_bash`, and
the refusal points the model at calling host_bash directly in chat, where every command is
confirmed, when the caller may use host_bash at all, and hands it over (`advise_tools`);
otherwise it says host_bash is not available (`_preflight_steps` in
`vaf/tools/agent_workflow_builder.py`); with the gate off, an authorizer's `ask()`
degrades to no opinion here, only `deny()` binds), `tool_start`/`tool_end` events (the lane reports
through its own step callback protocol), and result truncation (`None`). What stays off
by BRANCH: spawn-mode sub-agent steps (`wait_for_subagents=True`, e.g. every heavy step
in a run_temp workflow) call `tool.run()` directly - spawn plus IPC wait is not a tool
run. The account allowlist is asked there too, before the child process starts, with the
funnel's own question (`account_refusal`); the declarative policy and the embedder's
authorizer are not. `VAF_ALLOWED_TOOLS` constrains the inner tools of the coder's child
only. And the rollback modes (`workflow_identity_injection` = `legacy`/`off`) restore
the ENTIRE pre-funnel lane for the runs of the machine owner and of administrators:
name-list identity and absence of per-step policy alike - for them the funnel is not even
constructed. Any other account's steps go through it in every mode
(`WorkflowEngine._declared`). Guard: `tests/test_workflow_steps_take_the_policy_funnel.py`.

**Saved workflow templates additionally pass a START gate.** `WorkflowEngine.execute()`
checks the per-user workflow list (`permissions["workflows"]`) ONCE, at the point every
lane converges - all seven construction sites, both resume lanes included, so a
revocation between pause and resume bites. Runs without a template id (run_temp,
automation inline steps) are governed by the TOOL permission of the lane that builds
them, not by an id they do not have. The list is resolved through
`set_workflow_allowlist_resolver` (registered by the harness in `vaf/main.py`, next to
the tool resolver; same semantics: absent or empty stored list = unrestricted,
`"!none"` = nothing, admins never restricted, a raising registered resolver refuses, and the
harness resolver raises while its auth DB cannot be asked). Guard:
`tests/test_workflow_start_gate.py`.

**The shared pipeline, in order:**

0. **Arguments that are not a JSON object are refused.** `execute` also takes the arguments as the JSON text the model sent; text that is not an object (a string value left unquoted, a bare list) is answered with `Tool Error: the arguments of this '<tool>' call are not valid JSON (...), so nothing was run` right after the audit line, before any other stage, and the tool never runs. `decode_arguments` in `vaf/core/tool_dispatch.py` is the one decoder, and the chat loop, the librarian and the coder all use it: each used to fall back to `{}`, so a tool whose parameters are all optional ran as a no-op and reported success (live incident: `update_working_memory` answered "Working Memory updated." while the plan it carried was dropped). A list of (name, value) pairs is first read as the dict it makes (`arguments_as_dict`, the reading the argument masking uses too), so the audit line, the authorizer, the gate and the events see the same named arguments as the tool; a value that makes no dict gets the same refusal. The prefix is `Tool Error:` and not `Error:` on purpose: the chat loop answers a result starting with "error" with "do not retry", and this is the one failure a retry fixes. Arguments nested deeper than 100 levels (`MAX_ARGUMENT_DEPTH`, counting containers with the arguments object as level 1), as text, as a dict handed over already decoded or as a list of pairs (the sandbox tool bridge forwards one from model-written code), are refused the same way with `Tool Error: the arguments of this '<tool>' call are nested deeper than 100 levels, so nothing was run`; that includes text too deep to decode at all, where `json.loads` raises `RecursionError` instead of a `ValueError`. The reason is that the stages on the way to the tool walk the arguments recursively (`make_json_serializable` when the request is built, `mask_secret_args` at the gate, the previews): a value about 1000 levels deep used to raise out of `ToolCaller.execute`, end the librarian's run, end the coder's run at its doom-loop signature and come back from the chat loop as "maximum recursion depth exceeded". The schema repair (step 5, `repair_tool_input`) can parse a string field into a list thousands of levels deep, so `_dispatch` measures the repaired arguments again and answers with the same refusal; that one comes after `tool_start`, like a schema error, and counts as dispatched. The deepest built-in schema allows 5 levels. The walk is `nesting_depth` in `vaf/core/nesting.py`: iterative, it stops at 101 and costs a shared sub-object once per depth rather than once per path, and the app link protocol shares it. Guard: `tests/test_tool_arguments_decode.py`, `tests/test_nesting_depth.py`.
0a. **The caller's allowed set** - when the caller carries one (`ToolCaller(allowed_tools=)`; the chat lane hands over the agent's `set_allowed_tools` set), a name outside it is refused with `Security Error: ...` right after the audit line and the revocation check, before every stage below and with no exemption: an admin or a caller with no scope is refused like anyone else, because the set exists for an agent that answers a third party under its owner's identity. Registered or not, the name gets the refusal and never the unknown-tool hint, and nothing is emitted. Guard: `tests/test_allowed_tool_set.py`.
1. **`admin_only` check** - if `admin_only == True` and the caller is not an admin, the tool is hard-blocked and **nothing is emitted**: no `tool_start`, no `tool_end`. A consumer must never see a blocked tool reported as having run. `is_admin` comes from the caller's role and scope through the shared `is_admin_identity` rule.
2. **Channel check** - if the session source is in `channel_restrictions`, the tool is rejected immediately (regardless of user role) - **unless** `channel_tools_unrestricted` is set (default on), which grants messaging-channel sessions the same tools as the main agent (channel restrictions **and** the per-call confirmation gate are lifted; the `admin_only` check above still applies). **Except a tool that needs a person:** a `dangerous` tool with `"channel"` in its `channel_restrictions` (`host_bash`, `python_exec`) is refused on a channel BEFORE that lift, in the lane that would ask a person (`ToolCaller` with its gate on; `evaluate_tool_policy(..., gated_lane=...)`, section 1a), because the lift also takes the confirmation away and no channel can show one. Measured before the rule: `python_exec` ran from Telegram for anyone with a stored "always". The unattended lanes (the coder, workflow steps) are not refused by it. Like every hard block it emits nothing. Guard: `tests/test_dispatch_channel_context.py`, `tests/test_channel_session_resolution.py`. **On the account holder's own device** (a channel whose registry row sets `holder_device`, the Veyllo App; `is_holder_device_session` reads source and session id from the registry) a tool kept off chats by the `"channel"` sentinel is neither refused nor lifted: when the caller says the holder is present (`ToolCaller(holder_present=True)`: a turn the person started, or their app agent's request) it needs a confirmation on EVERY call (section 1h, before 1a and the lift; `ToolPolicyDecision.ask_each_call`), which the gate treats like an authorizer's `ask()`: standing answers ignored, only "once" and "cancel" offered. A tool that names the channel in its restrictions is refused there in that lane whatever the lift says (an explicit exclusion is never weaker than the sentinel), an authorizer's `allow()` does not take the confirmation away, `admin_only` still comes first, and a wake turn (no holder present) and the unattended lanes keep the rules above. On any other chat the flag changes nothing. Guard: `tests/test_tool_contract.py`, `tests/test_app_link_tool_confirm.py`.
2a. **The account allowlist** - which tools this ACCOUNT may use, answered by the process-wide resolver the application registered with `set_account_allowlist_resolver` (the harness registers its auth-DB resolver, `vaf/auth/permissions.py`, at `vaf/main.py` import). Scopeless callers and admins are exempt and never reach the resolver; nothing registered means unrestricted; a RAISING registered resolver refuses (fail-closed, the authorizer's polarity - the harness resolver raises while its auth DB cannot be asked, and the refusal says the permission could not be read just now). A blocked tool ends with `Security Error: ...` and **emits nothing**. Sits after the hard blocks and BEFORE the authorizer, so an account-level ban cannot be lifted by an `allow()`. A tool that declares `account_opt_in = True` is allowed for a regular account only when its list NAMES it; "no list" (unrestricted) does not include it (`host_bash`, `python_exec`, `ssh`, `ftp`). The rule itself is `allowlist_permits`, which the coder also asks with the answer it carries across its process boundary as data (`caller_allowlist` reads that answer in the child and the resolver elsewhere). A tool that reaches ANOTHER tool on the caller's behalf asks `caller_allows_tool` for that tool's name: `mcp_call` does, for the `mcp_<server>_<tool>` a call reaches. Guard: `tests/test_tool_account_allowlist.py`, wiring: `tests/test_account_allowlist_wiring.py`.

    **The same answer, before the click.** Enforcing only at dispatch meant a restricted account was still *offered* what it could not run: the `/` suggestion list and the sub-agent hotbar are built from the `tools_list` the web server pushes, and that list was the full registry (custom-tool visibility was filtered, the account allowlist was not). The read side is `account_allows_tool(name, scope, role)` in `vaf/core/tool_dispatch.py` - exported on the facade, because the EXEMPTIONS are part of the answer and a surface that rebuilt the check from the resolver alone would strip an admin's own tools. The one sender of `tools_list` in `vaf/harness/web_server.py` (`_send_tools_list`, for `get_tools`, the broadcast after a change and the push on connect) filters through it and fails CLOSED: a resolver that raises gives an empty list, never a wider menu, and the list is sent again once the store may be asked again. Guard: `tests/test_tool_list_respects_account.py`.
2b. **The application's authorizer** - if the embedder attached one with `set_tool_authorizer`, it is consulted here: after the hard blocks and the account allowlist, so an `allow()` cannot reach a tool policy already refused, and before the gate, so a `deny()` answers at once instead of parking a refused call on a dialog. `deny()` ends the call with `Security Error: ...` and emits nothing at all. `ask()` and `allow()` both reach into step 3 and are described there. See [EMBEDDING.md](../EMBEDDING.md).
3. **Confirmation gate** - if `permission_level == "dangerous"`, the caller is asked (once / this chat / always / cancel). "Once" runs this call and remembers nothing (a tool that re-checks on its own, `python_exec`, hears about it through `accepts_call_confirmation` / the assigned `_call_confirmed`, and a tool that also has its own `ask_reason` gets the question it was asked about as the assigned `_call_question`, which `BaseTool.changed_since_asked` compares with the question the call would raise now); "this chat" keeps the tool allowed for this person in this chat, in memory (`vaf/core/trust.py`, keyed on scope and session); "always" persists the tool policy and trusts the directory, per person (the directory only for a tool whose effect is in one: `trusted_dir_grants = False` skips both the trusted-directory silence and the directory write, and the event says `always_trusts_folder: false`). A tool's own `ask_reason` for a call makes it a forced question like an authorizer's `ask()`: standing answers are ignored, and only "once" and "cancel" are offered (`offer_standing: false`); any other answer counts as `allow_once`. `side_effect_class == "irreversible"` adds a warning line. `permission_level == "system"` bypasses the gate entirely. A standing grant (`policy == "allow"`, or a trusted directory) runs the tool **silently** - no gate event at all; a chat grant runs it with a `gate_bypassed` event (`why="chat_grant"`). Both halves of that sentence are conditional on there being no authorizer: `req.ask()` gates a tool of ANY permission level and ignores standing grants, while `req.allow()` skips the gate for a `dangerous` tool without writing anything durable, except a call the policy opens only behind a confirmation (`ask_each_call`, the Veyllo App's card), which is asked anyway. When nobody can be asked (`interactive=False`: headless, and an embedder's `ToolCaller` by default) the call is refused with the `requires confirmation` string rather than blocking on a person who is not there. That string quotes an authorizer's reason, but not a tool's own `ask_reason`: the question is the person's and may name what the model must not read (the `ftp` tool's first connection shows the address stored credentials resolve to), so the model reads `OWN_QUESTION_FOR_MODEL` (`vaf/core/tool_dispatch.py`) in its place. A caller that is interactive but has no `decide` callback is a different case: nobody answers, the answer counts as "cancel", and the call ends with `[CANCELLED] Tool '<tool>' cancelled by user.`, which quotes no reason at all. A decider that accepts the optional keywords `args` and `question` also gets the call's arguments as the gate received them (declared secrets masked) and the tool's own question exactly as handed to the tool as `_call_question` (`""` for none): the preview is cut and `reason` mixes the policy's text with that question, so a surface that shows the whole call, or whose Yes confirms a first contact, needs them (the Veyllo App's card does).
4. **`tool_start` event.**
5. **Input validation & repair** - the model-supplied arguments are validated against the tool's `parameters` schema and common weak-model shape mistakes are repaired (bare string for an array, stringified array, `null` on an optional field, single-key placeholder). Runs on the raw model arguments, before runtime kwargs are injected. See [TOOL_INPUT_REPAIR.md](TOOL_INPUT_REPAIR.md).
6. **Identity injection** - the keys named in the tool's `identity_kwargs` are ASSIGNED from the caller's context, overwriting anything the model supplied under those names. Every other identity key (`user_scope_id`, `username`, `user_role`, `session_id`, `request_origin`) and every lane key (`_agent`, `_session_id`, `_session_workspace`, `hold`, `hold_session`, set later by the chat lane's hook) the model wrote is REMOVED, unless the tool lists it in its own `parameters` (`own_parameter_names`: `properties`, also inside `allOf`/`anyOf`/`oneOf`), so a tool that declares nothing receives nothing. Guard: `tests/test_identity_kwargs_declaration.py` (including a static scan that no tool reads a key it does not declare) and `tests/test_dispatch_kwargs_baseline.py`. If arguments still violate the schema after repair, the tool is not run and a localized `Tool Error: invalid arguments for '<tool>': <detail>` is returned; that error outranks any refusal a hook raises about a *different* call already in flight.
7. **Bounded execution** - per-tool timeout and stop polling; see [TOOL_SUPERVISION.md](TOOL_SUPERVISION.md).
8. **`tool_end` event**, then truncation of the result (the chat lane cuts at 2000 chars; the workflow engine passes `max_result_chars=None`, because step outputs are chained into later steps).

**Refused before `tool_start`, and said so.** Every stage up to and including the
confirmation gate (0 to 3, plus the revocation check and a chat-lane gate hooked in after
the policy) ends the call without `tool_start`, and `ToolCaller.call(name, args)` reports it
with `ToolCallOutcome.dispatched = False`; `execute()` is that call's `.result`. Step 4 and
everything after it, the unknown-tool answer and a schema error included, is
`dispatched = True`. The chat lane reads the flag where it learns from a failure: the
reactive Whare Wananga lane re-feeds know-how and re-learns only for a dispatched call,
because a refusal's text (`Security Error: ...`, `[ERROR] ... requires confirmation`, a
gate's own words) describes who was asking, not the tool. Before the flag the lane read the
prefix, and five refusals of a visible tool (the account allowlist, the authorizer's deny,
`admin_only`, a revoked account, the headless confirmation) each planted a pitfall in the
record every account reads. Guards: `tests/test_tool_caller.py`,
`tests/test_refused_calls_teach_nothing.py`.

**An unknown tool name is answered, not only refused.** A name no registered tool carries
passes the policy stages with nothing to evaluate, but not the account allowlist: an
account restricted to a list refuses the unknown name with the allowlist's `Security Error`
before any event is emitted. Past that stage it emits the `tool_start`/`tool_end` pair
with `ok=False`, and returns `Error: Unknown tool '<name>'`. That prefix is pinned by the
dispatch baseline and stays byte-identical when nothing below applies. After it,
`unknown_tool_hint` (`vaf/core/tool_dispatch.py`) appends a correction, tried in this order:
`<name>` is a PARAMETER of a registered tool, so the owner and the exact call are spelled
out with the value the model passed (`'mark_task_done' is a parameter of
update_working_memory, not a tool: call update_working_memory(mark_task_done=0) instead`;
several owners are listed, capped at three); `<name>` is a near miss of a tool name, so the
closest names follow with the same `format_tool_signature` rendering `search_tools` gives a
discovered tool; nothing is near, so the model is pointed at `search_tools` if registered.
Under an allowed set the correction draws only from the registered tools inside it, so a
misspelt name in the set is never answered with a tool the set leaves out. The tools the
correction names are advised (`advise_tools`, section "A tool result that advises a tool"),
so a narrowed turn gets the owner, the near names or `search_tools` for its next request.
The candidates pass the same filter BEFORE the text is worded, so the correction never names
a tool this caller may not run (a near miss of `host_bash` for an account without the grant
falls through to `search_tools`); when every candidate passes, the text is byte-identical.
The live incident behind it: a model that had just been told by a tool result to "call
mark_task_done on it" did exactly that, was refused twice with nothing else, and confirmed a
wipe of its task list as the other way out. Every lane on the pipeline gets the hint,
embedders included. Guard: `tests/test_unknown_tool_hint.py`.

**What the chat lane adds**, each at the position where it belongs:

- After the policy check and **before** the confirmation gate, so a refusal cannot be replaced by a gate prompt: the **plan gate** (`write`/`dangerous` tools except `python_sandbox` need a plan in working memory first, answered with `[PLAN REQUIRED]`; skipped for sub-agents and non-interactive runs, and when `update_working_memory` is not among the tools the model may see, because a gate whose only exit is a refused tool is a lock - the Front Office's allowed set is that case; the turn block's plan line reads the same state, `Agent._plan_gate_state` - see [CONTEXT_MANAGEMENT.md](../memory/CONTEXT_MANAGEMENT.md)), the **working-memory note firewall**, the **proactive-reply mutation gate** (`[CONFIRM REQUIRED]` for stored-state mutations and destructive delegation while the turn is a pickup of a reply that is not a clear affirmative; kill-switch `proactive_reply_mutation_gate_enabled`) and the **ask-first gate** (`[AWAITING USER]` for new `write`/`dangerous` tools and delegations on synthetic drain turns while a blocking question to the account the turn runs as is pending; kill-switch `ask_first_drain_gate_enabled`).
- Before dispatch: **session plumbing** (`_session_workspace`, `_agent`, `hold`, `hold_session` and the other per-tool runtime kwargs - these are plumbing, not identity, and are not part of the `identity_kwargs` declaration) and the **anti-re-delegation guard**. These lane keys (`LANE_KEYS` in `vaf/core/tool_dispatch.py`) are removed from the model's arguments in step 6, before this hook sets them, so a lane without the hook (the workflow engine, the librarian, the coder) passes none of them. NAMED BOUNDARY: `write_file` keeps `_session_workspace` by name: in the chat it decides WHERE a relative path lands, and in the coder's and the workflow's lanes a relative path belongs to their project, not to the chat. The chat a file is announced to, and the workspace `document_writer` saves into, are the declared `session_id` (`python_sandbox` declares it too), so every lane hands them its own chat or None.
- After dispatch and before truncation: the **`python_exec` fallback**.
- After the call returns: **the tools its answer advised** join `_active_tools` for the rest of the turn (`_take_tool_advice`, from `ToolCallOutcome.advised_tools`; see "A tool result that advises a tool").
- After the events: **router bookkeeping** (`_record_tool_used`), which deliberately does not fire for a call that was blocked before dispatch.

Whare Wananga training (`_ww_training`) skips the turn gates and the confirmation gate, because a probe has no human to ask and a `[CANCELLED]` would be recorded as the tool's real answer. It does **not** skip the policy check: a training run is not an authorisation. Guard: `tests/test_ww_training_skips_the_gate_only.py`.

`ask_user` declares `user_scope_id` and `username` like every other tool, so a background question is delivered for the running account and never falls back to the admin's messenger. It deliberately does not declare `session_id`: the chat a background question goes into is chosen by the delivery (the account's newest web chat it owns, `is_owned_web_chat`), never named by the run or the model. Its chat-lane branch hands over only the live agent (`_agent`), whose run kind decides between a chat question and a background one.

### Examples

```python
# Read-only, safe everywhere
class GetContactTool(BaseTool):
    permission_level  = "read"
    side_effect_class = "none"
    channel_restrictions = ()
    admin_only = False

# Writes to external service, blocked on every chat channel
class SendMailTool(BaseTool):
    permission_level  = "write"
    side_effect_class = "irreversible"
    channel_restrictions = ("channel",)
    admin_only = False

# Dangerous - user must confirm; cannot be undone
class DeleteFileTool(BaseTool):
    permission_level  = "dangerous"
    side_effect_class = "irreversible"
    channel_restrictions = ("channel",)
    admin_only = False

# Admin-only, internal - only available in admin sessions, no confirmation gate
class CreateAgentToolTool(BaseTool):
    permission_level  = "system"    # skips confirmation gate
    side_effect_class = "reversible"
    channel_restrictions = ("channel",)
    admin_only = True               # hard-blocked for regular users
```

### `admin_only` vs `channel_restrictions` - key distinction

| | `channel_restrictions` | `admin_only` |
|---|---|---|
| Blocks based on | Chat *source* (telegram, web, …) | User *role* (admin vs user) |
| Admin affected? | Yes - admins on Telegram are also blocked (unless `channel_tools_unrestricted` is enabled) | No - admins always pass |
| Use case | Prevent tool abuse via messaging bots | Restrict to elevated-trust sessions |

---

## 10. `coder_only` - Restricting Tools to the Coder Sub-Agent

Set `coder_only = True` on any tool that should **only** be available to the Coding Sub-Agent (`coder.py`), not to the Main Agent.

```python
class BashTool(BaseTool):
    coder_only = True   # Excluded from Main Agent tool list
```

**Tools currently marked `coder_only`:**

| Tool | Reason |
|---|---|
| `bash` | Raw shell - Main Agent delegates to Coder instead |
| `codesearch` | Code-aware search - Coder-specific |
| `linter` | Linting - Coder-specific |
| `context_tools` | Internal Coder context management |

The Main Agent's `_load_tools()` skips any tool with `coder_only = True`. In addition, a
hardcoded `MAIN_AGENT_EXCLUDED_TOOLS` list inside `_load_tools()` excludes a few tools by
NAME (`move_file`, `folder_size`, `bash`, `codesearch`,
`save_thinking_suggestion`) - `write_file` was removed from that list (tool-friction audit):
the main agent now writes single-file artifacts directly, workspace-anchored and
per-user jailed (see `docs/security/USER_ISOLATION.md`). The Coder loads its tools
separately from `vaf/tools/`.

`_load_tools()` discovers tools from four sources, in order:

1. **In-tree** - a `pkgutil` scan of the `vaf/tools/` package (the built-in tools).
2. **Custom tools** - user-uploaded tools from the data directory, via `custom_tools_registry` (`_load_custom_tools()`).
3. **Entry-point tools** - third-party pip packages that register under the `vaf.tools` entry-point group (`_load_entry_point_tools()`); see [EMBEDDING.md](../EMBEDDING.md).
4. **MCP tools** - servers from `mcp_servers.json`, registered as native tools (`_load_mcp_tools()`); see [MCP_INTEGRATION.md](MCP_INTEGRATION.md).

For how tools fit into the wider framework (the tool contract and the public boundary), see [ARCHITECTURE.md](../ARCHITECTURE.md).

---

## 11. `query_llm()` - Making LLM Calls Inside a Tool

`BaseTool` provides a built-in helper for tools that need to call the LLM internally (e.g. to summarize, classify, or generate content as part of their logic):

```python
def run(self, **kwargs) -> str:
    messages = [{"role": "user", "content": "Summarize: " + kwargs.get("text", "")}]
    return self.query_llm(messages, max_tokens=512, temperature=0.3)
```

### What `query_llm()` does internally

1. **Provider detection** - reads the active provider (`openai`, `anthropic`, `google`, `local`, …).
2. **Model resolution** - selects the correct model ID for that provider (e.g. `gpt-5.6-terra` vs `claude-sonnet-4-6`).
3. **API backend** - if `use_api_backend=True`, streams the response and returns the full text.
4. **Self-healing** - on HTTP 400/404, retries with a fallback model automatically.
5. **Local server fallback** - if no API key is configured, hits the local OpenAI-compatible endpoint.

Use `query_llm()` instead of calling provider SDKs directly - it stays provider-agnostic and inherits the agent's current model configuration automatically.

---

## 12. Related: Whare Wananga (tool self-learning) & the Action Tag

Two adjacent systems build on the tool layer described here:

- **Whare Wananga** ([WHARE_WANANGA.md](../memory/WHARE_WANANGA.md)) learns per-tool `tool_knowledge`.
  The Settings tools list (`tools_list`) now carries three extra per-tool fields, attached
  server-side in `_attach_learned_states`:
  - `learned_state` - `unlearned` / `learning` / `learned` / `stale`;
  - `requires_config` + `configured` - whether the tool depends on a connection and whether
    that connection is set up (resolved in `vaf/whare_wananga/preconditions.py` from the
    existing `telegram_config` / `discord_config` / `whatsapp_config` / `email_config`).

  `learned_state` is also read in aggregate, not only per row: the Settings tools modal
  folds it into three header counters (Total / Learned / Unlearned), counted over the full
  tools array rather than the search-filtered grid, so they agree with the "N modules
  installed" line beside them. The fold is strict equality on `learned`, with unlearned as
  the REMAINDER (`tools.length - learned`), so the two always sum to the total.
  Deliberate: `_attach_learned_states` is best-effort and swallows its failures in a single
  `try/except`, so an entry can reach the browser with no `learned_state` field at all, and
  a direct test for `unlearned` would then count that tool on neither side. `stale` folds
  into the unlearned counter for the reason `store.invalidate_stale` states itself - an
  invalidated record is no longer delivered or counted as learned until the tool is
  re-trained - while the per-tool `Stale` badge keeps its own wording and is unaffected.

  The Declarative Tool Contract's `side_effect_class` (Section 9) is also the basis for
  Whare Wananga's safety gating (probe-safe read-only tools vs side-effecting ones, which
  may only be learned via the error/validation path).

  After the router scopes the turn's tools (`_active_tools`), Whare Wananga's **delivery** puts
  each selected tool's learned pitfalls into the turn block (proactive,
  `SystemPromptManager._turn_pitfalls`), and re-feeds a failed tool's know-how on error (reactive) -
  see [WHARE_WANANGA.md](../memory/WHARE_WANANGA.md) "Delivery". The pitfalls stay out of the tool
  schema, so a newly learned one does not change the cached tools array. Because `Agent.TOOLS`
  sits on the hot path of **every** LLM call, the built schema is **cached** and only rebuilt when
  the scoping inputs change (active tools, exclusions, context size). It was previously rebuilt on
  every access (thousands of times per session), which steadily churned memory.
- **Action Tag** ([ACTION_TAG.md](ACTION_TAG.md)) - the agent declares the tool it is about
  to use; a backend parser matches that intent against the loaded tool list.
