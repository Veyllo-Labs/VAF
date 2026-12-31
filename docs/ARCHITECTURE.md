# VAF Architecture - Framework and Harness

This document explains *what VAF is* at the conceptual level and draws a clean
line between the two things it actually is: a **framework** (a foundation you
build on) and a **harness** (the product Veyllo builds on that foundation).

If you want the hands-on guide to embedding VAF as a library, see
[EMBEDDING.md](EMBEDDING.md). If you want the end-user product, see the
[README](../README.md). This page is the map that ties them together.

---

## In one sentence

VAF is a reusable agent **framework** (the engine plus a stable public
interface), and VAF the **product** is the reference **harness** built on that
framework - the same way anyone else could build their own.

We built the framework first; our desktop/server/web product is a harness on
top of it. They are intentionally separate, and this document keeps them
separate.

---

## The three layers

```
  ┌─────────────────────────────────────────────────────────────┐
  │  HARNESS / PRODUCT        Desktop app · Web UI · Server ·   │
  │  (the product we ship)    TUI · tray · integrations ·       │
  │                           automations · memory dashboard    │
  ├─────────────────────────────────────────────────────────────┤
  │  FRAMEWORK SURFACE        from vaf import Agent · BaseTool ·│
  │  (the stable contract)    vaf.tools entry points · config · │
  │                           VAF_NONINTERACTIVE + trust        │
  ├─────────────────────────────────────────────────────────────┤
  │  ENGINE / CORE            agent loop (chat_step) · tool     │
  │  (does the work)          dispatch · context management ·   │
  │                           provider abstraction · sub-agents │
  └─────────────────────────────────────────────────────────────┘
```

The **framework** is the bottom two layers together: the engine *and* the stable
interface that lets you use it without forking it. The **harness** is the top
layer: our product.

### Layer 1 - Engine / Core

The agent runtime. It turns a raw LLM into a working agent: the loop, tool
dispatch, context-window management, the multi-provider abstraction, sub-agents,
and the permission gate. This is where the real work happens, and it is large
and fast-changing.

Lives in `vaf/core/`: [agent.py](../vaf/core/agent.py) (`chat_step`),
[context.py](../vaf/core/context.py), [backend.py](../vaf/core/backend.py) +
[api_backend.py](../vaf/core/api_backend.py),
[system_prompt.py](../vaf/core/system_prompt.py),
[subagent_ipc.py](../vaf/core/subagent_ipc.py), [trust.py](../vaf/core/trust.py).
See [vaf/core/README.md](../vaf/core/README.md) for the module list.

> In AI terminology this engine is itself often called the "agent harness" - the
> orchestration loop around the model. Note the clash with how we use "harness"
> below.

### Layer 2 - Framework surface

The small, **stable, documented contract** through which everything else uses
the engine - without reaching into its internals. This is the part that makes
VAF a *framework* rather than just an engine. It is deliberately thin so it can
stay stable while the engine underneath evolves.

| Surface | Where | Purpose |
|---|---|---|
| `from vaf import Agent` | [vaf/framework.py](../vaf/framework.py), [vaf/__init__.py](../vaf/__init__.py) | Embed the agent: `Agent(config=...).run(prompt)`; one-shots via `.complete(prompt)` |
| `vaf.CoreAgent` | re-export of `vaf.core.agent.Agent` | Advanced/full engine access |
| `BaseTool` | [vaf/tools/base.py](../vaf/tools/base.py) | The tool contract; `parameters` is validated and weak-model shape mistakes are repaired at dispatch (see [agents/TOOL_INPUT_REPAIR.md](agents/TOOL_INPUT_REPAIR.md)) |
| `vaf.tools` entry points | discovered in `_load_tools` | Ship tools as pip packages |
| `vaf.add_event_listener`, `vaf.UI_EVENT_TYPES`, `vaf.announce_file`, `vaf.announce_document`, `vaf.announce_change` | [vaf/core/agent_events.py](../vaf/core/agent_events.py) | Showing a turn in your own UI: every event of an agent, stamped with its chat, account, turn and step; a tool announces the files it creates on the same stream, and tells an account's screens that a list changed |
| config dict / schema | [vaf/core/config.py](../vaf/core/config.py) | Provider, model, keys, n_ctx |
| `VAF_NONINTERACTIVE` + trust | [vaf/core/trust.py](../vaf/core/trust.py) | Headless-safe tool gating |
| confirmation responder + store | [vaf/core/confirmation_store.py](../vaf/core/confirmation_store.py) | Answering "allow this tool?" in your own UI (`set_confirmation_responder`, `vaf.answer_confirmation`) |

