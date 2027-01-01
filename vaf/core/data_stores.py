# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Where VAF keeps what it keeps: one list, read by everything that has to know.

VAF writes into five places on disk, and which of them holds what grew file by file:

- ``app``: ``Config.APP_DIR`` (``~/.vaf``, or ``$VAF_CONFIG_DIR`` in Docker mode) - the
  config, the machine key, the per-user identity folders.
- ``vaf``: ``Platform.vaf_dir()`` (``~/.vaf`` always) - chats, automations, skills, rooms,
  the SSH and FTP folders. On a normal install the same directory as ``app``.
- ``data``: ``Platform.data_dir()`` - the keyring and the other encrypted stores, the
  message, mail, calendar and contact databases.
- ``config``: ``Platform.config_dir()`` - the tool grants per account.
- ``projects``: ``Documents/VAF_Projects`` - the people's own working folders.

Before this list, the answer to "what has to be backed up?" lived as half-copies in three
places (the at-rest migration's tree list, ``vaf secure status``, a cleanup script), and a
measured inventory found 19 statements in the docs that no longer matched the code. Now
each top-level entry of each root is classified once, here:

- ``KEY``: key material. Without it the ciphertext beside it is noise.
- ``DATA``: what people made or decided; irreplaceable.
- ``RECREATABLE``: comes back by signing in or pairing again, at a cost worth avoiding
  (the WhatsApp link, the TLS authority browsers trust).
- ``AUDIT``: the security event log - a record, not a cache.
- ``DERIVED``: caches and indexes VAF rebuilds on its own.
- ``RUNTIME``: locks, pids, queues and markers of a running process. Restoring them would
  replay or confuse work, not recover it.
- ``LOG``: diagnostics.
- ``INSTALL``: part of the installation that an installer put into a root (the portable
  Node.js). Not backed up, and a restore leaves it where it is: the backup's machine may not
  have had it, and without it the web UI does not start.
- ``NEVER``: must not leave the machine in a backup (the recovery note: a plaintext key).

A backup takes ``KEY``, ``DATA``, ``RECREATABLE`` and ``AUDIT`` (``BACKED_UP``). An entry
on disk that this list does not know is reported, never silently taken or dropped: the
owner sees it, and a test fails when the code joins a new literal name onto a root
without a row here (tests/test_data_stores.py).

Two more columns say how a store is protected at rest, and the at-rest sweep
(vaf/core/at_rest_migration.py) reads them on every start:

- ``sealed``: the files its writer puts through the encrypted seam (vaf/core/data_files.py),
  as globs relative to the root. The sweep encrypts what is still plaintext there and turns
  plaintext reads off once none is left; the key probe in data_files looks there for
  existing ciphertext before it would mint a key. These used to be two hand lists that had
  drifted apart: archived chats, word suggestions and the rooms were in neither or one.
- ``harden``: made owner-only on every start (directories 0700, files 0600). For the stores
  whose writers do not read through the encrypted seam (plain ``json.load``/``json.dump``),
  so encrypting them would lock their own loaders out; modes are the half that applies to
  them today. The list once hardened a folder no code writes while the real one sat open.

``account`` says whose an entry is (`ACCOUNT_KINDS`), and so what the end of an account has to
do about it (vaf/core/account_end.py). Every row has to answer: the folders kept by name were
found by the next account of that name for as long as no list said they were.

A last column says whether the agent's file tools may READ a store: ``agent_readable``.
Every state root is refused to them for reads as well as writes (`is_vaf_state` with
``mode="read"``); the rows set here are the exceptions, the only folders a tool hands the
model a path into (see `is_vaf_state`).

What is not a file: Postgres, the Docker volumes of the sandbox environments and the
personal browsers, and OS keyring entries. ``EXTERNAL`` names them; the backup engine
reads each with its own tool.

NAMED BOUNDARY: the desktop window's browser storage (``.vaf_webview`` beside the code,
vaf/harness/desktop_window.py) is not a root here: the window's size and the web login, which
signing in again recreates. The list itself is not on the facade: the stores are VAF's own;
an embedder's application keeps its own, and no embedder has asked for a shared registry. One
question over it is: `is_vaf_state` (``vaf.is_vaf_state``), which every surface that writes a file on
someone else's behalf asks before it writes, VAF's file tools first among them. A
third-party write tool needs the same answer and had nothing to ask.
"""
from __future__ import annotations

import fnmatch
import os
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

KEY = "key"
DATA = "data"
RECREATABLE = "recreatable"
AUDIT = "audit"
DERIVED = "derived"
RUNTIME = "runtime"
LOG = "log"
INSTALL = "install"
NEVER = "never"

BACKED_UP = frozenset({KEY, DATA, RECREATABLE, AUDIT})
KINDS = frozenset({KEY, DATA, RECREATABLE, AUDIT, DERIVED, RUNTIME, LOG, INSTALL, NEVER})

# `Store.account`. A pattern below another one answers for itself (`users/*/whatsapp` is a
# login inside `users`, which is kept by name).
ACCOUNT_KINDS = frozenset({
    "none",     # the installation's (the machine owner's unscoped data included), or a record
    "scope",    # entries named after the account's scope (projects: `account_names.account_key`)
    "name",     # entries named after the account's name
    "rows",     # one store for all, an account's entries inside
    "chats",    # belongs to a chat, and the chat to an account
    "access",   # logins, keys, grants: they end with the account whatever happens to its data
    "ages",     # short-lived: written and consumed by running work, or rotated
})


@dataclass(frozen=True)
class Store:
    root: str
    pattern: str          # fnmatch on the entry's path relative to the root, "/"-separated
    kind: str
    owner: str
    account: str          # whose an entry is, and so what happens to it when an account ends
    note: str = ""
    sealed: Tuple[str, ...] = ()   # globs relative to the root, written through data_files
    harden: bool = False           # owner-only modes on every start
    agent_readable: bool = False   # the file tools may read it (is_vaf_state mode="read")


def _s(root, pattern, kind, owner, note="", *, account, sealed=(), harden=False,
       agent_readable=False):
    return Store(root, pattern, kind, owner, account, note, tuple(sealed), harden, agent_readable)


STORES: Tuple[Store, ...] = (
    # ── app: Config.APP_DIR ──────────────────────────────────────────────────────
    _s("app", "config.json", DATA, "vaf/core/config.py", "includes the database connection strings",
       account="rows"),
    _s("app", "config.json.lock", RUNTIME, "vaf/core/config.py", account="none"),
    _s("app", "owner_claim.lock", RUNTIME, "vaf/auth/owner_claim.py", account="none"),
    _s("app", "inference_profile.lock", RUNTIME, "vaf/core/inference_profile.py", account="none"),
    _s("app", "secure_store.kek", KEY, "vaf/core/secure_store.py", "the machine key (file backend)",
       account="none"),
    _s("app", "secure_store.kek.where", KEY, "vaf/core/secure_store.py", account="none"),
    _s("app", "secure_store.kek.lock", RUNTIME, "vaf/core/secure_store.py", account="none"),
    _s("app", "data_keys.established", KEY, "vaf/core/data_keyring.py", account="none"),
    _s("app", "service.env", KEY, "install.sh", "VAF_MASTER_PASSPHRASE for a server install",
       account="none"),
    _s("app", "config.json.pre-keyring.bak", NEVER, "vaf/core/secure_store.py",
       "a plaintext copy of legacy keys, deleted after the migration", account="none"),
    _s("app", "config.json.bak*", NEVER, "vaf/core/migrations.py", "plaintext legacy copies",
       account="none"),
    _s("app", "compose.env", DERIVED, "vaf/core/service_stack.py", "rewritten from the keyring",
       account="none"),
    _s("app", "users", DATA, "vaf/auth/user_workspace.py",
       "identity, soul, front office profile; WhatsApp logins inside", account="name"),
    _s("app", "users/*/whatsapp", RECREATABLE, "vaf/core/whatsapp_auth.py", account="access"),
    _s("app", "users/*/whatsapp.previous-*", RECREATABLE, "vaf/core/whatsapp_auth.py",
       "a login found under a reused account name, moved aside and never run", account="access"),
    _s("app", "users/*/whatsapp.before-7*", NEVER, "vaf/core/whatsapp_auth.py",
       "the login before Baileys 7 first connects with it, removed once it has", account="access"),
    _s("app", "users/*/whatsapp_avatars", DERIVED, "vaf/core/whatsapp_auth.py", account="access"),
    _s("app", "user_profile_cache", DERIVED, "vaf/memory/rag.py", harden=True, account="scope"),
    _s("app", "tag_links.json", DATA, "vaf/memory/tag_links.py", "each account's own tag links",
       account="rows"),
    _s("app", "compaction_state.json", DERIVED, "vaf/memory/rag.py", account="chats"),
    _s("app", "maintenance", RUNTIME, "vaf/memory/reembed.py",
       "the re-embed status and lock; the journal of an unfinished context state repair "
       "(vaf/core/at_rest_migration.py)", account="none"),
    _s("app", "firewalld_lan.json", DERIVED, "vaf/network/firewall.py", account="none"),
    _s("app", "ufw_sources.json", DERIVED, "vaf/network/firewall.py", account="none"),
    _s("app", "ssl", RECREATABLE, "vaf/network/ssl_utils.py", "browsers trust this authority",
       account="none"),
    _s("app", "tmp", DERIVED, "vaf/tools/search.py", account="ages"),
    # ── vaf: Platform.vaf_dir() ──────────────────────────────────────────────────
    _s("vaf", "sessions", DATA, "vaf/core/session.py", "the chats, encrypted",
       sealed=("sessions/*.json", "sessions/archive/*/*.json",
               "sessions/archive/*/*/*.json"), account="chats"),
    _s("vaf", "sessions/trash", DATA, "vaf/core/deleted_chats.py",
       "deleted chats that can be brought back, by account; removed after deleted_chats_keep_days",
       sealed=("sessions/trash/*/*/*.json",), account="chats"),
    _s("vaf", "context_archive", DERIVED, "vaf/core/context.py", "removed after 14 days",
       sealed=("context_archive/context_*.json",), account="chats"),
    _s("vaf", "handoff_bundles", RUNTIME, "vaf/core/handoff_bundle.py", "kept 7 days",
       sealed=("handoff_bundles/*/*.json",), account="scope"),
    _s("vaf", "subagent_queue", RUNTIME, "vaf/core/subagent_ipc.py",
       sealed=("subagent_queue/*.json", "subagent_queue/task_payloads/*.txt"), account="chats"),
    _s("vaf", "automations", DATA, "vaf/core/automation.py", harden=True, account="scope"),
    _s("vaf", "last_automation_run.json", RUNTIME, "vaf/core/automation.py", account="ages"),
    _s("vaf", "automation_planner", DATA, "vaf/core/automation_planner.py", harden=True,
       account="scope"),
    _s("vaf", "reminders", DATA, "vaf/core/reminders.py", harden=True, account="scope"),
    _s("vaf", "thinking_requests", DATA, "vaf/core/thinking_requests.py",
       "the background run's questions, notices and offers; names and subjects of waiting chats",
       harden=True, account="scope"),
    _s("vaf", "thinking_suggestions", DATA, "vaf/core/thinking_suggestions.py", account="scope"),
    _s("vaf", "thinking_mode_logs", LOG, "vaf/core/thinking_mode.py",
       "the background run's messages, its rung prompts without their findings", harden=True,
       account="scope"),
    _s("vaf", "thinking_notes.db", DERIVED, "vaf/core/thinking_notes.py", account="rows"),
    _s("vaf", "security", DATA, "vaf/core/threat_db.py", "the known-bad hash list", account="none"),
    _s("vaf", "whare_wananga", DATA, "vaf/whare_wananga/store.py", "learned, expensive to relearn",
       account="none"),
    _s("vaf", "whare_wananga_retrain.json", DATA, "vaf/whare_wananga/retrain.py", account="none"),
    _s("vaf", "a2a", DATA, "vaf/core/a2a/store.py", "rooms, pinned peers, seats",
       sealed=tuple(f"a2a/rooms/*/{p}" for p in (
           "room.json", "log/*/*.json", "members/*.json", "cursors/*.json", "tickets/*.json",
           "tickets/spent/*.json")), account="rows"),
    _s("vaf", "a2a/session", RUNTIME, "vaf/core/a2a/session.py", account="chats"),
    _s("vaf", "ssh", DATA, "vaf/core/ssh.py", "each account's key and confirmed servers",
       account="access"),
    _s("vaf", "ftp", DATA, "vaf/core/ftp.py", account="access"),
    _s("vaf", "environments", DATA, "vaf/core/environments.py", "ties volumes to their owners",
       account="rows"),
    _s("vaf", "app_link", DATA, "vaf/core/app_link/devices.py",
       "the paired Veyllo App devices and their outboxes", sealed=("app_link/*.json",),
       account="access"),
    _s("vaf", "app_link_spool", RUNTIME, "vaf/core/app_link/spool.py",
       "files waiting for an absent Veyllo App, kept 7 days", sealed=("app_link_spool/*",),
       account="ages"),
    # [!.]: the agent lane's dot-prefixed .run-*.tmp.json staging files (pathlib's * DOES
    # match a leading dot) are short-lived plaintext by design and swept by their own lane;
    # encrypting one mid-run would crash the browser_use reader holding it.
    _s("vaf", "browser_sessions", RECREATABLE, "vaf/core/browser_interactive.py",
       sealed=("browser_sessions/*/[!.]*.json",), account="access"),
    _s("vaf", "speaker_profiles", DATA, "vaf/core/speaker_id.py", account="scope"),
    _s("vaf", "speaker_confirm", RUNTIME, "vaf/core/speaker_confirm.py", account="scope"),
    _s("vaf", "skills", DATA, "vaf/core/skills_registry.py", agent_readable=True, account="rows"),
    _s("vaf", "workflows", DATA, "vaf/workflows/templates.py", agent_readable=True, account="none"),
    _s("vaf", "autosuggest.json", DERIVED, "vaf/cli/autosuggest.py",
       sealed=("autosuggest.json",), account="none"),
    _s("vaf", "autosuggest.json.lock", RUNTIME, "vaf/cli/autosuggest.py", account="none"),
    _s("vaf", "autosuggest.json.damaged-*", DERIVED, "vaf/cli/autosuggest.py",
       "a word list that cannot be read, kept beside the new one", account="none"),
    _s("vaf", "autosuggest", DERIVED, "vaf/cli/autosuggest.py", sealed=("autosuggest/*.json",),
       account="scope"),
    _s("vaf", "history", DATA, "vaf/cli/history.py", "the terminal's prompt history",
       account="none"),
    _s("vaf", "output", DATA, "vaf/core/platform.py", account="none"),
    # A project's own memory, here when the project is the home folder (vaf/core/persistence.py).
    _s("vaf", "tasks.json", DATA, "vaf/core/persistence.py", account="none"),
    _s("vaf", "codex.md", DATA, "vaf/core/persistence.py", account="none"),
    _s("vaf", "memory.md", DATA, "vaf/core/persistence.py", account="none"),
    _s("vaf", "snapshots", DATA, "vaf/core/snapshot.py", account="none"),
    _s("vaf", "icons", DERIVED, "vaf/tray.py", account="none"),
    _s("vaf", "node", INSTALL, "install.sh",
       "the portable Node.js when the system has none (vaf/core/node_runtime.py)", account="none"),
    _s("vaf", "logs", LOG, "vaf/main.py", harden=True, account="ages"),
    # The files directly in it are an earlier layout's; nothing reads them, and they are
    # working memory all the same.
    _s("vaf", "main", RUNTIME, "vaf/core/main_persistence.py",
       "the working memory of the chats, the agent rooms, and per account and start folder",
       sealed=("main/*.json", "main/*.md", "main/sessions/*/*", "main/conversations/*/*",
               "main/folders/*/*"), account="chats"),
    _s("vaf", "backup_schedule.json", RUNTIME, "vaf/core/backup_schedule.py",
       "when the scheduled backup last ran, and its last error", account="none"),
    _s("vaf", "update_cache.json", RUNTIME, "vaf/core/update_check.py", account="none"),
    _s("vaf", "last_update.json", RUNTIME, "vaf/core/update_check.py", account="none"),
    _s("vaf", "update_result.json", RUNTIME, "vaf/core/update_check.py", account="none"),
    _s("vaf", "update.lock", RUNTIME, "vaf/core/update_check.py", account="none"),
    _s("vaf", "instance.json", RUNTIME, "vaf/core/instance.py", account="none"),
    _s("vaf", "active_sessions.txt", RUNTIME, "vaf/core/agent.py", account="none"),
    _s("vaf", "shutdown.lock", RUNTIME, "vaf/core/agent.py", account="none"),
    _s("vaf", "locks", RUNTIME, "vaf/core/lock_manager.py", account="none"),
    _s("vaf", "service.pid", RUNTIME, "vaf/cli/cmd/service.py", account="none"),
    _s("vaf", "server.pid", RUNTIME, "vaf/core/backend.py", account="none"),
    _s("vaf", "vllm.pid", RUNTIME, "vaf/core/vllm_server.py", account="none"),
    _s("vaf", "web_port", RUNTIME, "vaf/harness/ui_bundle.py",
       "legacy: the port record of the web interface's former server process; nothing writes it",
       account="none"),
    _s("vaf", "sandbox_env_image.lock", RUNTIME, "vaf/core/environment_image.py", account="none"),
    _s("vaf", "browser_jar", RUNTIME, "vaf/core/browser_jar.py",
       "whose state the shared browser holds and who holds it, bound to the container's start",
       account="ages"),
    # ── data: Platform.data_dir() ────────────────────────────────────────────────
    _s("data", "data_keys.enc", KEY, "vaf/core/data_keyring.py", account="none"),
    _s("data", "data_keys.key.json", KEY, "vaf/core/data_keyring.py", account="none"),
    _s("data", "data_keys.recovery.json", KEY, "vaf/core/recovery_kit.py", account="none"),
    _s("data", "*.enc", KEY, "vaf/core/secure_store.py", "the credential stores", account="access"),
    _s("data", "*.key.json", KEY, "vaf/core/secure_store.py", account="none"),
    _s("data", "*.enc.lock", RUNTIME, "vaf/core/secure_store.py", account="none"),
    _s("data", "VAF-BackThisUp.md", NEVER, "vaf/core/recovery_kit.py",
       "the recovery note where there is no Desktop: a plaintext key", account="none"),
    _s("data", "*_oauth_state.json", RUNTIME, "vaf/core/oauth_pkce.py", account="ages"),
    _s("data", "channel_messages.db*", DATA, "vaf/core/channel_message_store.py", account="none"),
    _s("data", "held_files", DATA, "vaf/core/channel_message_store.py",
       "the files of messages waiting for the person's decision, beside each account's database",
       sealed=("held_files/*.bin",), account="none"),
    _s("data", "whatsapp_messages.db*", DATA, "vaf/core/channel_message_store.py", "legacy",
       account="none"),
    _s("data", "email_sync.db*", DATA, "vaf/core/email_sync_store.py", account="none"),
    _s("data", "scopes", DATA, "vaf/mail/store.py", "per account: mail, calendar, messages, contacts",
       sealed=("scopes/*/held_files/*.bin",), account="scope"),
    _s("data", "contacts.json", DATA, "vaf/core/contacts_store.py", account="none"),
    _s("data", "users", DATA, "vaf/core/contacts_store.py", "legacy per-username stores",
       sealed=("users/*/held_files/*.bin",), account="name"),
    _s("data", "users/*/cloud_sync", DERIVED, "vaf/cloud/sync_manifest.py", account="name"),
    _s("data", "users/*/github_activity.json", DERIVED, "vaf/github/activity.py", account="name"),
    _s("data", "workspaces", DATA, "vaf/core/thinking_workspace.py", harden=True, account="scope"),
    _s("data", "spend", DATA, "vaf/core/cost.py", account="scope"),
    _s("data", "ended_accounts.json", DATA, "vaf/core/account_end.py",
       "the deleted accounts, and the folders and chats set aside for them",
       account="none", sealed=("ended_accounts.json",)),
    _s("data", "ended_accounts.json.lock", RUNTIME, "vaf/core/account_end.py", account="none"),
    _s("data", "ended_accounts.json.removing.lock", RUNTIME, "vaf/core/account_end.py", account="none"),
    _s("data", "account_folders.json", DATA, "vaf/core/account_names.py",
       "which account holds which folder name; a damaged one is kept beside it", account="none"),
    _s("data", "account_folders.json.*", RUNTIME, "vaf/core/account_names.py", account="none"),
    _s("data", "keyring_used", RUNTIME, "vaf/core/secure_store.py",
       "true of this machine's keyring, not of another one's", account="none"),
    _s("data", "fx_rates.json", DERIVED, "vaf/core/cost.py", account="none"),
    _s("data", "notifications", RUNTIME, "vaf/core/user_notifications.py", account="scope"),
    _s("data", "thinking_notes.db*", DERIVED, "vaf/core/thinking_notes.py", account="rows"),
    _s("data", "thinking_*.json", RUNTIME, "vaf/core/thinking_mode.py", account="rows"),
    _s("data", "last_interaction.json", RUNTIME, "vaf/core/last_interaction.py", account="rows"),
    _s("data", "messaging_endpoints.json", DATA, "vaf/core/messaging_connections.py",
       account="rows"),
    _s("data", "mcp_servers.json", DATA, "vaf/core/mcp_registry.py", account="none"),
    _s("data", "mcp", DATA, "vaf/core/mcp_registry.py",
       "the folder local MCP servers work in; a server may keep files there", account="none"),
    _s("data", "custom_tools", DATA, "vaf/core/custom_tools_registry.py",
       agent_readable=True, account="rows"),
    _s("data", "cloud_sync_*.db*", DERIVED, "vaf/cloud/sync_worker.py", account="none"),
    _s("data", "github_activity.json", DERIVED, "vaf/github/activity.py", account="none"),
    _s("data", "logs", LOG, "vaf/core/log_helper.py", harden=True, account="ages"),
    _s("data", "logs/security_events_*.jsonl", AUDIT, "vaf/core/security_events.py",
       account="none"),
    _s("data", "logs/security_*.log", AUDIT, "vaf/core/security_events.py", account="none"),
    _s("data", "drafts", DATA, "vaf/core/headless_runner.py", "legacy drafts", account="none"),
    _s("data", "whatsapp_bridge_ipc", RUNTIME, "vaf/core/whatsapp_send.py",
       "requests written there, consumed by vaf/api/whatsapp_bridge.py", account="ages"),
    _s("data", "debug", LOG, "vaf/tools/search.py", account="ages"),
    _s("data", "QtWebEngine", DERIVED, "the desktop window", account="none"),
    _s("data", ".telegram_backfill_done", RUNTIME, "vaf/api/telegram_bridge.py", account="none"),
    _s("data", "backups", NEVER, "vaf/core/backup.py", "backups do not carry backups",
       account="none"),
    # ── config: Platform.config_dir() ────────────────────────────────────────────
    _s("config", "trust", DATA, "vaf/core/trust.py", "the tool grants per account",
       account="access"),
    _s("config", "trust.json*", DATA, "vaf/core/trust.py", "legacy", account="none"),
    _s("config", "processes", LOG, "vaf/core/processes.py", account="ages"),
    # ── projects: Documents/VAF_Projects ─────────────────────────────────────────
    _s("projects", "*", DATA, "vaf/core/session.py", "the people's own working folders",
       account="scope"),
)

# (what it is, what it holds, `Store.account`)
EXTERNAL = (
    ("postgres", "accounts, sessions and memories (Docker volume vaf_memory_pgdata)", "rows"),
    ("environment volumes", "vaf-env-vol-* of the project sandbox environments", "rows"),
    ("browser profiles", "vaf-browser-profile-* of the personal browsers", "access"),
    ("os keyring", "credentials kept in the operating system's keyring", "access"),
)


def roots() -> Dict[str, Path]:
    """Each root by name, resolved for this machine."""
    from vaf.core.config import Config
    from vaf.core.platform import Platform
    return {
        "app": Path(Config.APP_DIR),
        "vaf": Platform.vaf_dir(),
        "data": Platform.data_dir(),
        "config": Platform.config_dir(),
        "projects": projects_dir(),
    }


def sealed_trees() -> Dict[str, Tuple[Path, Tuple[str, ...]]]:
    """Every store written through the encrypted seam: its entry name -> (its root, the
    globs relative to that root). The at-rest sweep and the key probe read this one list."""
    named = roots()
    return {s.pattern: (named[s.root], s.sealed) for s in STORES if s.sealed}


def hardened_dirs() -> Dict[str, Path]:
    """Every store made owner-only on every start: "<root>/<entry>" -> its directory."""
    named = roots()
    return {f"{s.root}/{s.pattern}": named[s.root] / s.pattern for s in STORES if s.harden}


def projects_dir() -> Path:
    from vaf.core.platform import Platform
    return Platform.documents_dir() / "VAF_Projects"


# The roots whose files VAF itself writes and later obeys: every root except ``projects``,
# which holds the people's own folders.
STATE_ROOTS = ("app", "vaf", "data", "config")

# The path module the state check spells paths with. A seam, so the Windows spelling rules
# can be proven from another host (tests/test_at_rest_cross_platform.py hands in ntpath).
_pathmod = os.path


# macOS shows the folders at the root under further names. What follows one of these prefixes
# (case-folded components) lies at the root as well.
_MAC_ROOT_NAMES = (("system", "volumes", "data"), ("private",))
# Entries at the root of macOS that are no folder's name.
_MAC_NAMELESS = frozenset({".vol", ".nofollow", ".resolve"})


def mac_root_parts(parts: Tuple[str, ...]) -> Tuple[str, ...]:
    """The case-folded components of an absolute macOS path as the folder's one name; the one
    list of the other names, for every check that compares folders. A folder that only leads
    to such a name is the root itself: it holds everything the root holds. ValueError for a
    path that names no folder at all, so a check fails closed. Asks for no platform."""
    if parts[:1] and parts[0] in _MAC_NAMELESS:
        raise ValueError("not a path by name")
    for prefix in _MAC_ROOT_NAMES:
        if prefix[:len(parts)] == parts:
            return ()
        if parts[:len(prefix)] == prefix:
            parts = parts[len(prefix):]
    return parts


def one_name(path: Any) -> str:
    """The text an absolute path is compared by with a folder this process knows by its usual
    name: on macOS the folder's one name, case-folded, everywhere else ``path`` unchanged. For
    comparing only, never to open.

    NAMED BOUNDARY: neither this nor `name_parts` is on the facade. Outside ``vaf/core`` the
    file tools and the folder check of a web interface of one's own
    (`vaf.harness.ui_bundle.custom_dir_refusal`) use them. An application asks the questions
    built on them: `vaf.is_vaf_state`, `vaf.is_host_config`, `vaf.project_dir_refusal`."""
    from vaf.core.platform import Platform
    text = os.fspath(path)
    return "/" + "/".join(name_parts(text)) if Platform.is_macos() else text


def without_device_prefix(norm: str) -> str:
    """A `/`-separated path without the Windows device prefix (``//?/`` or ``//./``)."""
    return norm[4:] if norm.startswith(("//?/", "//./")) else norm


def name_parts(spelled: str) -> Tuple[str, ...]:
    """A path as comparable components, the same way on every host: separators unified,
    every component case-folded, an NTFS stream suffix (``name:stream``, ``name::$DATA``)
    cut, trailing dots and spaces stripped, the Windows device prefixes (``//?/`` and
    ``//./`` once the separators are unified) dropped. Lexical on purpose: macOS APFS and NTFS are case-insensitive by default, and
    Windows opens ``vaf.`` and ``vaf::$INDEX_ALLOCATION`` as the folder ``vaf``, so a
    comparison that only matched the spelling a root was created with would miss the same
    folder written another way. On a case-sensitive host it refuses a differently cased
    sibling as well, which only ever errs towards refusing. On macOS an absolute path becomes
    its folder's one name (`mac_root_parts`), its letters decomposed, as that system compares
    them."""
    from vaf.core.platform import Platform
    mac = Platform.is_macos()
    unified = spelled.replace("\\", "/")
    norm = without_device_prefix(unified)
    if norm != unified and norm[:4].casefold() == "unc/":
        norm = "//" + norm[4:]
    parts = []
    for i, part in enumerate(norm.split("/")):
        drive = i == 0 and len(part) == 2 and part[1] == ":" and part[0].isalpha()
        if not drive:
            part = part.split(":", 1)[0]
        part = part.rstrip(". ")
        # Decomposed before the fold as well: folding can change the order of combined marks.
        part = (unicodedata.normalize("NFD", unicodedata.normalize("NFD", part).casefold())
                if mac else part.casefold())
        if part:
            parts.append(part)
    return mac_root_parts(tuple(parts)) if mac and norm.startswith("/") else tuple(parts)


def _spellings(path: Any) -> List[Tuple[str, ...]]:
    """The path as given (made absolute) and as resolved (links followed, non-strict). Both,
    because a root reached through a symlink (a home on another disk, macOS /var ->
    /private/var) is spelled one way by the settings that name it and the other way by a
    path the links were followed for."""
    raw = _pathmod.expanduser(os.fspath(path))
    out: List[Tuple[str, ...]] = []
    for spelled in (_pathmod.abspath(raw), _pathmod.realpath(raw)):
        parts = name_parts(spelled)
        if parts not in out:
            out.append(parts)
    return out


def _state_root_spellings() -> List[Tuple[str, ...]]:
    named = roots()
    out: List[Tuple[str, ...]] = []
    for name in STATE_ROOTS:
        for parts in _spellings(named[name]):
            if parts and parts not in out:
                out.append(parts)
    return out


def _exact_spellings(path: Any) -> List[Tuple[str, ...]]:
    """`_spellings` compared the way ``Path`` compares on this host: exact, case-folded on
    Windows only. The resolved spelling comes last."""
    raw = _pathmod.expanduser(os.fspath(path))
    out: List[Tuple[str, ...]] = []
    for spelled in (_pathmod.abspath(raw), _pathmod.realpath(raw)):
        parts = _exact_parts(_pathmod.normcase(spelled))
        if parts in out:
            out.remove(parts)
        out.append(parts)
    return out


def _web_ui_folder() -> Tuple[List[Tuple[str, ...]], Callable[[Any], List[Tuple[str, ...]]]]:
    """The folder ``web_ui_dir`` names (``vaf server ui set``) as spelled parts, and the
    speller to compare a path with them; no parts when there is nothing to protect. Read at
    call time, so a folder that was reset is writable again at once, in every process.

    Protected by the configured value, also while the server does not serve it: a folder that
    is being rebuilt has no ``index.html`` for a moment and is served again right after.
    Nothing is protected for a value that can never be served because it names more than an
    interface (`vaf.harness.ui_bundle.custom_dir_refusal`): a relative path, the root of a file
    system, or a folder that holds the home folder, VAF's state, the projects or VAF's code.
    Only a hand-edited configuration holds one, and protecting it would refuse every write on
    the machine. Those folders are compared exact like the server compares them, so what is
    served is never taken for one of them.

    A path is compared with the folder by `_spellings`, which folds case and cuts trailing dots
    and streams. A value that is one of the large folders only after that folding (the home
    folder in capitals, or with a dot behind it) is another folder or none at all on this host,
    and is compared exact, or the folding would protect the whole home folder with it.
    On macOS such a spelling opens the home folder itself: the server refuses to serve it
    (`custom_dir_refusal` compares by `one_name`), and only that spelling of it is protected."""
    from vaf.core.config import Config
    value = str(Config.get("web_ui_dir", "") or "").strip()
    if not value or not _pathmod.isabs(value):
        return [], _spellings
    try:
        real = _pathmod.realpath(value)
        if _pathmod.dirname(real) == real:
            return [], _spellings
        from vaf.core.workspace_guard import _VAF_ROOT
        large = (Path.home(), _VAF_ROOT, *roots().values())
        exact = _exact_spellings(value)
        if any(_exact_spellings(held)[-1][:len(exact[-1])] == exact[-1] for held in large):
            return [], _spellings
        folded = [parts for parts in _spellings(value) if parts]
        if any(spelled[:len(parts)] == parts for parts in folded
               for held in large for spelled in _spellings(held)):
            return exact, _exact_spellings
        return folded, _spellings
    except (OSError, ValueError):       # a value no folder can have (a NUL in it)
        return [], _spellings


def web_ui_is_set() -> bool:
    """Whether a folder is protected as VAF's web interface now. Fail-closed: an error answers
    True."""
    try:
        return bool(_web_ui_folder()[0])
    except Exception:
        return True


def _lies(mine: List[Tuple[str, ...]], spelled_roots: List[Tuple[str, ...]], holds: bool) -> bool:
    """Whether one of the spellings ``mine`` is or lies inside one of the roots; with ``holds``
    whether a root lies strictly inside one of them."""
    if holds:
        return any(len(parts) < len(root) and root[:len(parts)] == parts
                   for root in spelled_roots for parts in mine)
    return any(parts[:len(root)] == root for root in spelled_roots for parts in mine)


def in_state_roots(path: Any, *, holds: bool = False) -> bool:
    """Whether ``path`` is a state root or lies inside one; with ``holds`` whether a state root
    lies strictly inside ``path``. The half of `is_vaf_state` without the web interface, for
    who must tell the two apart: the server's own check of the folder it is about to serve, a
    person's undo in their own project, and the wording of a refusal. Fail-closed: any error
    answers True.

    NAMED BOUNDARY: not on the facade. Measured: outside ``vaf/core`` only the file tools (for
    the wording) and `vaf.harness.ui_bundle.custom_dir_refusal` ask it, and only the latter
    decides something with it: the folder it is about to serve is the one `is_vaf_state` answers
    True for. An application that serves a folder somebody else names would need the same half;
    none does so far."""
    try:
        return _lies(_spellings(path), _state_root_spellings(), holds)
    except Exception:
        return True


def in_web_ui(path: Any, *, holds: bool = False) -> bool:
    """Whether ``path`` is the folder set as VAF's web interface (`_web_ui_folder`) or lies
    inside it; with ``holds`` whether that folder lies strictly inside ``path``. False for every
    path while none is set. Fail-closed: any error answers True."""
    try:
        folder, spell = _web_ui_folder()
        return bool(folder) and _lies(spell(path), folder, holds)
    except Exception:
        return True


def is_vaf_state(path: Any, *, mode: str = "write") -> bool:
    """Whether ``path`` is one of VAF's own state roots or lies inside one: ``~/.vaf`` (or
    ``$VAF_CONFIG_DIR`` in Docker mode), ``Platform.data_dir()`` and ``Platform.config_dir()``,
    taken from `roots()` at call time. ``mode="write"`` (the default) asks whether a write
    there must be refused, ``mode="read"`` whether a read must be; any other mode answers
    True.

    For a write the folder set as VAF's web interface counts as well (`in_web_ui`): its pages
    run with the sign-in of everybody who opens them, so one written file reaches every
    account. It is part of this question and not a second one beside it, so every surface that
    already asks before it writes, a third party's included, has the answer. Reading it is not
    refused: the server hands those files to every admitted client.

    Those folders hold what VAF executes or obeys later: the custom tools, whose Python runs
    at every agent load; the MCP server list, whose commands VAF starts; the standing tool
    grants; the messaging endpoints; the skills and workflows, matched against later
    messages. Each is written by its own registry, which checks what it saves, and never by
    a generic file write. So a surface that writes a file on a model's, a request's or a
    peer's behalf asks this first and refuses on True.

    The read half: the same roots also hold every account's messages, mail and contacts,
    the key files, the MCP commands and the tool grants, and a credential read out through a
    chat prompt or sent on as an attachment outlives anything this instance can revoke. The
    owner reads settings through VAF's own screens, never through a file tool. So a surface
    that reads a file on a model's behalf asks ``mode="read"`` and refuses on True, the
    machine owner included. The exceptions are the rows marked ``agent_readable``, each one
    a folder a tool hands the model a path into: ``skills`` (use_skill names a skill's
    bundled files for read_file), ``workflows`` (the agent-created workflows, the same
    category) and the data directory's ``custom_tools`` (create_agent_tool's edit replaces a
    tool's whole source, so the model reads the source it edits). Those are compared
    case-exact (`is_agent_readable_state`), so another spelling of them errs towards
    refusing.

    Compared component by component, never as a string prefix, in every spelling: as given
    and resolved, for the path and for each root, normalised by `name_parts`. Fail-closed:
    any error answers True.

    NAMED BOUNDARIES. This answers for a path, and a path can change after it is asked.
    Code in a sandbox environment (``sandbox_exec``, the coder's jailed ``bash``) creates
    links in its mounted folder, which the host sees as ordinary entries: a link at the
    name a writer is about to open, or a folder swapped for a link between this check and
    the open. The mitigation is `vaf.core.path_jail.open_for_write`, which opens the folder
    first, refuses a link as the last component and asks this question again on the real
    path of the folder it opened; every writer of a name a model chose goes through it. Two
    gaps stay. On Windows there is no open relative to a folder handle and no
    ``O_NOFOLLOW``, so a link or junction swapped in between the check and the open is
    followed for that one open (a file created in VAF's state that way is removed again).
    And ``write_file``/``edit_file`` write a temporary file beside the target and rename it
    into place, which resolves the folder again at the rename; a folder swapped for a link
    in that window carries the rename with it. A hard link is not seen at all, but a sandbox
    environment cannot make one to a file outside its mount, and a mount that holds VAF's
    state is refused (`holds_vaf_state`). The web interface's folder is the one ``web_ui_dir``
    names now: a hand-edited value that is a link, pointed elsewhere while VAF runs, protects
    the new target while the server keeps the old one until its restart (``vaf server ui set``
    stores the resolved folder). Windows 8.3 short names are expanded by the resolved
    half (``realpath`` asks for the final path); a short name of a folder that does not exist
    yet has nothing to expand and stays unseen. The web UI's own save routes let a signed-in
    admin save into the data directory on purpose (``_allowed_file_path`` in web_server.py):
    a person's authenticated save, not a lane a model drives, and not decided here. The
    same routes serve the data directory to that admin for reading, for the same reason."""
    try:
        if mode not in ("write", "read"):
            return True
        if in_state_roots(path):
            return not (mode == "read" and is_agent_readable_state(path))
        return mode == "write" and in_web_ui(path)
    except Exception:
        return True


def _exact_parts(spelled: str) -> Tuple[str, ...]:
    """Components with the separators unified and nothing else changed: no case-folding, no
    stream or trailing-dot strip. The readable-row comparison is deliberately stricter than
    `name_parts`, so a spelling the state check folds onto a root is still not let through
    as readable."""
    return tuple(c for c in spelled.replace("\\", "/").split("/") if c)


def is_agent_readable_state(path: Any) -> bool:
    """Whether ``path`` equals or lies inside the folder of a row marked ``agent_readable``
    (``roots()[row.root] / row.pattern``). Both spellings, as given and resolved, of each row
    folder, compared case-exact (`_exact_parts`). Of the path's two spellings, as given and
    resolved, every one that lies inside a state root (compared like `is_vaf_state`) must lie
    in one of those folders, and at least one must lie inside a state root. A link inside a
    readable folder that points at a key file is readable by its given spelling only, and its
    target is state that is not, so it is refused. A skill folder linked to a folder outside
    VAF (``~/.vaf/skills/foo -> /ext/foo``) stays readable: its resolved spelling is no state
    at all, and a read of it is judged by the caller's own rules for that path. Any error
    answers False, which makes `is_vaf_state` refuse the read."""
    try:
        named = roots()
        raw = _pathmod.expanduser(os.fspath(path))
        state = _state_root_spellings()
        mine = set()
        for spelled in (_pathmod.abspath(raw), _pathmod.realpath(raw)):
            folded = name_parts(spelled)
            if any(folded[:len(root)] == root for root in state):
                mine.add(_exact_parts(spelled))
        wants = []
        for row in STORES:
            if not row.agent_readable:
                continue
            folder = os.fspath(named[row.root] / row.pattern)
            for spelled in (_pathmod.abspath(folder), _pathmod.realpath(folder)):
                want = _exact_parts(spelled)
                if want:
                    wants.append(want)
        return bool(mine) and all(
            any(parts[:len(want)] == want for want in wants) for parts in mine)
    except Exception:
        return False


def holds_vaf_state(path: Any) -> bool:
    """Whether a state root or the folder set as VAF's web interface (see `is_vaf_state`) lies
    strictly inside ``path``: a folder that contains VAF's own data, such as the parent of the
    data directory. A project, a mount or a copy target there would reach what lies below it.
    Fail-closed: any error answers True."""
    return in_state_roots(path, holds=True) or in_web_ui(path, holds=True)


def _rows_for(root_path: Path, named: Dict[str, Path]) -> List[Store]:
    """Every row whose root resolves to this directory: on a normal install ``app`` and
    ``vaf`` are one folder and both halves of the list describe it."""
    same = {name for name, path in named.items() if _same(path, root_path)}
    return [s for s in STORES if s.root in same]


def _same(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return str(a) == str(b)


def classify(rel: str, rows: List[Store]) -> Optional[Store]:
    """The most specific row for a path relative to its root ("a/b/c"): a nested pattern
    wins over its parent's row."""
    best: Optional[Store] = None
    for row in rows:
        depth = row.pattern.count("/")
        parts = rel.split("/")
        if len(parts) < depth + 1:
            continue
        if fnmatch.fnmatchcase("/".join(parts[:depth + 1]), row.pattern):
            if best is None or depth > best.pattern.count("/"):
                best = row
    return best


def distinct_roots() -> List[Tuple[Path, List[Store]]]:
    """The directories to look at, each once, with every row that describes it."""
    named = roots()
    seen: List[Path] = []
    out: List[Tuple[Path, List[Store]]] = []
    for path in named.values():
        if any(_same(path, p) for p in seen):
            continue
        seen.append(path)
        out.append((path, _rows_for(path, named)))
    return out


def walk(include_projects: bool = True) -> Iterator[Tuple[Path, Path, Optional[Store]]]:
    """(root, file, row) for every file under every root; row None = not in the list.

    Descends into a directory unless its row says it is not backed up AND no more specific
    row below it is (``logs`` is a LOG, ``logs/security_*`` is AUDIT). A directory that
    cannot be read raises (OSError): skipped, it would be missing from a backup without a
    word, while an unreadable FILE already fails the backup."""
    proj = projects_dir()
    for root, rows in distinct_roots():
        if not include_projects and _same(root, proj):
            continue
        if not root.is_dir():
            continue
        stack = [root]
        while stack:
            current = stack.pop()
            for entry in sorted(current.iterdir()):
                rel = entry.relative_to(root).as_posix()
                row = classify(rel, rows)
                if entry.is_symlink():
                    yield root, entry, row
                    continue
                if entry.is_dir():
                    # An unknown directory is reported as it is, not entered: what is in
                    # it is not VAF's to judge. A known one is entered when it is backed
                    # up, or when a more specific row below it is (``logs/security_*``).
                    deeper = any(r.pattern.count("/") > rel.count("/") and
                                 fnmatch.fnmatchcase(rel, "/".join(r.pattern.split("/")[:rel.count("/") + 1]))
                                 for r in rows)
                    if row is not None and (row.kind in BACKED_UP or deeper):
                        stack.append(entry)
                    else:
                        yield root, entry, row
                    continue
                yield root, entry, row


def backed_up(row: Optional[Store]) -> bool:
    return row is not None and row.kind in BACKED_UP
