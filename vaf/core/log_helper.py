# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Shared log directory and domain log writers for VAF.
Consolidates logs into one file per domain (rag, memory, webui, prompt, headless, backend) with timestamps.
Respects Config.debug_logs_enabled: when False, no domain logs and no queue.log are written.
"""
import copy
import hashlib
import json
import logging
import os
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from vaf.core.arg_preview import SECRET_ASSIGNMENT as _SECRET_QS_RE, redact
from vaf.core.platform import Platform

# ── Access-log secret redaction ───────────────────────────────────────────────
# WebSockets cannot carry an Authorization header at the handshake, so the JWT
# rides in the /ws?token=<jwt> query string. uvicorn's access log then prints
# the full request line, leaking a live (short-lived, admin) session token into
# the terminal and tray_debug log. Whoever reads the log could replay the token
# until it expires. Mask it at the logging boundary (the URL still works; only
# the log is redacted). Also covers access_token / api_key / password if they
# ever appear in a logged URL.
# The rule (_SECRET_QS_RE, imported above) is the same assignment rule the approval preview
# redacts with (vaf/core/arg_preview.py), so the two lists of secret names cannot drift
# apart: group 1 is kept, the value is masked.


def _redact_secrets(value: Any) -> Any:
    return _SECRET_QS_RE.sub(r'\1***', value) if isinstance(value, str) else value


class RedactTokenFilter(logging.Filter):
    """Logging filter that masks secret query params in a record's message and
    args (uvicorn access records carry the request line in record.args)."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if isinstance(record.msg, str):
                record.msg = _SECRET_QS_RE.sub(r'\1***', record.msg)
            if isinstance(record.args, tuple):
                record.args = tuple(_redact_secrets(a) for a in record.args)
            elif isinstance(record.args, dict):
                record.args = {k: _redact_secrets(v) for k, v in record.args.items()}
        except Exception:
            pass  # logging must never raise
        return True


# WebSocket frame ceiling for EVERY uvicorn the product starts. base64 attachments
# inflate by ~4/3, so uvicorn's 16 MB default killed the connection at ~12 MB of
# raw file - mid-upload, with no message, wherever a uvicorn.Config was built
# without its own value. Shared here next to redacted_uvicorn_log_config (the same
# "every uvicorn needs it" shape); a pin test walks all uvicorn.Config sites.
WS_MAX_SIZE_BYTES = 200 * 1024 * 1024


def redacted_uvicorn_log_config() -> Dict[str, Any]:
    """uvicorn's default LOGGING_CONFIG with the token-redaction filter wired
    onto the access and default handlers. Passed as uvicorn.Config(log_config=)
    by every listener, through vaf.network.door.listener_options,
    so the mask survives uvicorn's own dictConfig at server start."""
    from uvicorn.config import LOGGING_CONFIG
    cfg = copy.deepcopy(LOGGING_CONFIG)
    cfg.setdefault("filters", {})["redact_secrets"] = {
        "()": "vaf.core.log_helper.RedactTokenFilter",
    }
    for handler in cfg.get("handlers", {}).values():
        handler.setdefault("filters", []).append("redact_secrets")
    return cfg

# Domains get a single {domain}.log file each; use prefixes like [COMPACTION], [EMIT] inside messages.
# "tools" is what BaseTool.log() writes to, so a tool - ours or a third party's - never has
# to pick a domain. An unknown domain is a silent no-op below, which is a fine failure mode
# for in-tree code that can be grepped and a terrible one for a public method.
ALLOWED_DOMAINS = ("rag", "memory", "webui", "prompt", "headless", "backend", "attach", "tools", "usage",
                   "egress")


def is_debug_logging_enabled() -> bool:
    """True if domain logs and queue.log should be written. ON by default (Advanced -> Debug Logs to opt out)."""
    try:
        from vaf.core.config import Config
        return bool(Config.get("debug_logs_enabled", True))
    except Exception:
        return True


