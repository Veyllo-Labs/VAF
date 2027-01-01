# Debugging and Logging

Where VAF writes its diagnostic output, how to control it, and how to
reconstruct what a run did. Applies to the product and to embedded use
([EMBEDDING.md](EMBEDDING.md)).

---

## Where logs go

The app log directory is the first of these where a `mkdir` succeeds
(`vaf/core/log_helper.py get_app_log_dir`):

1. `$VAF_LOG_DIR` (environment variable)
2. `<repo>/logs` (two levels above `vaf/core/`) - **opt-in via `VAF_DEV_LOGS`,
   and only in a source checkout or installer layout**, detected by a
   `requirements.txt` next to the `vaf` package. Without `VAF_DEV_LOGS` the
   candidate is skipped even in a checkout (a repo can sit on an unencrypted
   disk while home is not), and a pip install skips it in any case, so it
   never writes into site-packages
3. `Platform.data_dir()/logs` (Linux `~/.local/share/vaf`, macOS
   `~/Library/Application Support/vaf`, Windows `%LOCALAPPDATA%/vaf`)
4. `~/.vaf/logs`
5. package `vaf/logs`, then the current working directory as last resort

The tray pins `VAF_LOG_DIR` to the repo `logs/` only when `VAF_DEV_LOGS` is
set, so in a normal checkout the files land in `Platform.data_dir()/logs`, not
next to the code. The writers that used to keep their own copy of the candidate
list (web interface, desktop leak diagnostics, the agent's debug log dir) now
all delegate to `get_app_log_dir()`. A few still resolve their own path: the
tray's `faulthandler.log` and `platform_subprocess_*.log` read `VAF_LOG_DIR`
but fall back to the repo `logs/` (site-packages on a wheel install) when it is
unset; the sub-agent debug tree (repo `logs/debug/`, else `~/.vaf/logs/debug`),
`workflow_*.log` and `vaf_run.log` (both `~/.vaf/logs`) and the HTTPS proxy
access log (`Platform.data_dir()/logs`) never read it at all. When embedding,
set `VAF_LOG_DIR` explicitly if you want the files somewhere other than
`Platform.data_dir()/logs`.

The pytest suite pins `VAF_LOG_DIR` to a temporary directory from the moment
`tests/conftest.py` is imported, before collection, so test-generated logs and
security events never land in the real log directory, not even the ones a
module writes while it is imported; tests that need their own directory still
monkeypatch `VAF_LOG_DIR` per-test. On a Linux or macOS developer machine a run
in the account's own home also gets a temporary HOME of its own, so `~/.vaf/logs`
is never the real one either (tests/README.md).

Dated files are named `<family>_YYYY-MM-DD.<ext>` and garbage-collected after
`gc_max_age_hours` (default 48h; `gc_enabled`, `gc_interval_hours` in config). With `gc_enabled` off the collector still removes the deleted
chats whose time is over (`deleted_chats_keep_days`).

## The switch: `debug_logs_enabled`

`debug_logs_enabled` (default `true`, admin-only/global key, no UI toggle)
gates the domain logs, queue metrics, timeline, and channel logs. Notes:

- It is read from the **on-disk** `~/.vaf/config.json`. Passing it via an
  embedded `Agent(config={...})` override does *not* silence file logging -
  edit the on-disk config for that.
- Even with it off, some files still get written (deliberately, they cover
  crashes and process spawning): `crash_*.log`, `tray_startup_*.txt`,
  `faulthandler.log`, `workflow_debug_*.log`,
  `platform_subprocess_*.log`, the web-interface `[SEND_FAIL]`-style queue
  lines, the sub-agent `events.jsonl` tree, the desktop window's
  `leak_diag_*.log` (disable with `VAF_LEAK_DIAG=0`), the local server's
  rolling `server_last.log` / `server_last.prev.log` pair, and the security
  event pair `security_<date>.log` / `security_events_<date>.jsonl`
  (rejected access attempts are audit signal, not debug noise; flood-throttled
  per source, and entries never contain secrets - no passwords, 2FA codes, or
  tokens).
- `memory_db_echo` (default `false`) additionally enables SQL query logging.

## Log families - which file answers which question

| File | What it answers |
|---|---|
| `queue_*.log` | Was the request queued/started/finished? Per-lane load (`[METRICS]` lines with interactive/automation/background counts); WebSocket delivery failures (`[SEND_FAIL]`, `[PUSH_DROP]`) |
| `backend_*.log` | Provider/API errors per provider, retries, backend swaps |
| `server_*.log`, `server_cmd_*.log` | Local llama-server stdout/stderr and the exact launch command; with debug off, see the undated `server_last.log` pair. A failing local model load is visible here, not in Python stderr |
| `rag_*.log`, `memory_*.log`, `attach_*.log` | RAG search/ingest timing and scope, memory profiler RSS lines, attachment pipeline stages |
| `prompt_*.log` | Persona (`[SOUL]`) lines. The full system prompt as sent (`[SYSTEM_FULL]` blocks) is behind `prompt_log_full_enabled` (default `false`): it is the richest plaintext copy of the user's data on the machine, so it is written only when a debugging session asks for it |
| `headless_*.log` | Headless runner startup/lifecycle checkpoints |
| `tool_use_*.log` | One line per tool call ATTEMPT: timestamp, tool, session id, user scope, 200-char sanitized args preview - the first stop for user-isolation questions. Written by the shared funnel, so it covers chat, workflows, the librarian and embedder-registered tools; a call refused by policy/allowlist/authorizer/gate is logged too (that is the point). The coder's own loop does not go through the funnel and is absent |
| `tools_*.log` | What individual tools chose to report about themselves, via `BaseTool.log()`: timestamp, tool name, session id, message. Third-party tools land here too |
| `timeline_*.jsonl` | Hash-chained event timeline (`tool_start`/`tool_end`, sub-agent and thinking runs); served with chain verification via `GET /api/logs/timeline/events` |
| `vaf_think_*.log` | Proactive/thinking runs, one human-readable block per run |
| `startup_trace_*.txt`, `tray_startup_*.txt`, `tray_debug_*.log` | Startup sequencing; tray issues |
| `crash_*.log`, `faulthandler.log` | Unhandled exceptions in the CLI loop; the error that ended a chat turn of the service unexpectedly, or kept its chat from loading, with the chat's id and the trace (`chat turn failed, chat <id>`; also when VAF was started from the Windows shortcut, where printed output goes nowhere); uncaught exceptions from background threads (a process-wide `threading.excepthook` is installed on every product lane - without it a crashed thread's traceback only ever reaches stderr; embedders opt in via `vaf.install_thread_excepthook`); native crashes (SIGSEGV etc.). In `crash_*.log` an entry keeps at most 64,000 characters, its head and its tail, and credentials in a form the approval dialog masks (`api_key=`, a Bearer header, a URL's password, a known key prefix) are masked, for a chat turn also the values its chat has forgotten or the person typed into it. NAMED BOUNDARY: a credential whose form is not known and which the chat does not know, such as a Telegram bot token in a URL's path, is written as it stands |
| `telegram_reply_*` / `discord_reply_*` / `whatsapp_*` / `telegram_inbound_*` / `discord_inbound_*` | Channel bridge send/receive diagnostics. The `*_inbound` lanes' `REJECT` line (a sender the agent refused to answer) is written with debug logging off too, one per sender and throttle window |
| `security_*.log`, `security_events_*.jsonl` | Who was blocked or rejected: non-LAN IPs, tokenless/invalid-token requests, failed logins/2FA, rejected WebSocket handshakes, messenger pairing changes, skill blocks/quarantines. The `.jsonl` is the structured source of truth (served via `GET /api/security/events`); the `.log` is its human-readable mirror. Always on, flood-throttled per source, entries never contain secrets |
| `logs/debug/<agent_type>/<task_id>/events.jsonl` | Per-sub-agent-run structured event stream (sanitized args/results with length/sha256/preview); swept after 14 days by the writer itself, but the periodic GC removes them after `gc_max_age_hours` (48h) in a running app |

Admins can list and tail `.log` files over HTTP: `GET /api/logs` and
`GET /api/logs/<filename>?tail=500`.

## Reading a session

Sessions live in `~/.vaf/sessions/<session_id>.json` (atomic writes; ids look
like `green123456`). **The file is encrypted at rest**, so `cat` shows a
`VAFENC1:` prefix and binary, not JSON - use `vaf session export <id> --format
json`, or read it in Python through `SessionManager.load()` /
`vaf.core.data_files.read_json()`, which decrypt. The keys below are what those
hand back: `id`, `name`, `created_at`, `updated_at`, `model`, `project_path`,
`messages`, `metadata` (carries `user_scope_id`), `runtime_state`,
`state_version`.

To reconstruct a turn: iterate `messages`; an assistant message's
`tool_calls` pair with the following `role: "tool"` messages via
`tool_call_id` (+ `name`); user-turn images are under `metadata.images`;
proactive bubbles are tagged with `kind` (`thinking` | `nudge` | `timer`).

Per-session working state of the main agent (goal/plan/tasks/notes) is
separate, under `~/.vaf/main/sessions/<folder>/`, where the folder is the
session id when it is a plain name and `_` plus 40 hex digits otherwise (find it with
`python -I -c "from vaf.core.main_persistence import MainPersistenceManager as M; print(M._safe_session_dir('<id>'))"`; an agent room's turn:
`~/.vaf/main/conversations/<room_id>.<peer_id>/`; without a chat or a room,
such as an automation: `~/.vaf/main/folders/<hash of the start folder and the account>/`; run in that folder,
`python -I -c "from vaf.core.main_persistence import MainPersistenceManager as M; print(M(account='<scope id>').context_dir)"`
prints it (`-I` keeps Python from loading modules out of that folder), without `account=` for an agent that names none). Sub-agent
IPC state (pending/completed tasks) is under `~/.vaf/subagent_queue/`, task
instructions in its `task_payloads/*.txt`. Both go through the same at-rest
encryption as the session files, so read them with
`vaf.core.data_files.read_json()` / `read_text()` rather than opening them
directly. A `<name>.unreadable-<UTC time>` beside a working-memory file is one VAF
could not read and set aside; the warning `Working memory: ... cannot be read` in the log says
why, and it goes with the chat's folder when that is cleaned up. Format, threat model and
recovery: [ENCRYPTION_AT_REST.md](security/ENCRYPTION_AT_REST.md).

## `vaf debug`: LLM-assisted error analysis

`vaf debug` is an error-explanation CLI (not a log viewer): `explain` for an
error message, `trace` for a stack trace (from `--file` or stdin), `why` and
`fix` for cause/fix suggestions. It uses the configured provider (local mode
needs the local server running, e.g. via `vaf run`).

## Embedding notes

- An embedded agent **writes log files by default**. Set `VAF_LOG_DIR` to
  choose where; disable the gated families via `debug_logs_enabled: false` in
  the on-disk config (see the always-written exceptions above).
- Besides logs, an embedded `CoreAgent` creates `~/.vaf/main/` (working
  memory) and reads `~/.vaf/config.json` (it does not create it).
- `verbose=True` on the facade adds extra stdout diagnostics and un-suppresses
  llama-cpp's own stderr; it does not change file logging.
- Common runtime failures and their first file to check: model fails to load
  -> `server_*.log` / `server_last.log`; provider errors -> `backend_*.log`;
  "queued but nothing happens" -> `queue_*.log`; memory tools returning
  errors -> is the Docker memory stack up? (`docker ps`, see
  [DOCKER_SERVICES.md](setup/DOCKER_SERVICES.md)); port 8080 conflicts ->
  another llama-server instance (one-server rule, see
  [PROVIDER_MODES.md](llm/PROVIDER_MODES.md)).
