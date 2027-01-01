# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
VAF Garbage Collector – periodic cleanup of temporary files, logs, and cache.

Runs as a daemon thread every gc_interval_hours (default 12).
- Log files: use dated names (basename_YYYY-MM-DD.{log,txt,jsonl} -- jsonl covers the timeline).
  GC deletes any such file whose date in the filename is older than gc_max_age_hours (default 48).
  EXCEPT security logs (security_events_<date>.jsonl, security_<date>.log): they are an audit
  trail and are kept for security_log_retention_days (default 14) instead.
- Temp files: deletes by mtime (older than gc_max_age_hours).
- Cache dir: deletes by mtime. Thinking sessions: deleted by thinking_gc_hours.
- Thinking run logs (thinking_mode_logs/**/*.json): deleted by mtime (gc_max_age_hours).
- Session context dirs (~/.vaf/main/sessions/<id>/, and ~/.vaf/main/conversations/<key>/ for an
  agent room's turn): one accumulates per chat and per room and account; deleted by the
  newest-file mtime (gc_max_age_hours), skipping the currently-live one. A room's store is
  kept while its room exists and is not closed, and ages out like a chat's after that.
  NAMED BOUNDARY: ~/.vaf/main/folders/ is never collected. It holds one small store per account
  and folder an agent without a chat was started in, and an age limit would empty the memory of an
  application's agent that is asked once a week.
- Deleted chats: removed for good once `deleted_chats_keep_days` are over (vaf/core/deleted_chats.py).
  The one step that runs with gc_enabled off too: the person was told when the chat goes, and that
  does not depend on a switch for log files.
Controlled via config: gc_enabled, gc_interval_hours, gc_max_age_hours, thinking_gc_hours,
security_log_retention_days.
"""

import gzip
import json
import logging
import re
import shutil
import tempfile
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, Optional

logger = logging.getLogger("vaf.gc")

# Pattern for dated log files: basename_YYYY-MM-DD.{log,txt,jsonl} (jsonl covers timeline_*.jsonl).
# GC deletes files whose date in the name is older than gc_max_age_hours.
DATED_LOG_PATTERN = re.compile(r"^(.+)_(\d{4}-\d{2}-\d{2})\.(log|txt|jsonl)$", re.IGNORECASE)

# Security logs live in the same directory and follow the same dated-name convention, so
# the pattern above matches them too - which is how the audit trail came to be deleted
# every 48 hours without anyone noticing (deletion looks exactly like "nothing happened").
# They are recognised by name and kept for security_log_retention_days instead. The two
# basenames come from vaf/core/security_events.py, which writes a structured .jsonl and a
# human-readable .log side by side.
SECURITY_LOG_BASENAMES = ("security_events", "security")


def is_security_log(name: str) -> bool:
    """True for a dated security log file (audit trail, longer retention)."""
    m = DATED_LOG_PATTERN.match(name)
    return bool(m) and m.group(1).lower() in SECURITY_LOG_BASENAMES

# Temp-file prefixes used by VAF (see tempfile calls across the codebase).
VAF_TEMP_PREFIXES = ("vaf_",)

# Default config values.
_DEFAULT_ENABLED = True
_DEFAULT_INTERVAL_HOURS = 12
_DEFAULT_MAX_AGE_HOURS = 48


def _room_still_open(store_name: str) -> bool:
    """Whether a conversation store's room still exists and is not closed (its folder name is
    the conversation key). Never raises; an answer it cannot give keeps the store."""
    try:
        from vaf.core.a2a.room import conversation_room_open
        return conversation_room_open(store_name)
    except Exception:
        return True


class GarbageCollector:
    """Singleton garbage collector that periodically removes stale temp files."""

    _instance = None
    _lock = threading.Lock()

    def __init__(self):
        self._timer: threading.Timer | None = None
        self._running = False

    @classmethod
    def get_instance(cls) -> "GarbageCollector":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    # ------------------------------------------------------------------ #
    #  Public API                                                         #
    # ------------------------------------------------------------------ #

    def start(self):
        """Start the periodic GC timer. Safe to call multiple times."""
        if not self._is_enabled():
            logger.info("[GC] Garbage collector disabled in config; only deleted chats are removed "
                        "when their time is over")
        if self._running:
            return
        self._running = True
        # Run first collection immediately, then schedule recurring.
        threading.Thread(target=self._initial_run, daemon=True).start()
        logger.info(
            "[GC] Started (interval=%dh, max_age=%dh)",
            self._interval_hours(),
            self._max_age_hours(),
        )

    def stop(self):
        """Cancel the timer."""
        self._running = False
        if self._timer:
            self._timer.cancel()
            self._timer = None

    def run_now(self) -> Dict[str, int]:
        """Run a collection cycle immediately. Returns stats dict."""
        return self._collect()

    # ------------------------------------------------------------------ #
    #  Scheduling                                                         #
    # ------------------------------------------------------------------ #

    def _initial_run(self):
        try:
            stats = self._scheduled()
            logger.info("[GC] Initial collection: %s", stats)
        except Exception as exc:
            logger.error("[GC] Initial collection failed: %s", exc)
        self._schedule_next()

    def _schedule_next(self):
        if not self._running:
            return
        interval_sec = self._interval_hours() * 3600
        self._timer = threading.Timer(interval_sec, self._tick)
        self._timer.daemon = True
        self._timer.start()

    def _tick(self):
        try:
            stats = self._scheduled()
            logger.info("[GC] Collection complete: %s", stats)
            
            # Audit log notification
            try:
                from vaf.core.user_notifications import append_notification
                from vaf.core.config import get_local_admin_scope_id
                
                deleted = stats.get("deleted", 0)
                freed = stats.get("freed_bytes", 0) / (1024 * 1024)
                sessions = stats.get("thinking_sessions_deleted", 0)
                
                if deleted > 0 or sessions > 0:
                    append_notification(
                        user_scope_id=str(get_local_admin_scope_id()),
                        kind="system",
                        title="System cleanup finished",
                        status="success",
                        summary=f"Deleted {deleted} files and {sessions} old thinking sessions. Freed {freed:.1f} MB."
                    )
            except Exception:
                pass
                
        except Exception as exc:
            logger.error("[GC] Collection failed: %s", exc)
        self._schedule_next()

    # ------------------------------------------------------------------ #
    #  Collection logic                                                   #
    # ------------------------------------------------------------------ #

    def _scheduled(self) -> Dict[str, int]:
        """One round of the timer: everything, or with gc_enabled off the deleted chats alone."""
        if self._is_enabled():
            return self._collect()
        stats: Dict[str, int] = {"errors": 0}
        self._clean_deleted_chats(stats)
        return stats

    def _collect(self) -> Dict[str, int]:
        cutoff = datetime.now() - timedelta(hours=self._max_age_hours())
        stats: Dict[str, int] = {"deleted": 0, "freed_bytes": 0, "errors": 0, "thinking_sessions_deleted": 0}

        self._clean_deleted_chats(stats)
        self._clean_log_files(cutoff, stats)
        self._clean_temp_files(cutoff, stats)
        self._clean_cache_dir(cutoff, stats)
        self._clean_old_thinking_sessions(stats)
        self._clean_old_thinking_run_logs(cutoff, stats)
        self._clean_subagent_debug_logs(cutoff, stats)
        self._clean_old_session_persistence(cutoff, stats)

        return stats

    # -- Deleted chats whose time is over ---------------------------------

    def _clean_deleted_chats(self, stats: Dict[str, int]) -> None:
        try:
            from vaf.core import deleted_chats
            from vaf.core.session import SessionManager
            stats["deleted_chats_removed"] = deleted_chats.purge(SessionManager())
        except Exception as exc:
            logger.warning("[GC] Deleted chats were not cleaned up: %s", type(exc).__name__)
            stats["errors"] += 1

    # -- Old thinking-mode sessions (by age) -----------------------------

    def _clean_old_thinking_sessions(self, stats: Dict[str, int]) -> None:
        """Delete thinking-mode sessions older than thinking_gc_hours."""
        try:
            from vaf.core.session import SessionManager
            from vaf.core.config import Config
        except Exception:
            return
        hours = 12
        try:
            hours = int(Config.get("thinking_gc_hours", 12) or 12)
        except (TypeError, ValueError):
            pass
        cutoff = datetime.now() - timedelta(hours=hours)
        sm = SessionManager()
        for filepath in list(sm.storage_dir.glob("*.json")) + list(sm.storage_dir.glob("*.json.gz")):
            sid = filepath.name.split(".")[0]
            try:
                # The one reader outside session.py; it goes through the store's own
                # seam so encrypted records stay readable here (and a future format
                # change is not missed by exactly this loop).
                data = sm._read_session_file(filepath)
                if (data.get("metadata") or {}).get("source") != "thinking":
                    continue
                updated = data.get("updated_at") or data.get("created_at") or ""
                if not updated:
                    continue
                try:
                    # Parse ISO datetime (use first 19 chars for naive YYYY-MM-DDTHH:MM:SS)
                    updated_dt = datetime.fromisoformat(updated[:19])
                except Exception:
                    continue
                # A chat with a message that waits for the person stays until they decided.
                if updated_dt < cutoff and not sm.has_waiting_drafts(sid):
                    sm.delete(sid, for_good=True)
                    stats["thinking_sessions_deleted"] = stats.get("thinking_sessions_deleted", 0) + 1
                    logger.debug("[GC] Deleted old thinking session %s", sid)
            except Exception as exc:
                logger.debug("[GC] Skip session %s: %s", sid, exc)

    # -- Thinking-mode run log JSONs (Platform.vaf_dir/thinking_mode_logs/**/*.json) --

    def _clean_old_thinking_run_logs(self, cutoff: datetime, stats: Dict[str, int]) -> None:
        """Delete thinking-mode run log JSONs older than gc_max_age_hours (by mtime)."""
        try:
            from vaf.core.platform import Platform
            log_dir = Platform.vaf_dir() / "thinking_mode_logs"
        except Exception:
            return
        if not log_dir.exists():
            return
        try:
            for entry in log_dir.rglob("*.json"):
                if entry.is_file():
                    self._delete_if_old(entry, cutoff, stats)
        except PermissionError:
            stats["errors"] += 1

    # -- Sub-agent debug session directories (logs/debug/**/) ----------------

    def _clean_subagent_debug_logs(self, cutoff: datetime, stats: Dict[str, int]) -> None:
        """Delete sub-agent debug session directories older than gc_max_age_hours (by mtime).

        Covers logs/debug/{agent_type}/{session_id}/ folders created by the subagent
        debug logger. Each session is a directory; we remove the whole directory when its
        mtime is older than cutoff.
        """
        try:
            from vaf.core.log_helper import get_app_log_dir
            debug_dir = get_app_log_dir() / "debug"
        except Exception:
            return
        if not debug_dir.exists():
            return
        try:
            for agent_dir in debug_dir.iterdir():
                if not agent_dir.is_dir():
                    continue
                for session_dir in agent_dir.iterdir():
                    if not session_dir.is_dir():
                        continue
                    self._delete_dir_if_old(session_dir, cutoff, stats)
        except PermissionError:
            stats["errors"] += 1

    # -- Per-session main-agent context dirs (~/.vaf/main/sessions/<id>/) -----

    def _clean_old_session_persistence(self, cutoff: datetime, stats: Dict[str, int]) -> None:
        """Delete per-session main-agent context dirs (`~/.vaf/main/sessions/<id>/`, and
        the conversations of their own an agent room's turn keeps, `~/.vaf/main/conversations/<key>/`)
        whose newest file is older than cutoff. One accumulates per chat and per room and
        account. Uses the NEWEST file mtime (not the directory mtime, which a file rewrite does
        not bump) so an actively-updated store is never deleted, and skips the currently-live
        one as a second safeguard.
        """
        try:
            from vaf.core.main_persistence import (CONVERSATIONS_DIR, SESSIONS_DIR,
                                                   MainPersistenceManager, store_dir)
            from vaf.core.subagent_ipc import get_current_conversation_id, get_current_session_id
            live = {SESSIONS_DIR: get_current_session_id(),
                    CONVERSATIONS_DIR: get_current_conversation_id()}
        except Exception:
            return
        for folder, live_key in live.items():
            sessions_dir = store_dir() / folder
            if not sessions_dir.exists():
                continue
            active_name = MainPersistenceManager._safe_session_dir(live_key) if live_key else None
            # A room's working memory is the room's while the room is open, however long it
            # has been quiet: an idle weekend must not cost an open room its tasks and notes.
            # Only once its room is closed or gone does it age out like a chat's store.
            # Decided here, not where a room is deleted: that can be a terminal (`vaf a2a`).
            keep = _room_still_open if folder == CONVERSATIONS_DIR else None
            self._clean_context_dirs(sessions_dir, active_name, cutoff, stats, keep=keep)

    def _clean_context_dirs(self, sessions_dir: Path, active_name: Optional[str],
                            cutoff: datetime, stats: Dict[str, int], *, keep=None) -> None:
        try:
            for sdir in sessions_dir.iterdir():
                if not sdir.is_dir() or sdir.name == active_name:
                    continue
                if keep is not None and keep(sdir.name):
                    continue
                try:
                    files = [f for f in sdir.rglob("*") if f.is_file()]
                    newest_ts = max((f.stat().st_mtime for f in files), default=sdir.stat().st_mtime)
                    if datetime.fromtimestamp(newest_ts) < cutoff:
                        size = sum(f.stat().st_size for f in files)
                        shutil.rmtree(sdir, ignore_errors=True)
                        stats["deleted"] += 1
                        stats["freed_bytes"] += size
                        logger.debug("[GC] Deleted old session context %s (%d bytes)", sdir.name, size)
                except Exception:
                    stats["errors"] += 1
        except PermissionError:
            stats["errors"] += 1

    # -- Log files (dated names: basename_YYYY-MM-DD.log / .txt) -------------

    def _clean_log_files(self, cutoff: datetime, stats: Dict[str, int]):
        try:
            from vaf.core.log_helper import get_app_log_dir
            log_dir = get_app_log_dir()
        except Exception:
            return
        if not log_dir.exists():
            return
        try:
            try:
                from vaf.core.config import Config
                _days = int(Config.get("security_log_retention_days", 14) or 14)
            except Exception:
                _days = 14
            security_cutoff = datetime.now() - timedelta(days=max(1, _days))
            for entry in log_dir.iterdir():
                if not entry.is_file():
                    continue
                m = DATED_LOG_PATTERN.match(entry.name)
                if m:
                    # An audit trail outlives ordinary logs; same directory, different rule.
                    limit = security_cutoff if is_security_log(entry.name) else cutoff
                    self._delete_log_if_date_old(entry, limit, stats)
        except PermissionError:
            stats["errors"] += 1

    @staticmethod
    def _delete_log_if_date_old(filepath: Path, cutoff: datetime, stats: Dict[str, int]):
        """Delete a dated log file if the date in its name is before cutoff."""
        try:
            if not filepath.is_file():
                return
            m = DATED_LOG_PATTERN.match(filepath.name)
            if not m:
                return
            date_str = m.group(2)
            file_date = datetime.strptime(date_str, "%Y-%m-%d")
            if file_date >= cutoff:
                return
            size = filepath.stat().st_size
            filepath.unlink()
            stats["deleted"] += 1
            stats["freed_bytes"] += size
            logger.debug("[GC] Deleted dated log %s (%d bytes)", filepath, size)
        except Exception as exc:
            logger.debug("[GC] Failed to delete %s: %s", filepath, exc)
            stats["errors"] += 1

    # -- System temp files -----------------------------------------------

    def _clean_temp_files(self, cutoff: datetime, stats: Dict[str, int]):
        temp_dir = Path(tempfile.gettempdir())
        if not temp_dir.exists():
            return
        try:
            for entry in temp_dir.iterdir():
                if not any(entry.name.startswith(p) for p in VAF_TEMP_PREFIXES):
                    continue
                if entry.is_file():
                    self._delete_if_old(entry, cutoff, stats)
                elif entry.is_dir():
                    self._delete_dir_if_old(entry, cutoff, stats)
        except PermissionError:
            stats["errors"] += 1

    # -- Cache directory --------------------------------------------------

    def _clean_cache_dir(self, cutoff: datetime, stats: Dict[str, int]):
        try:
            from vaf.core.platform import Platform
            cache_dir = Platform.cache_dir()
        except Exception:
            return
        if not cache_dir.exists():
            return
        try:
            for entry in cache_dir.rglob("*"):
                if entry.is_file():
                    self._delete_if_old(entry, cutoff, stats)
        except PermissionError:
            stats["errors"] += 1

    # ------------------------------------------------------------------ #
    #  Helpers                                                            #
    # ------------------------------------------------------------------ #

    @staticmethod
    def _delete_if_old(filepath: Path, cutoff: datetime, stats: Dict[str, int]):
        try:
            if not filepath.is_file():
                return
            mtime = datetime.fromtimestamp(filepath.stat().st_mtime)
            if mtime < cutoff:
                size = filepath.stat().st_size
                filepath.unlink()
                stats["deleted"] += 1
                stats["freed_bytes"] += size
                logger.debug("[GC] Deleted %s (%d bytes)", filepath, size)
        except Exception as exc:
            logger.debug("[GC] Failed to delete %s: %s", filepath, exc)
            stats["errors"] += 1

    @staticmethod
    def _delete_dir_if_old(dirpath: Path, cutoff: datetime, stats: Dict[str, int]):
        try:
            if not dirpath.is_dir():
                return
            mtime = datetime.fromtimestamp(dirpath.stat().st_mtime)
            if mtime < cutoff:
                size = sum(f.stat().st_size for f in dirpath.rglob("*") if f.is_file())
                shutil.rmtree(dirpath, ignore_errors=True)
                stats["deleted"] += 1
                stats["freed_bytes"] += size
                logger.debug("[GC] Deleted dir %s (%d bytes)", dirpath, size)
        except Exception as exc:
            logger.debug("[GC] Failed to delete dir %s: %s", dirpath, exc)
            stats["errors"] += 1

    # ------------------------------------------------------------------ #
    #  Config helpers                                                     #
    # ------------------------------------------------------------------ #

    @staticmethod
    def _is_enabled() -> bool:
        try:
            from vaf.core.config import Config
            return bool(Config.get("gc_enabled", _DEFAULT_ENABLED))
        except Exception:
            return _DEFAULT_ENABLED

    @staticmethod
    def _interval_hours() -> int:
        try:
            from vaf.core.config import Config
            return int(Config.get("gc_interval_hours", _DEFAULT_INTERVAL_HOURS))
        except Exception:
            return _DEFAULT_INTERVAL_HOURS

    @staticmethod
    def _max_age_hours() -> int:
        try:
            from vaf.core.config import Config
            return int(Config.get("gc_max_age_hours", _DEFAULT_MAX_AGE_HOURS))
        except Exception:
            return _DEFAULT_MAX_AGE_HOURS