def source_checkout_logs(root: Path) -> Optional[Path]:
    """``<root>/logs``, but only when ``root`` really is a source checkout.

    ``root`` is the directory one level above the ``vaf`` package. In a git checkout or
    an installer layout that is the repo, and pointing the logs there is what makes a
    ``vaf run`` write next to the tray (which pins ``VAF_LOG_DIR`` to the same place). For
    a wheel install the very same path is **site-packages**, and every writer that reached
    this candidate was creating ``site-packages/logs/`` in the user's venv.

    The probe is the one ``vaf/main.py`` already uses to tell the two layouts apart: only
    the checkout and installer layouts ship ``requirements.txt`` one level above the
    package. Kept as a separate function so both branches can be tested without owning a
    wheel install.
    """
    if not (root / "requirements.txt").exists():
        return None
    # Opt-in only. A checkout can sit on any disk - on the machine this was found,
    # the repo lived on an UNENCRYPTED partition while home and /var were LUKS, so
    # every prompt, queue and timeline log (which carry message text) landed
    # outside every protection the user had. Default now goes to the data dir,
    # under the same home the rest of the stores live in.
    return (root / "logs") if os.environ.get("VAF_DEV_LOGS") else None


def get_app_log_dir() -> Path:
    """Resolve app log directory (same order as headless ``_get_debug_log_dir``).

    Other writers keep their own copies of this candidate list (the web interface, the
    tray, the desktop leak diagnostics). They are all harness processes that only ever run
    from a checkout or an installer layout; this one is the copy a library caller reaches,
    because ``ToolCaller`` writes through it.
    """
    candidates: list[Path] = []
    env_dir = os.environ.get("VAF_LOG_DIR")
    if env_dir:
        candidates.append(Path(env_dir))
    repo_logs = source_checkout_logs(Path(__file__).resolve().parents[2])
    if repo_logs is not None:
        candidates.append(repo_logs)
    candidates.append(Platform.data_dir() / "logs")
    candidates.append(Platform.vaf_dir() / "logs")
    candidates.append(Path(__file__).resolve().parents[1] / "logs")
    for candidate in candidates:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            return candidate
        except Exception:
            continue
    return Path.cwd()


def get_dated_log_path(basename: str, ext: str = "log") -> Path:
    """Return path for a log file with today's date in the name: {basename}_YYYY-MM-DD.{ext}.
    Same day always uses the same file (append). GC deletes files whose date is older than gc_max_age_hours."""
    log_dir = get_app_log_dir()
    date_str = datetime.now().strftime("%Y-%m-%d")
    return log_dir / f"{basename}_{date_str}.{ext}"


def log_tool_use(
    tool_name: str,
    session_id: Optional[str] = None,
    user_scope_id: Optional[str] = None,
    arguments_preview: Optional[str] = None,
) -> None:
    """When debug_logs_enabled, append one line to tool_use_YYYY-MM-DD.log for user-scope isolation debugging.
    Logs which session_id and user_scope_id (UUID) were active for each tool call. No-op when debug off or on error."""
    if not is_debug_logging_enabled():
        return
    try:
        path = get_dated_log_path("tool_use", "log")
        path.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().isoformat()
        sid = session_id or ""
        scope = user_scope_id or ""
        args = (arguments_preview or "")[:200].replace("\n", " ")
        line = f"{ts} tool={tool_name} session_id={sid} user_scope_id={scope} args_preview={args}\n"
        with open(path, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass


def append_lane_log(lane: str, message: str, *, always: bool = False) -> None:
    """Append one timestamped line to {lane}_YYYY-MM-DD.log; the Logs window lists the lane
    under that name. Debug-gated like every diagnostic lane unless `always` is set, which is
    reserved for the lines whose record must not depend on a debug switch: a messenger sender
    the agent refused to answer (log_channel_inbound), and the full reason of a failed install
    of the WhatsApp bridge's packages, whose message names this log. No-op on error.
    One body for the five channel lanes that used to carry a copy each."""
    if not always and not is_debug_logging_enabled():
        return
    try:
        path = get_dated_log_path(lane, "log")
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now().isoformat()} {message}\n")
    except Exception:
        pass