How-to: [EMBEDDING.md](EMBEDDING.md).

### Layer 3 - Harness / Product

Veyllo's own application built on top of the framework: the desktop app, the
headless server, the web UI, the terminal interface, the system tray, the
messenger integrations, automations, and the memory dashboard. It is one
harness - a reference build - and a third party could build a different one on
the same framework.

Lives in [vaf/harness/](../vaf/harness/__init__.py) (the web server, the web interface,
the live chat record, the serving and the build of the web interface's files, the desktop
window and the display check) + `web/` (web UI, a static export the web server serves), `vaf/cli/` (TUI), [vaf/tray.py](../vaf/tray.py) and
[vaf/main.py](../vaf/main.py) (tray and entry point, started through
[vaf/\_\_main\_\_.py](../vaf/__main__.py)), `vaf/api/` (routes and the
messenger bridges, whose send halves live in the engine: `vaf/core/telegram_send.py`,
`vaf/core/whatsapp_send.py`, `vaf/core/discord_send.py`), and the integration modules.

The terminal app (`vaf run`) is a harness client in one of two ways: attached to the running
service over its versioned `/ws` with no agent in the terminal (the default while a service
runs, through [vaf/harness/ws_client.py](../vaf/harness/ws_client.py);
[TUI.md](platform/TUI.md#attached-to-the-vaf-service)), or in process, over the framework's
seams with an agent of its own (no service runs, or `--local`).

---

## How an interface connects

An interface of your own needs no change in VAF's code. There are three ways, and the first
question is where your interface runs:

| | A page in the browser | A Python application | Another process |
|---|---|---|---|
| Choose it when | people use VAF in a browser, on this machine or in your network | the agent is part of your program, without a server | your program is not in Python, or asks one question and waits for its answer |
| How it connects | HTTP and one WebSocket, `/ws` | function calls and callbacks | `vaf prompt --output-format stream-json`, one JSON object per line on stdout |
| VAF does | serves your folder, signs people in, runs the agent, keeps the chats and files, asks before a tool runs | runs the agent in your process, keeps the chats you save, asks through your callback | runs one turn and ends; a tool that needs a yes is refused, because nobody can answer |
| You build | the page: HTML, CSS and JavaScript | the window, its threads, and the sign-in if several people use it | starting the process, reading its lines, showing them |
| Contract | [BUILD_YOUR_OWN_UI.md](BUILD_YOUR_OWN_UI.md) | [EMBEDDING.md](EMBEDDING.md#build-your-own-ui) | [OBSERVABILITY.md](OBSERVABILITY.md#vaf-prompt-scripting-and-subprocess-integration) |
| Example | [own_web_ui](../examples/own_web_ui/README.md) | [14_own_ui.py](../examples/14_own_ui.py) | [03_stream_json_subprocess.py](../examples/03_stream_json_subprocess.py) |
| Versioned by | `protocolVersion`, in the first message of every connection and in `GET /api/version`; it covers the messages and the HTTP requests of the contract | the names in `vaf.__all__`, under the rules in [RELEASING.md](setup/RELEASING.md) | nothing yet: the lines carry no version number |

**What a page gets from VAF.** Each of these is there before you write a line, and each can be checked:

- A sign-in page with the second factor and the first setup. Your folder needs no
  `login.html` where VAF's own interface is built (`vaf server ui show` says whose page is used).
- The permission question. The agent waits on the server, and your page only shows the question and
  sends the answer. Without an answer the tool does not run: after five minutes it is a no.
- One chat history per account, stored by VAF. The terminal app of the same account lists the same chats.
- The running turn once more after a lost connection: opening the chat again brings its stored
  messages and then one message, `live_replay`, with what the turn did so far.
- Files under `/api/file`, behind the same sign-in.

The page owns everything that is seen: layout, colours, words, and which of the messages it uses.

**Where to read what** in [BUILD_YOUR_OWN_UI.md](BUILD_YOUR_OWN_UI.md):

| You want to | Read |
|---|---|
| Show the agent's text as it streams | [The rules](BUILD_YOUR_OWN_UI.md#the-rules), "Text" and "The end" |
| Show what tools do | [The rules](BUILD_YOUR_OWN_UI.md#the-rules), "Tools" |
| Ask before a tool runs | [One conversation](BUILD_YOUR_OWN_UI.md#one-conversation), then "Questions" in [The rules](BUILD_YOUR_OWN_UI.md#the-rules) |
| Stop a reply | `stop_generation` in [You send](BUILD_YOUR_OWN_UI.md#you-send) |
| Come back after a lost connection | [The rules](BUILD_YOUR_OWN_UI.md#the-rules), "When the connection breaks" and "Loading a chat" |
| Attach files | `files` of `chat` in [You send](BUILD_YOUR_OWN_UI.md#you-send) |
| Make a sign-in page of your own | [If you want a sign-in page of your own](BUILD_YOUR_OWN_UI.md#if-you-want-a-sign-in-page-of-your-own) |
| Work with a development server | [Working with a build tool](BUILD_YOUR_OWN_UI.md#working-with-a-build-tool) |

**When VAF's messages change.** `protocolVersion` goes up only when a message, one of the HTTP routes the
contract names, or a field of either is removed, renamed or changes its meaning, or when a request
needs a field it did not need before. A new message, route, field of an answer or optional field keeps it, so a
page ignores what it does not know. Keys inside `config` are settings, not fields: whose they are and who may
write them can change with a changelog line alone. The message types and all HTTP routes are recorded in
[tests/fixtures/wire_contract/](../tests/fixtures/wire_contract/), and a test fails when one changes
without a line in the changelog. A page written for the current version and never changed since is run
through a whole conversation in a browser on every push
([what protects interfaces of others](../.github/CONTRIBUTING.md#what-protects-interfaces-of-others)).
The other HTTP routes belong to VAF's own interface: they may change with a changelog line and no new
number. A program that is not a browser can use the same `/ws` with a token for programs
(`vaf users token`).

---

## Terminology (read this before arguing about words)

- **Framework** - the foundation you build on: Layers 1 + 2 (engine + stable
  interface). The name "Veyllo Agentic Framework" refers to this.
- **Harness** - *in this project* - the product built on the framework: Layer 3.
  Our desktop/server/web app is the reference harness.
- **Heads up:** in the wider AI/agent field, "harness" usually means the
  orchestration loop around the model - i.e. our **engine** (Layer 1), not the
  product. When talking to that audience, say "engine/runtime" for Layer 1 and
  "product" for Layer 3 to avoid confusion.

---

## The public boundary - what you may rely on

This is the contract. Treat it as a stable API.

**Stable (safe to build on; changes are versioned and announced):**

- `from vaf import Agent` - `Agent(config=...)`, `.run(prompt, on_token=...)`, `.run_async(...)`, `.complete(prompt, ...)`, `.add_tool(tool)`, `.on_event(cb)`, `.add_event_listener(fn)`, `.save_session()`, `.load_session_context(id)`, `.new_session()`, `.session_id`, `.last_turn`, `.core`; `vaf.list_sessions(scope)` lists an account's chats
- `vaf.CoreAgent`
- `BaseTool` and its declared attributes (`name`, `description`, `parameters`,
  `permission_level`, `side_effect_class`, `admin_only`, `channel_restrictions`,
  `agent_request`, `agent_request_confirm_kind`, `agent_request_confirm_whole_args`,
  `coder_only`, `identity_kwargs`, `run`)
- `vaf.markers` - the special-return-value constants
- `last_turn` on both `Agent` and `CoreAgent` (a frozen `vaf.TurnStatus`), with
  `vaf.stored_turn_copy`, `vaf.returned_turn_copy` and `vaf.model_text` - whether the last
  turn failed, was stopped or was ended by a tool and which streamed text was its failure, and
  the rule that keeps that failure out of what a model reads from a transcript kept from the
  stream or from the return value
  (whose leading `ASYNC_ACK`/`SYSTEM_LOG_ONLY` status comes off); `vaf.is_error_reply` asks the same of a
  text (contract in [EMBEDDING.md](EMBEDDING.md))
- `vaf.add_event_listener`, `vaf.remove_event_listener` and `vaf.AgentEvent`, plus
  `add_event_listener`/`remove_event_listener` on both `Agent` and `CoreAgent` - what an
  agent does as stamped events for a UI of one's own: the sink's events and the UI events
  (tool cards, the context gauge, the created files and documents), each naming its chat,
  account, turn and step; `vaf.announce_file` and `vaf.announce_document` are how a tool
  puts a file on that stream, and `vaf.announce_change` how it tells one account's screens
  that its inbox, rooms, calendar or Veyllo App room changed; the account and chat signals
  of VAF's own stores (the bell, the memory snippets, the learning banner, the unread mark,
  a held draft) arrive on the same stream, and `vaf.UI_EVENT_TYPES` names every UI type as
  one set for a listener's switch; VAF's web interface is one such listener
  (contract in [EMBEDDING.md](EMBEDDING.md))
- `vaf.user_jail` - turning a declared identity into a file boundary, and
  `vaf.jail_allows` - asking that same boundary from outside a tool run, for a
  route that serves or stores a file on an account's behalf
- `vaf.walk_allowed` - a folder walked for a caller, every entry judged like a direct
  read of it, for a tool that searches, lists, copies or sends one
- `vaf.ToolCaller` and `vaf.ToolRequest`, plus `set_tool_authorizer` and
  `set_allowed_tools` on both `Agent` and `CoreAgent` - running, vetoing and
  bounding a tool call. Their documented
  arguments are in [EMBEDDING.md](EMBEDDING.md); `ToolCaller`'s remaining
  constructor parameters are not part of the promise.
- `set_confirmation_responder` on both `Agent` and `CoreAgent`, and
  `vaf.wait_for_confirmation`, `vaf.answer_confirmation`, `vaf.pending_confirmation`,
  `vaf.add_confirmation_listener`, `vaf.remove_confirmation_listener` and
  `vaf.ConfirmationNotice` - answering "allow this tool?" in your own UI, on the agent's
  thread or later from another one; VAF's web UI and terminal app answer through these
  (contract in [EMBEDDING.md](EMBEDDING.md))
- `vaf.set_account_allowlist_resolver` - the per-account tool allowlist hook,
  and `vaf.account_allows_tool` - its read side, for a surface that LISTS tools
  and must not offer what the account cannot run (contract in
  [EMBEDDING.md](EMBEDDING.md))
- `vaf.contained_path`, `vaf.safe_entry_name` and `vaf.PathEscape` - keeping a
  path that arrived from outside inside the directory it may touch, decided on
  RESOLVED paths so a symlink cannot lead out of the root, and
  `vaf.is_remote_path`, asked before anything resolves an absolute path from
  outside: on Windows resolving a network share already contacts it, and
  `vaf.is_overlong_path`, asked before that: a path longer than any file system
  opens costs time that grows with the square of its length to resolve, and
  `vaf.describe_error`, the answer when the file operation itself fails: an
  operating-system error gives its reason, never the absolute path it quotes
  (contract in [EMBEDDING.md](EMBEDDING.md))
- `vaf.terminal_text` - text from a model or another party as a terminal may
  show it, its control characters removed; the definition VAF's own terminal
  sinks apply (contract in [EMBEDDING.md](EMBEDDING.md))
- `vaf.own_links_as_labels` - VAF's own file link (the coder's and the
  workflow engine's terminal link) shown as the path it opens, every other
  character kept, for text shown anywhere but a terminal; what VAF's web chat,
  messengers and Veyllo App apply (contract in [EMBEDDING.md](EMBEDDING.md))
- `vaf.strip_think_blocks` - a model's marked reasoning out of its text, the one
  rule VAF's reply cleaner, messenger lane, speech, compose box and memory use
  (contract in [EMBEDDING.md](EMBEDDING.md))
- `vaf.read_workbook`, `vaf.WorkbookModel`, `vaf.open_workbook` and
  `vaf.OfficeFileUnreadable` - an Excel workbook through the package caps, and the
  model of what a sheet shows, with the display text in the reader's locale (contract
  in [EMBEDDING.md](EMBEDDING.md), design in
  [documents/EXCEL_WORKBOOK.md](documents/EXCEL_WORKBOOK.md))
- the `vaf.tools` entry-point group
- documented config keys

The authoritative list is `vaf.__all__` plus that page; this one is a summary.

**Internal (may change between releases; do not depend on it from outside):**

- everything else under `vaf.core.*` (including `chat_step` internals,
  `_clean_reasoning`, context/compaction internals, sub-agent IPC).
  Every name `vaf.__all__` re-exports from `vaf.core` (for example `CoreAgent`,
  `ToolCaller`, `VoiceTurnEngine`, `read_workbook`, `contained_path`, `Room`, `AgentEvent`,
  `describe_error`, `terminal_text`) is a deliberate exception - import it from `vaf`,
  not from `vaf.core`. VAF's own product layer (`vaf/harness`, `vaf/api`, `vaf/cli`,
  `vaf/main.py`, the tray and the examples) follows this rule;
  `tests/test_facade_import_ratchet.py` fails when it reaches a public name through its
  internal module.
- everything under `vaf.harness.*`, VAF's product layer (the web server, the web interface,
  the live chat record, the serving of the web interface's files, the desktop window and the
  display check):
  the engine never imports it, and an application of your own builds its own instead.
- private methods and attributes (leading underscore)

**What "stable" means during the alpha.** VAF is currently a `0.1.0aN`
prerelease, so breaking changes to this surface are still possible. "Stable"
here means this is the part of the API we commit to keeping compatible: it is
not broken without a MAJOR bump and a deprecation note, per the
backward-compatibility rules in [setup/RELEASING.md](setup/RELEASING.md), and
any change to it is announced in `CHANGELOG.md`. Everything listed as internal
carries no such commitment and may change between releases without notice. The
surface itself is guarded by a CI test (`tests/test_public_facade.py`) that
fails when the facade, the `Agent` signatures, or the `BaseTool` contract drift.
Note which way that guard points: it pins `vaf.__all__` and cites
[EMBEDDING.md](EMBEDDING.md), so it stays green while THIS summary is out of
date. If the two disagree, `vaf.__all__` is right.

When the engine needs to change, change it freely *behind* Layer 2. When Layer 2
needs to change, that is a deliberate, versioned event.

---

## Best practices by what you are doing

**Using VAF as a library (most common).**
Install the slim base with `pip install --pre vaf` (or from source: `pip install -e .`), add only the extras you need, and use
`from vaf import Agent`. Do not import from `vaf.core.*` directly unless you
truly need the full engine - that couples you to internals. See
[EMBEDDING.md](EMBEDDING.md).

**Adding a tool.**
Subclass `BaseTool`. For your own app, ship it as a pip package via a `vaf.tools`
entry point so you never touch VAF's source. Declare `permission_level` and
`side_effect_class` honestly - the engine enforces them.

**Building your own harness on the framework.**
Drive the agent through `vaf.Agent` / `vaf.CoreAgent`; build your UI, transport,
and storage as a layer *above* the framework surface, the way our product does.
Ask your users through the confirmation surface (`set_confirmation_responder`, or
`vaf.wait_for_confirmation` with `vaf.answer_confirmation` for a UI that answers later)
and grant standing permissions through the trust mechanisms; never disable the gate.
An agent nobody can answer for (a scheduler, a batch job) keeps `VAF_NONINTERACTIVE`
set and registers no responder: its gated calls are refused instead of waiting.
Do not fork the engine to add product features - that is what Layer 2 is for.

**Working on the engine itself (core contributors).**
Prefer additive changes; keep the framework surface (Layer 2) stable. If a
change would alter the public boundary above, it is an API decision, not just a
refactor. The deeper hardening of the engine seams (decoupling product concerns
from the core, registries for providers/sub-agents, multi-agent isolation) is
deliberately deferred until real consumers show which seam needs it, so that
risky surgery on the engine is driven by need, not speculation. The event seam is
the first one built that way: four hand-wired consumers of a turn's output (the web
interface, the Veyllo App link, the terminal app and the stream-json lane) and one
sink slot per agent measured the need, and `vaf/core/agent_events.py` now carries
everything the engine has for VAF's web interface (the tool cards, the context updates,
the turn's text, the model downloads, the turn leaving the runner's queue) to it as a
listener. The engine calls and imports the web interface and the web server nowhere: the
runner's control agent reaches the web interface by a hook the web server passes
(`run_headless_agent(on_ready=...)`) and the Composer's model loader by a registration
(`composer_lane.set_local_model_loader`), pinned at zero by
`tests/test_engine_upward_calls_ratchet.py`. The engine imports nothing from `vaf.harness`,
`vaf.api`, `vaf.tray` or `vaf.main` either: the same test reads every module under `vaf/` outside the
product (`vaf/harness`, `vaf/api`, `vaf/cli`, `vaf/tray.py`, `vaf/main.py`, `vaf/__main__.py`), the layers the
engine imports such as `vaf/network` included, and holds that count at zero. The engine's
imports of `vaf.cli` are counted by the same test, and now zero: the last 5 were the coder's
terminal panel, which VAF's CLI paints from the coder's `coder_output` events.

---

## See also

- [EMBEDDING.md](EMBEDDING.md) - how to install and build on the framework.
- [README](../README.md) - the product (the reference harness) for end users.
- [vaf/core/README.md](../vaf/core/README.md) - the engine's internal modules.
- [llm/PROVIDER_MODES.md](llm/PROVIDER_MODES.md) - provider-specific behavior in the engine.