def log_channel_inbound(channel: str, message: str, *, always: bool = False) -> None:
    """The inbound diagnostics of one messenger channel, {channel}_inbound_YYYY-MM-DD.log
    (ACCEPT, REJECT, SKIP lines). A drop at ingress is written with `always=True`, one line
    per sender and throttle window (the bridge decides): the sender gets no reply, so this
    line is the only trace of the attempt, and it belongs in the channel's own log rather
    than in the security log, because a stranger writing to the agent's number is the
    channel's everyday traffic and says nothing about anything being unprotected."""
    append_lane_log(f"{channel}_inbound", message, always=always)


def log_telegram_reply(message: str) -> None:
    """Append to logs/telegram_reply_YYYY-MM-DD.log when debug_logs_enabled. No-op on error."""
    append_lane_log("telegram_reply", message)


def log_discord_reply(message: str) -> None:
    """Append to logs/discord_reply_YYYY-MM-DD.log when debug_logs_enabled. No-op on error."""
    append_lane_log("discord_reply", message)


def log_whatsapp_qr(message: str) -> None:
    """Append to logs/whatsapp_qr_YYYY-MM-DD.log when debug_logs_enabled. No-op on error."""
    append_lane_log("whatsapp_qr", message)


def log_whatsapp_inbound(message: str) -> None:
    """Append to logs/whatsapp_inbound_YYYY-MM-DD.log when debug_logs_enabled. No-op on error."""
    log_channel_inbound("whatsapp", message)


def log_whatsapp_reply(message: str) -> None:
    """Append to logs/whatsapp_reply_YYYY-MM-DD.log when debug_logs_enabled. No-op on error."""
    append_lane_log("whatsapp_reply", message)


def append_domain_log(domain: str, message: str) -> None:
    """
    Append one timestamped line to {domain}_YYYY-MM-DD.log.
    domain: one of rag, memory, webui, prompt, headless, backend.
    No-op if debug_logs_enabled is False. Silently ignores errors.
    """
    if not is_debug_logging_enabled() or domain not in ALLOWED_DOMAINS:
        return
    try:
        path = get_dated_log_path(domain, "log")
        path.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().isoformat()
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{ts} {message}\n")
    except Exception:
        pass


def append_domain_log_always(domain: str, message: str) -> None:
    """
    Append one timestamped line to {domain}_YYYY-MM-DD.log.
    Respects debug_logs_enabled — no-op when debug logging is off.
    """
    if not is_debug_logging_enabled() or domain not in ALLOWED_DOMAINS:
        return
    try:
        path = get_dated_log_path(domain, "log")
        path.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().isoformat()
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{ts} {message}\n")
    except Exception:
        pass


def append_usage_log(message: str) -> None:
    """Append one line to usage_YYYY-MM-DD.log. NOT gated on debug_logs_enabled.

    The only writer here that ignores that switch, deliberately: this is the
    per-call record of what the instance spent, and a spend record that can be
    turned off in a settings dialog is not a record. It is also the only place
    that shows WHICH lane spent it - a coder run, a sub-agent, a chat turn - so
    an operator can see where the money went without a database.
    """
    try:
        path = get_dated_log_path("usage", "log")
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now().isoformat()} {message}\n")
    except Exception:
        pass


# The most characters one crash entry keeps. An exception can carry whatever failed (a whole
# response body), and one entry must not fill the disk: the first three quarters hold the
# trace, the last quarter the end of the message.
_CRASH_ENTRY_MAX = 64_000


def _cut_middle(text: str, limit: int, total: int, whole_lines: bool = False) -> str:
    """``whole_lines``: the tail begins at a line break (without one there is no tail)."""
    if len(text) <= limit:
        return text
    head = limit * 3 // 4
    tail = text[head - limit:]
    if whole_lines:
        # From the character before it: a tail that begins right behind a break is whole.
        tail = text[head - limit - 1:].partition("\n")[2]
    return f"{text[:head]}\n[... the middle of {total} characters is left out ...]\n{tail}"


def append_crash_log(label: str, text: str) -> Optional[Path]:
    """Append one '--- <timestamp> (<label>) ---' block to crash_YYYY-MM-DD.log.

    THE writer for the dated crash log; call sites must not hand-roll the
    open/mkdir/format themselves (a guard test pins this - two lanes already
    had byte-similar copies before this existed). Credentials written in a form the
    approval dialog knows (``arg_preview.redact``: ``api_key=``, a Bearer header, a URL's
    password, ...) are masked, and an entry keeps at most _CRASH_ENTRY_MAX
    characters. NOT gated on debug_logs_enabled: crash evidence a settings switch can turn off is not
    evidence - same polarity as append_usage_log above, and the same standing
    exception docs/DEBUGGING.md already documents for crash_*.log. Returns the
    path so a UI lane can tell the user where the traceback went, or None if
    even logging failed (never raises; a broken crash writer must not add a
    second crash).
    """
    try:
        # Cut once before the masking too: its patterns take seconds on 20 MB. At a line
        # break, or the tail could begin inside a value whose name was cut away.
        total = len(text)
        text = redact(_cut_middle(text, 16 * _CRASH_ENTRY_MAX, total, whole_lines=True))[0]
        text = _cut_middle(text, _CRASH_ENTRY_MAX, total)
        path = get_dated_log_path("crash", "log")
        path.parent.mkdir(parents=True, exist_ok=True)
        # A name from the file system can hold a lone surrogate, which UTF-8 cannot write.
        with open(path, "a", encoding="utf-8", errors="backslashreplace") as f:
            f.write(f"\n--- {datetime.now().isoformat()} ({label}) ---\n")
            f.write(text if text.endswith("\n") else text + "\n")
        return path
    except Exception:
        return None


def install_thread_excepthook() -> None:
    """Route uncaught background-thread exceptions into crash_YYYY-MM-DD.log.

    CPython's default threading.excepthook prints to stderr and returns: the
    thread dies, the process lives, and in a terminal lane the only record
    scrolls away - no log file, nothing in the UI. (Live case: a thread killed
    by CPython bpo-15108 left its traceback nowhere on disk.) This hook writes
    the same traceback through append_crash_log first, then delegates to the
    hook that was installed before it, so stderr behavior and any hook an
    embedder installed earlier are preserved. SystemExit is not logged (the
    default hook ignores it as a routine thread exit; delegation keeps that).
    Idempotent - installing twice keeps one hook.
    """
    import threading

    if getattr(threading.excepthook, "_vaf_crash_hook", False):
        return
    prev = threading.excepthook

    def _vaf_thread_excepthook(args) -> None:
        try:
            if args.exc_type is not SystemExit:
                import traceback
                name = args.thread.name if args.thread is not None else "<unknown>"
                text = "".join(traceback.format_exception(
                    args.exc_type, args.exc_value, args.exc_traceback))
                append_crash_log(f"uncaught in thread {name}", text)
        except Exception:
            pass  # logging must never raise; the delegation below still runs
        prev(args)

    _vaf_thread_excepthook._vaf_crash_hook = True
    threading.excepthook = _vaf_thread_excepthook


def log_attachment(event: str, **kwargs) -> None:
    """
    Attachment diagnostic log → attach_YYYY-MM-DD.log when debug_logs_enabled.
    Helps diagnose why specific PDFs fail to be seen by the agent.
    GC deletes old log files automatically (gc_max_age_hours config).

    Usage:
        log_attachment("FILE_RECEIVED", session="xxx", name="foo.pdf", size_bytes=1234567)
        log_attachment("EXTRACT_DONE", name="foo.pdf", content_len=450, preview="### PDF: foo...")
        log_attachment("SAVE_OK", session="xxx", docs=1)
        log_attachment("AGENT_SEES", session="xxx", docs=1, names=["foo.pdf"])
    """
    if not is_debug_logging_enabled():
        return
    try:
        path = get_dated_log_path("attach", "log")
        path.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().isoformat()
        parts = [f"{k}={v!r}" for k, v in kwargs.items()]
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{ts} [{event}] {' '.join(parts)}\n")
    except Exception:
        pass


def append_domain_log_block(domain: str, first_line: str, rest_lines: Optional[List[str]] = None) -> None:
    """
    Append a timestamped first line and optional continuation lines (indented, no extra timestamp).
    Use for multi-line blocks (e.g. full system prompt dump) into {domain}_YYYY-MM-DD.log.
    No-op if debug_logs_enabled is False.
    """
    if not is_debug_logging_enabled() or domain not in ALLOWED_DOMAINS:
        return
    try:
        path = get_dated_log_path(domain, "log")
        path.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().isoformat()
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{ts} {first_line}\n")
            for line in rest_lines or []:
                f.write(f"    {line}\n")
    except Exception:
        pass


# Seed the first event of each timeline file links to (there is no prior hash to chain
# from). Versioned so a chain's origin identifies the format that wrote it; files from
# builds before the versioned seed start with bare "GENESIS" and must keep verifying
# (see _verify_chain in vaf/api/logs_routes.py).
TIMELINE_CHAIN_SEED = "GENESIS:4ad9c39d"
LEGACY_CHAIN_SEED = "GENESIS"


def _timeline_prev_hash(path: Path) -> str:
    """Return the hash of the last event in the timeline JSONL file, or the chain seed if empty/missing."""
    try:
        if not path.exists():
            return TIMELINE_CHAIN_SEED
        with open(path, "rb") as f:
            # Seek to last non-empty line efficiently
            f.seek(0, 2)
            size = f.tell()
            if size == 0:
                return TIMELINE_CHAIN_SEED
            # Walk backwards to find the last newline
            pos = size - 1
            while pos > 0:
                f.seek(pos)
                ch = f.read(1)
                if ch == b"\n" and pos < size - 1:
                    break
                pos -= 1
            f.seek(pos + 1 if pos > 0 else 0)
            last_line = f.read().decode("utf-8", errors="replace").strip()
        if not last_line:
            return TIMELINE_CHAIN_SEED
        obj = json.loads(last_line)
        return obj.get("hash", TIMELINE_CHAIN_SEED)
    except Exception:
        return TIMELINE_CHAIN_SEED


def _timeline_hash(event_dict: Dict[str, Any]) -> str:
    """SHA-256 of the canonical JSON representation of the event (excluding the 'hash' field)."""
    payload = {k: v for k, v in event_dict.items() if k != "hash"}
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# Whose turn is being logged. One agent object serves many queued turns, so the
# answer cannot be an attribute the log reads from somewhere - it has to travel
# with the turn. Set once where identity is bound (vaf/core/identity_binding.py)
# and read here, so a writer does not have to know it and cannot forget it:
# eight places write timeline events and exactly ONE of them passed a scope,
# which is why a timeline could not be read per user at all.
#
# Fail direction, deliberately: an unset context stamps nothing, so a record is
# UNATTRIBUTED rather than attributed to whoever ran last. A bare thread starts
# with an empty context, so a lane that spawns one binds inside it or accepts
# unattributed records - the wrong name on an audit line is far worse than no
# name.
_log_scope_ctx: ContextVar[str] = ContextVar("vaf_log_scope", default="")


def set_log_scope(scope: Optional[str]) -> None:
    """Bind the scope every later log line in this turn is stamped with.

    Unconditional, including None or "": a turn that carries no identity must
    CLEAR the previous one rather than inherit it.
    """
    try:
        _log_scope_ctx.set(str(scope or ""))
    except Exception:
        pass


def current_log_scope() -> str:
    """The scope bound to this turn, or "" when nothing is bound."""
    try:
        return str(_log_scope_ctx.get() or "")
    except Exception:
        return ""


def log_timeline_event(event_type: str, **kwargs) -> None:
    """
    Append one JSONL event to timeline_YYYY-MM-DD.jsonl when debug_logs_enabled.
    Each event carries a SHA-256 hash chain: prev_hash → hash — enables tamper detection.

    event_type: 'tool_start' | 'tool_end' | 'subagent_start' | 'subagent_end' | 'thinking_run'
                | 'ww_train_start' | 'ww_train_end' (Whare Wananga tool-training runs, paired by run_id)
    kwargs: tool, call_id, session, scope, args, status, duration_s, result, task_id, agent_type, run_id, ...
            Pass _ts='2026-...' to override the event timestamp (e.g. for historical thinking runs).
    """
    if not is_debug_logging_enabled():
        return
    try:
        ts_override: Optional[str] = kwargs.pop("_ts", None)
        path = get_dated_log_path("timeline", "jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        prev_hash = _timeline_prev_hash(path)
        event: Dict[str, Any] = {
            "ts": ts_override or datetime.now().isoformat(),
            "type": event_type,
            "prev_hash": prev_hash,
        }
        event.update(kwargs)
        # Stamp whose turn this was when the caller did not say. BEFORE the hash:
        # _timeline_hash covers every field except `hash` itself and the reader
        # recomputes it, so a field added afterwards would break the chain and
        # paint the audit badge red on a file nobody touched.
        if not event.get("scope"):
            scope = current_log_scope()
            if scope:
                event["scope"] = scope
        event["hash"] = _timeline_hash(event)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")
    except Exception:
        pass


def log_thinking_run(
    run_id: str,
    scope_key: str,
    started_at: str,
    ended_at: str,
    duration_seconds: float,
    messages: List[Dict[str, Any]],
) -> None:
    """
    Append a thinking-mode run to logs/vaf_think.log when debug_logs_enabled.
    One log file for all users; each run gets a separator block with run metadata
    and a human-readable summary of what the agent did.
    """
    if not is_debug_logging_enabled():
        return
    try:
        ts = datetime.now().isoformat()

        lines: list[str] = []
        lines.append(f"{'=' * 80}")
        lines.append(f"[THINKING RUN] {ts}")
        lines.append(f"  run_id:    {run_id}")
        lines.append(f"  user:      {scope_key}")
        lines.append(f"  started:   {started_at}")
        lines.append(f"  ended:     {ended_at}")
        lines.append(f"  duration:  {duration_seconds:.1f}s")
        lines.append(f"  turns:     {len([m for m in messages if isinstance(m, dict) and m.get('role') == 'assistant'])}")
        lines.append("")

        # Log each message in a readable format
        for msg in messages or []:
            if not isinstance(msg, dict):
                continue
            role = msg.get("role", "?")
            content = (msg.get("content") or "").strip()
            tool_calls = msg.get("tool_calls") or []

            if role == "system":
                # Skip system prompt (too long), just note it
                lines.append(f"  [{role}] (system prompt, {len(content)} chars)")
            elif role == "user":
                # Truncate long user prompts
                preview = content[:300] + "..." if len(content) > 300 else content
                lines.append(f"  [{role}] {preview}")
            elif role == "assistant":
                if tool_calls:
                    tools_str = ", ".join(str(t) for t in tool_calls)
                    lines.append(f"  [{role}] Tools: {tools_str}")
                if content and content != "(no content)":
                    preview = content[:500] + "..." if len(content) > 500 else content
                    lines.append(f"  [{role}] {preview}")
                elif not tool_calls:
                    lines.append(f"  [{role}] (no content)")
            elif role == "tool":
                # Tool results – just note them briefly
                preview = content[:200] + "..." if len(content) > 200 else content
                lines.append(f"  [{role}] {preview}")

        lines.append("")

        path = get_dated_log_path("vaf_think", "log")
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

        log_timeline_event(
            "thinking_run",
            _ts=started_at,
            run_id=run_id,
            scope=scope_key,
            ended_at=ended_at,
            duration_s=round(duration_seconds, 2),
        )
    except Exception:
        pass
