# Security Dashboard (Logs Overview)

This document is the design-doc home for the security dashboard subsystem: the
admin-only aggregation backend under `/api/security`, the always-on security
event log it reads from, and the skill protection lifecycle it controls. The
user-facing surface is the "Overview" view of the Logs window (see
[WEB_UI.md](../web-ui/WEB_UI.md)).

---

## Purpose and the honesty rule

The dashboard answers one question for the admin: "is anything unprotected or
under attack right now?" It aggregates the protection modules (sandbox,
firewall/LAN perimeter, Docker segmentation, user isolation, channels,
guardrails, skills) into per-module states plus a worst-of roll-up rendered by
the frontend.

**Honesty rule (non-negotiable):** every status is derived from a live probe
(`docker inspect`, config reads, the live tool registry, real DB queries),
never from compose files or static claims. Absent data is reported as absent
(`"state": "nodata"` or a `null` block), never as a green default. A collector
that cannot measure must say so; a dashboard that shows green when it did not
look is worse than no dashboard.

Status derivations are pure functions over probe results (`derive_*` in
`vaf/api/security_routes.py`), so they are unit-testable without Docker
(pattern borrowed from `vaf/harness/display_platform.py`).

---

## GET /api/security/overview (the aggregator)

Defined in `vaf/api/security_routes.py`. Admin-gated via
`Depends(require_admin)` (from `vaf/api/user_routes.py`); in genuine
single-user desktop mode a tokenless localhost caller is floored to admin by
the auth middleware, so the desktop window keeps working. Blocking probes
(docker subprocesses, file walks) run in the threadpool; DB metrics are async.
Every block degrades independently: one failing collector nulls its own block
and never takes the others down.

| Block | Collector | States | What it measures |
|-------|-----------|--------|------------------|
| `sandbox` | `collect_sandbox_status` -> `derive_sandbox_status` | ok / warn / nodata | Live `docker inspect` of the running sandbox environments (found by their label and their id label, every person's; the registries proxy shares the first and is no environment): the actually-enforced hardening, each flag True only when EVERY running environment carries it (`cap_drop_all` - every capability dropped, at most the six of the coder's root lane added back -, `no_new_privileges`, `non_root`, `isolated_network` == only its own `vaf-env-net-*`, `limits` == a memory, CPU and process limit on every one), plus the largest memory/CPU/process limit. A flag that is False turns the module `warn` (`hardening_incomplete`). No environment running is still `ok` (`ephemeral_on_demand`): they start on demand with the same hardening. `warn` when the docker daemon is down: sandboxed execution is BLOCKED, fail-closed (see [SANDBOXING.md](SANDBOXING.md)). `nodata` (`environments_unlisted`) when docker answers but the environments cannot be listed, and `nodata` (`hardening_unreadable`) when a running environment's inspect answer cannot be read: unmeasured is never green. |
| `firewall` | `collect_firewall_status` | ok | LAN perimeter: `local_network_enabled` / `local_network_firewall_enabled` flags plus today's counts of blocked-access events (`ip_blocked`, `unauthenticated_blocked`, `token_rejected`, `ws_rejected`, `foreign_origin_blocked`) and failed logins (`login_failed`, `twofa_failed`, `login_throttled`). Blocks happening keeps the state ok: that is the firewall working. |
| `firewall.docker` | `collect_docker_isolation` | ok / warn / null | The inner firewall: Docker network segmentation across all VAF containers, independent of LAN mode. `warn` when any published port binds off loopback (`0.0.0.0`/`::` is LAN exposure) ; also checks that every running sandbox environment is off the internal `vaf-network` and publishes no port (`sandbox_off_internal`, null while none runs), and `warn` when one is not. `null` when docker is unavailable or the environments cannot be listed (no phantom green). Which containers are looked at comes from the framework's service registry (`SERVICES` in `vaf/core/service_stack.py`, kept in step with the compose file by `tests/test_compose_service_registry_sync.py`) plus the running sandbox environments found by their label, and the daemon probe and `docker inspect` call are the framework's too - this module used to carry its own copies of all three. |
| `firewall.browser_engine` | `collect_browser_engine` -> `derive_browser_engine` | fresh / stale / null | Browser engine freshness: the `vaf-browser` IMAGE's age (resolved through the pinned container name, same helpers as the start-time age gate in `service_stack.py`) against `browser_image_max_age_days`, plus the live Chromium version from CDP's `/json/version` (best-effort). `stale` ambers the firewall card: the engine runs without current Chromium security fixes. `null` when unknowable (no docker, no container) - no phantom green. |
| `isolation` | `get_admin_isolation_metrics` (vaf/memory/database.py) + `collect_workspace_metrics` | metrics / null | Per-scope memory/chunk counts, DB size, a live RAG latency probe, and per-user workspace folder sizes (bounded walk, `truncated` marks lower bounds). See "The owner DB lane" below. |
| `channels` | `collect_channels_status` | ok / warn | Messenger ingress perimeter (telegram/whatsapp/discord): enabled state, paired sender counts, and whether the channel is open to new senders. `warn` when any ENABLED channel is OPEN, which is the state that answers "can somebody nobody authorized talk to the agent?". It used to warn about the permissive ingress mode; that mode is gone, and a stored `permissive` is coerced to the floor, so the warning follows the switch rather than a key nothing writes. Senders the agent refused to answer are not counted here: they are the channel's traffic, recorded in its inbound log (see the event log section). NAMED BOUNDARY: the MAIL channel has the same Inbound switch and is deliberately not a row of this module, whose shape is "enabled, paired senders, open" and whose paired count has no meaning for a mailbox. An open mail Inbound is reported instead as the finding `email_open_to_new_senders` (`vaf/core/security_misconfig.py`, the same list `vaf security doctor` prints), which is where every Front Office channel is checked. |
| `guardrails` | `collect_guardrails_status` | ok | Gate flags from config, a permission-level inventory of the LIVE agent tool registry, and the viewing admin's OWN standing grants (trusted dirs, allow-always tools; the trust store is per account, and each account revokes its grants under Settings, Account). Deliberate call: `channel_tools_unrestricted=true` is surfaced as a warning row in the popup but never ambers the module, because it is the shipped default and a banner that is amber on every install teaches alarm fatigue. |
| `skills` | `collect_skills_status` -> `derive_skills_status` | ok / warn / critical | Scan-level counts across all installed skills plus today's skill events. `critical` when a high-level skill is installed and not quarantined, `warn` on medium. An acknowledged medium is excluded from the banner state (`effective_worst`) but still shown truthfully in the counts and donut. |

The response also carries `security_latest_ts` (timestamp of today's newest
security event) so the frontend badge can be unread-based.

One row in the list does not come from this response and does not open a detail
popup: **Health and updates**, below Guardrails. It reads
`GET /api/system/services` and `GET /api/system/update` on the pane's existing
30 second tick (the services call is in-flight guarded, because it shells out to
docker and can outlast one tick), and clicking it opens the Update and Repair
dialog rather than a card. Its precedence is the dashboard's honesty rule in
order: not measured, then an unreachable docker daemon, then containers that are
still inside their own start window (booting is not a fault), then services that
are down, then degraded ones, then an available update, and only then green. The
update half reads the cached answer from disk and never asks GitHub - that stays
the dialog's button. See [WEB_UI.md](../web-ui/WEB_UI.md).

### The owner DB lane

`get_admin_isolation_metrics` runs on the owner engine, which bypasses RLS.
This is acceptable only because it returns cross-scope METADATA (counts and
sizes, never memory content), and its only caller is the admin-gated overview
route. Usernames are attached server-side from the auth DB and scope ids are
truncated to 8 characters for display; the full scope UUIDs never leave the
backend. This aggregate must never be exposed on a per-user route (see
[USER_ISOLATION.md](USER_ISOLATION.md)).

### No shared sandbox fallback

Code execution no longer has a persistent shared container with an ephemeral fallback:
`python_sandbox` and `run_tests` run in the caller's own scratch environment
(`vaf/core/environments.py`), one container per person with the same hardening as every
sandbox environment (non-root, `--cap-drop ALL`, `no-new-privileges`, a pids limit, a
network of its own; see [SANDBOXING.md](SANDBOXING.md#sandbox-environments)). Without a
docker daemon execution is refused, as before.

---

## The security event log

`vaf/core/security_events.py` is the append-only audit log of blocked and
rejected access attempts, who tried to reach VAF and was turned away, and of
the doors opened on purpose: a messenger sender paired, a contact given
assistant access. Two sinks are written together per event:

- `security_events_<date>.jsonl`: structured source of truth, served by
  `GET /api/security/events`.
- `security_<date>.log`: human-readable mirror. The Logs window's file rail
  lists domains from `<domain>_<date>.log` automatically, so it appears there
  as the `security` domain without extra wiring (ISO timestamp first, so the
  line parser renders the timestamp column). One event is one line: control
  characters and line separators in a value become spaces (a login name with a
  newline forged a second line), and a field value with a space, `=`, a bracket
  or a quote is quoted so it cannot pose as more fields. The free-text detail at
  the end is quoted when it carries `=`, a bracket or a quote (a refused
  request's own `Origin` header lands there); the JSONL keeps the value.

**Retention.** These files are kept for `security_log_retention_days` (default 14), not
the `gc_max_age_hours` that governs ordinary logs. The distinction is not cosmetic: they
share the log directory and the `<name>_<date>.<ext>` convention, so the garbage
collector's 48-hour rule matched them by name and deleted the trail every two days.
That went unnoticed for a long time because a missing log looks exactly like a period
in which nothing happened. `vaf/core/garbage_collector.py` recognises them via
`is_security_log()` and applies the longer limit.

Contract rules:

- **Never log secrets**: no passwords, no 2FA codes, no tokens. Usernames and
  IPs are fine; the reader endpoints are admin-only.
- **Never raises**: logging must not be able to break the request path.
- **Per-source flood throttle**: repeated identical `(kind, ip, username,
  channel, path)` events within 5 seconds are dropped, so an attacker hammering
  an endpoint cannot grow the log unboundedly, while distinct senders never
  swallow each other's events. `path` is part of the key because two events of
  one kind from one person are not the same event when they are about different
  things - two rooms admitted seconds apart collapsed into one line before it
  was, and an audit that silently drops the second is worse than none. The
  throttle map is bounded.
- **Short details**: `detail` is cut at 200 characters and then ends in "... (shortened)", except for the kinds the table
  below says are kept longer.
- **Always on**: independent of `debug_logs_enabled`. Rejected access attempts
  are audit signal, not debug noise.

Event kinds and emit sites. The list below is generated from - and CI-checked
against - `SECURITY_EVENT_KINDS` in `vaf/core/security_events.py`, which is the
single declaration every consumer reads. It used to be prose in four places
that had drifted apart (this table named 12 kinds, the module comment 7, the
dashboard's label switch the same 7, and the code emitted 14);
`tests/test_security_event_kinds_sync.py` now fails when an emitted kind is
undeclared, undocumented here, or unlabelled in the dashboard.

| Kind | Meaning | Emit site |
|------|---------|-----------|
| `ip_blocked` | A client outside the admitted networks, refused before any route (403, a WebSocket 4003); with Local Network off, any client that is not this machine. `detail` is the path, so a scanner walking many paths is one line per address per 5 seconds | `vaf/network/admission.py` |
| `unauthenticated_blocked` | LAN request without a token (401) | `vaf/auth/middleware.py` |
| `token_rejected` | LAN request with an invalid/expired token, or one whose account was deactivated, deleted or demoted since it was issued (401) | `vaf/auth/middleware.py` |
| `login_failed` | Wrong username/password on `/api/auth/login` | `vaf/api/auth_routes.py` |
| `twofa_failed` | Wrong/expired 2FA code or temp token | `vaf/api/auth_routes.py` |
| `login_throttled` | Sign-ins held after repeated failures (429); `detail` names the window that closed: `address`, `account` or `second factor`. Once per closure | `vaf/auth/rate_limit.py` |
| `password_changed` | An account's password set anew: by the account itself in Settings (the current password, and the 2FA code when it is set up), by the person in place of one an administrator set ("chosen at the sign-in"), by an admin in Settings, or in a terminal on this machine (`vaf users reset-password`, the proof it took in `detail`) | `vaf/api/auth_routes.py` (`/api/auth/change-password`, `/api/auth/choose-password`), `vaf/api/user_routes.py`, `vaf/cli/cmd/users.py` |
| `second_factor_changed` | An account's second factor or its backup codes changed; `detail` says how: new backup codes, replaced by the account (Settings, Account), reset by an administrator, or reset in a terminal on this machine | `vaf/api/auth_routes.py`, `vaf/api/user_routes.py`, `vaf/cli/cmd/users.py` |
| `backup_code_used` | A backup code took the place of the app's code. `detail` names the door and how many are left, never the code. The account is told on its main messenger and in its notifications | `vaf/auth/second_factor.py` (`backup_code_accepted`) |
| `account_deleted` | An admin deleted an account. `username` the account, `detail` what became of its data ("data kept", "data deleted for good" or "data deleted in part"; "deleted earlier, now" before it when kept data was deleted later), who deleted it, and how much could not be ended yet | `vaf/auth/user_admin.py` (`delete_account`) |
| `account_tools_changed` | Which tools or workflows an account may use, or whether its agent runs tools without asking, was changed by an administrator, in Settings or with `vaf users tools`. `username` the account, `detail` who changed it and the names added and removed, or that a limit came or went ("by dana: tools removed host_bash, added web_search; running tools without asking allowed"), and "new account" for what one was created with. Nothing when everything stays the same, and nothing about the lists of an administrator, who is never limited: a limit in the record begins or ends with the role. Never throttled, its `detail` is kept up to 4000 characters instead of 200, and the window shows it whole | `vaf/auth/user_admin.py` (`log_permissions_change`) |
| `login_new_address` | A sign-in completed from an address that completed none for this account within the last 30 days, on another device (the machine itself is never counted). `ip` the address, `username` the account, `detail` the device ("Firefox on Linux"). The account is told on its main messenger and in its notifications, once per new address; devices behind one address (a router's VPN, a household NAT) share it. A door opened, not a failure, so it counts toward the Logs dot and not toward failed logins | `vaf/api/auth_routes.py` (`_complete_sign_in`) |
| `program_token_created` | A token for programs was made for an account: in Settings, Account with the account's 2FA code, or in a terminal on this machine (`vaf users token NAME`) with the admin password or the recovery key. `username` the account, `detail` the token's name, its lifetime in days and where it was made (the terminal names its proof); never the token. The token acts as the account until it expires or is revoked in the account's session list | `vaf/auth/sessions.py` (`mint_program_token`) |
| `tls_certificate_changed` | The certificate every TLS listener serves was switched: to the person's own (`vaf server cert set`, or Settings, Local Network, Certificate, which asks a signed-in admin for the 2FA code), back to VAF's own (`vaf server cert reset`), or the local authority was renewed (`vaf server ca renew`). `username` who did it, `detail` what is served now with the first 16 hex digits of the leaf and authority fingerprints (old and new for a renewal) and where it was done. Never throttled: a certificate set and set back is two events | `vaf/network/ssl_utils.py` (`install_certificate`, `reset_certificate`, `renew_authority`) |
| `backup_restored` | Everything VAF keeps on this machine replaced by a backup's (`vaf backup restore`); `path` the backup file, `detail` the proof given in the terminal (the admin password or the recovery key), the safety backup of the state before and whose backup it was (host, time, VAF version), each field bounded so the line fits the log's 200 characters. Written after the files are in place, so it lands in the restored log. Never throttled: the same backup restored twice is two events | `vaf/core/backup.py` (`restore_backup`) |
| `backup_restore_failed` | A restore that did not complete: it stopped half way (this machine holds part of the backup), or sandbox environments could not be recreated (VAF deletes them at its next start unless the restore runs again). Same fields, with what is missing first, so the safety backup to go back to is named; never throttled either | `vaf/core/backup.py` (`restore_backup`) |
| `account_seal_broken` | An account row whose seal does not verify (changed in the database outside VAF) refused for a login, a token or its rights; `path` names the check | `vaf/auth/account_seal.py` |
| `ws_rejected` | Rejected NETWORK WebSocket handshake (IP/token), or a token of an account that no longer stands on either lane, the localhost-only one included (detail `revoked account`), or a token that names no account (detail `token without an account`); other trusted-localhost paths do not emit | `vaf/harness/web_server.py` (`_emit_sec_ws`) |
| `foreign_origin_blocked` | A request or WebSocket handshake that a browser marked as coming from another web page (a foreign `Origin`, a cross-site `Sec-Fetch-Site`, or a DNS name as `Host`) was refused with 403 / close 4003, in every mode including single-user; `detail` the reason (`origin`, `site`, `host`) and the origin or host | `vaf/auth/middleware.py` (`ForeignOriginGuard`) |
| `channel_paired` | A sender was given access on a messenger channel: an owner number (WhatsApp whitelist), a Telegram whitelist or relay entry, the Discord admin, or a LID bound to an allowed number (an admin's binding applies to every account; anybody else's acts on their own chats only and its `detail` ends with ` (this account only)`). `channel` carries the platform, `username` who changed it (for a correction VAF makes at WhatsApp start, the account whose access changed: the account an owner number was filed under for `channel_unpaired`, the account it belongs to for `channel_paired`), `path` the paired id (so two changes seconds apart stay two events), `detail` the role and the id. On the Veyllo App a device confirmed by its account: `path` the device id, `detail` model, platform, the way it paired (relay or direct) and its key fingerprint. A write that changes nothing (the same number, id or binding sent again) records nothing; a replaced owner number or Discord admin is one `channel_unpaired` for the old id and one `channel_paired` for the new | `vaf/core/channel_pairing.py` (`pair_whatsapp_number` for the WhatsApp whitelist add, `refile_whatsapp_owner_numbers` at the bridge start), `vaf/api/whatsapp_routes.py` (lid-assign), `telegram_routes.py` (whitelist-add, relay-whitelist-add), `vaf/core/channel_pairing.py` (`note_discord_admin_change`: the Discord admin arrives through a settings save), `vaf/core/app_link/pairing.py` (the web confirm) |
| `channel_unpaired` | A sender lost that access again; same fields. On the Veyllo App a removed device: `path` its id, `detail` its model and why (removed, account deactivated or deleted, unused for the idle days, every other device signed out, a password or 2FA set anew with "disconnect" chosen, unpaired in the Veyllo App, pairing failed before it finished) | `vaf/api/whatsapp_routes.py` (whitelist remove), `vaf/core/channel_pairing.py` (an owner number replaced by `pair_whatsapp_number`; a number moved or removed as a duplicate by `refile_whatsapp_owner_numbers`), `telegram_routes.py` (relay-whitelist-remove), `vaf/core/channel_pairing.py` (`note_discord_admin_change`, the Discord admin cleared), `vaf/core/app_link/devices.py` |
| `app_pairing_refused` | A Veyllo App pairing was refused: a wrong, spent or expired one-time code, a bad certificate request, a second pairing while one waits for confirmation, the account said no or did not confirm within 120 seconds, the device's key is in the list already, the list was written by another version of VAF, the relay reported the pairing code used elsewhere, or too many sessions at once. `detail` the reason and the way (`relay`, `direct`); never the code, the relay value or the request | `vaf/core/app_link/pairing.py`, `vaf/core/app_link/bridge.py` (session limit) |
| `app_relay_changed` | The Veyllo relay of this installation changed: switched on or off by an admin (`vaf relay on/off`, the setup window), its instance created by the first claim, its secret rotated (`vaf relay rotate`), or the instance dissolved (`vaf relay dissolve`). `detail` `on`, `off`, `claimed`, `rotated` or `dissolved`; `username` the admin; never the secret | `vaf/core/app_link/relay.py` |
| `owner_endpoint_reset` | The stored chat where VAF reaches an account on a messenger was not that account's own paired chat and was reset before anything was sent there ("Delivery chat corrected"). Telegram: released versions stored the chat of every sender the bot admitted (an allowed contact, a relay contact, somebody the open Inbound answered) as the owner's, so reminders, automation results and notes meant for the owner went to that person. WhatsApp: the stored chat was not one of the account's registered numbers. `channel` the platform, `username` the account, `path` the discarded id, `detail` what it was (Telegram: `contact <name>` when it is one of the account's contacts, else `not a paired Telegram of this account`; WhatsApp: `registered number of account <name>`, or `of another account` when the entry has no name, `contact <name>`, or `not a registered number of this account`) and what happened (Telegram: `reset to the paired chat`, or `no paired chat`; WhatsApp: `kept its other saved chat` when the lookup's other key still held a chat of the account, else `reset to the registered number`, or `no registered number`). One event per discarded id; the next read finds nothing to reset | `vaf/core/messaging_connections.py` (`telegram_chat_id_of` and `get_whatsapp_chat_jid`, on the first delivery or read after the update) |
| `contact_access_changed` | What the person decided about one contact reaching the agent changed. Three words, because there are three states: `detail` reads "granted: <name>" (allowed on every channel), "blocked: <name>" (answered nowhere) or "cleared: <name>" (back to "the channel decides"). A blocked contact was invisible here until the round that made the states three: both were truthy, so a refusal compared equal to a grant. `username` who changed it, `path` the contact id. A bridge enrolling a new sender because Inbound is open writes the same kind with `detail` "added by the open Front Office: <name>" and `channel` the platform, because a record was created and nothing was decided. Editing the endpoints of a contact is not an event | `vaf/api/contact_routes.py` (create, patch), `whatsapp_bridge.py` (enrolment, inline) and `vaf/core/contacts_store.py` (`admit_front_office_sender`, the enrolment the Telegram and Discord bridges share) |
| `front_office_changed` | Front Office was switched on or off for a channel in Settings, WhatsApp, Telegram, Discord or mail alike: on, everybody the person has not decided about is answered there in Front Office mode. The switch grants nobody and writes no contact record, which is why `detail` is now just the new state (`on` or `off`) where it used to count the contacts it had granted. `channel` the platform (`email` for mail), `username` who switched it. The mail channel writes the same kind when its reply mode is changed, `detail` `reply mode draft` or `reply mode send`. One event per channel that really changed; a write that changes nothing records nothing | `vaf/api/front_office_routes.py` (the switch and the mail reply mode in Settings, Connections) |
| `mail_high_risk_send_blocked` | Outgoing mail stopped as high-risk before sending | `vaf/tools/send_mail.py`, `reply_mail.py`, `manage_mail.py` |
| `mail_image_proxy_blocked` | Remote image proxy refused a host | `vaf/api/mail_routes.py` |
| `egress_blocked` | One of the agent's fetches (webfetch, download_file, a web search page read, an MCP server, WebDAV) was refused: its host resolves to this machine, the cloud metadata service or another address that is never fetched, or to the LAN while `egress_allow_private_hosts` is off. `username` the account, `path` the host (two refused hosts are two events), `detail` host, address and class. An allowed LAN fetch is not an incident and goes to the `egress` log instead | `vaf/network/egress.py` |
| `mail_spoofed_own_domain` | A mail claiming one of the account's own domains, or the owner's own address, did not authenticate with the provider (DMARC fail or no aligned pass): somebody writes as the owner. `username` the account's owner, `channel` email, `detail` the masked sender. Written at ingest by the sync engine when the stored verdict carries the `own_domain_spoof` flag (see [EMAIL_CLIENT.md](../integrations/EMAIL_CLIENT.md#verification-and-cases)) | `vaf/mail/sync.py` (ingest) |
| `mail_case_token_misuse` | A mail carried a case anchor (the Message-ID shape VAF mints for its own mail) that is not this account's: another scope, another account, or tampered. The mail was not attributed to any case. `channel` email, `detail` the masked sender | `vaf/mail/inbound.py` (the answering lane) |
| `mail_auto_reply_capped` | The mail answering lane reached its per-address cap (`mail_auto_reply_max_per_address_per_hour` and `_per_day`); further mail from that address waits for the owner. Once per address and day. `channel` email, `detail` the masked address | `vaf/mail/inbound.py` (the answering lane) |
| `skill_blocked` | HIGH scan result stopped a skill install/update | `vaf/skills/scanner.py emit_skill_security_event`, called from the `create_skill`/`update_skill` tools and the WebUI editor/zip import |
| `skill_override` | Admin explicitly accepted a HIGH result (install override or quarantine restore) | Same pipeline + `security_routes.py` restore |
| `skill_scan_alert` | Periodic re-scan found a worsened risk level (below high) | `vaf/skills/rescan.py` |
| `skill_quarantined` | Skill quarantined (auto on worsened-to-high, or manual isolate) | `vaf/skills/rescan.py`, `security_routes.py` isolate |
| `skill_removed` | Quarantined skill deleted from the dashboard | `security_routes.py` delete |
| `upload_blocked` | Arriving content matched the known-bad hash list and was refused; `channel` carries the lane (`web_chat`, `web_chat_image`, `workspace_upload`, `a2a_room`, `telegram`, `discord`, `whatsapp`, `mail`, `cloud_sync`, `cloud`, `skill_import`, `skill_create`, `skill_update`, `browser_download`), `path` the sha256 prefix | `vaf/core/threat_db.py` (`inspect_upload`, `emit_threat_block`), called from every ingress lane |
| `upload_flagged` | Arriving content tripped the static scanner. ADVISORY: it was delivered, not refused | `vaf/core/threat_db.py` (`inspect_upload`) |
| `threat_listed` | A digest was added to the known-bad list | `vaf/core/threat_db.py` (`record_threat`) |
| `threat_delisted` | A digest was removed from the known-bad list | `vaf/core/threat_db.py` (`remove_threat`) |
| `room_account_admitted` | An account was let into a room shared across accounts; every member of such a room reads everything said in it. `path` carries the room id, `username` who admitted (or, for an accepted invitation, who accepted) | `vaf/cli/cmd/a2a.py` (`share`), `web_server.py` (`accept_room_invite`) - emitted by the CALLER, so an embedder using `Room.admit` or `Room.accept_invitation` does not write into this log |
| `room_account_invited` | An account was invited into a room shared across accounts and may accept or decline; nothing is readable until it accepts. `path` carries the room id, `username` who invited, `detail` whom | `vaf/core/user_notifications.py` (`announce_room_invitation`), reached from the room panel, the `room_invite` tool and `vaf a2a invite --account` |
| `cli_password_gate_failed` | Three wrong admin passwords at the interactive terminal | `vaf/cli/gate.py` |
| `default_db_password` | The memory database is still using the shipped default password; the event text carries the fix (`vaf secure rotate-db`, via the agent or a terminal) | `service_stack.py` start |
| `browser_handover_failed` | A cross-user browser handover could not verify its profile wipe and was refused; no lease was granted (`username` = requesting scope, `detail` = failing step) | `browser_interactive.py` handover |
| `browser_pool_fallback` | A user with the per-user pool active was served the shared fallback browser, or refused under strict mode (`detail` = why no dedicated instance was available) | `browser_pool.py` resolve |
| `browser_image_stale` | The browser image exceeded `browser_image_max_age_days` and the fresh rebuild failed, so an aging browser engine keeps serving (`detail` = age and build error) | `service_stack.py` start |

Unknown kinds pass through; the registry is a contract for consumers, not a
validation gate. Auditing must never drop an event because bookkeeping
disagrees - the guard, not the writer, is what keeps the contract true.

**Not a security event: a messenger sender the agent refused to answer.** Every
drop at ingress used to be mirrored here as `channel_rejected`. The only reason
the ingress policy ever refuses is `not_paired`, so the kind meant "someone who
is not paired wrote to the agent's number", which on a number that receives
ordinary WhatsApp traffic is the everyday case and the message is kept for the
owner's inbox on purpose. As a security event it lit the alert dot on every
stranger's message and buried the login failures and skill blocks between
hundreds of identical lines. The drop is recorded in the channel's own inbound
lane instead, `<channel>_inbound_<date>.log` (`log_helper.log_channel_inbound`
with `always=True`): written with debug logging off too, one line per sender
and `channel_ingress_policy.throttle_seconds`, 48-hour retention like every
channel log. "The sender gets no reply" still never means "the attempt goes
unrecorded". What does belong here from the channels is the other direction of
the same perimeter, the pairing kinds above: who was let in, by whom, when.

Read endpoints (both admin-gated):

- `GET /api/security/events?date=YYYY-MM-DD&limit=N[&module=firewall]`: structured
  events for a day, oldest first. Without `module` it backs the shield badge's
  popup (the whole day); with `module=firewall` it returns only the kinds the
  firewall counter is built from (`_BLOCKED_KINDS` and `_LOGIN_KINDS` in
  `vaf/api/security_routes.py`), filtered before the limit, so the firewall
  popup's "deflected attempts" list and its number agree. An unknown module
  is a 400.
- `GET /api/security/alert-count`: cheap poll returning today's event count and
  the newest timestamp. Every entry in the log is a rejected/blocked/failed
  attempt or a door opened on purpose (a pairing), so all count. Drives the
  sidebar unread dot.

---

## Skill protection lifecycle

The full skill system is documented in [SKILLS.md](../agents/SKILLS.md); this
section covers the protection lane the dashboard owns.

1. **Install-time gate.** Every path that lands a skill on disk scans it first
   (`create_skill`/`update_skill` tools, the WebUI editor, zip import via
   `skills_registry.import_skill_zip`). A HIGH result blocks the install
   unless an admin explicitly overrides; both outcomes are mirrored into the
   security event log (`skill_blocked` / `skill_override`).
2. **Periodic re-scan.** `vaf/skills/rescan.py` closes the post-install gap
   (files edited on disk, synced bundles, tampering): every
   `skills_rescan_interval_hours` (default 5, `0` disables) a daemon thread
   re-scans every installed skill folder, updates the manifest scan block on
   change, and emits `skill_scan_alert` when a level worsened. Worsening to
   HIGH auto-quarantines the skill (`skill_quarantined`). The worker is armed
   idempotently by the web server's services lifespan (a backend restart runs
   it again in the same process) and persists a `last_rescan.json` summary for the dashboard.
3. **Quarantine gate.** `skills_registry.get_visible_skill_ids_for_user`
   skips quarantined entries before any `shared_with` logic runs: a
   quarantined skill is invisible to EVERY agent path (prompt list,
   `list_skills`, `read_skill`, `use_skill`, router), including admin agent
   sessions. Resolution happens only in the dashboard, never by the agent.

### Resolution endpoints

All are admin-gated via `require_admin`; two additionally require the current
admin's TOTP code (`verify_admin_totp`: 403 on a wrong code, 400 when 2FA is
not configured or the caller is the tokenless localhost floor, which has no
user record to verify against).

| Endpoint | Method | Admin TOTP | Effect |
|----------|--------|------------|--------|
| `/api/security/skills/{id}/scan` | GET | no | Live re-scan of the installed folder so the popup can show per-rule findings (the manifest stores only the aggregate). |
| `/api/security/skills/{id}/delete` | POST | no | Delete a quarantined skill entirely. |
| `/api/security/skills/{id}/isolate` | POST | no | Manually quarantine an installed skill (e.g. an override-installed high). |
| `/api/security/skills/{id}/acknowledge` | POST | yes | Mark a MEDIUM skill as reviewed-and-kept: it stays visible and truthfully medium, but stops ambering the banner. Refused for high. |
| `/api/security/skills/{id}/restore` | POST | yes | False-positive resolution: lift a quarantine, re-exposing the skill to the agent. |

The asymmetry is deliberate: silencing a warning
(acknowledge) or re-exposing a flagged skill (restore) is a security decision,
so a stolen admin session alone must not suffice; the second factor is
required. Deleting or isolating a skill only reduces risk, so no second
factor is needed there.

---

## Arriving content: the known-bad hash list

The skill lifecycle above protects one door. This lane protects every other one.

### The problem it closes

A confirmed verdict used to be unrecoverable. An admin studies a hostile bundle,
decides it is dangerous and deletes it - and the identical bytes walk back in an
hour later as a chat attachment, a Telegram document or a file dropped into a
room's shared folder, where nothing was ever looking at them. The scanner reads
SHAPE and can be argued with; a hash is the judgement itself, kept.

### The store

`vaf/core/threat_db.py`, at `~/.vaf/security/threat_db.jsonl` (0600, in a 0700
directory; on Windows both are no-ops and the profile ACL is what protects the
file - see `harden_path`). Append-only JSONL, folded on read: last `op` per
sha256 wins. A delist appends a tombstone rather than erasing the listing, so the
file answers "why is this no longer blocked?" as well as "why was it blocked?".
First line carries the format tag `threatdb-1-9c2f7b`, pinned in
`tests/test_persisted_format_tags.py`; a file written without it still loads.

**Deliberately not user-scoped.** Content that is hostile to one account is
hostile to every account on the machine, and a per-user list would re-learn the
same answer once per user. Lookups ignore identity entirely.

**What "write protected" means, stated honestly.** Three mechanisms, no more:
the 0600/0700 file modes above; every write-side entry point being admin-gated
(the routes below, or the machine owner at a terminal); and every mutation
emitting a security event, so a list that grew or shrank leaves a trace outside
itself. NOT claimed: encryption (a hash is not a secret, and an admin must be
able to `cat` this file when a block needs explaining) or a hash chain over the
records - the event log is the audit trail, and a chain stays addable later
because every record already carries `op`.

**Two hash families.** Every record carries a sha256 AND a sha3_256, and either
one matching is a hit. Their constructions are unrelated (Merkle-Damgard vs
sponge), so a collision attack that ever became practical against one does not
carry over to the other. Digests come from `vaf/skills/scanner.py`, whose
allow-list is SHA-2 and SHA-3 and deliberately excludes md5/sha1. Every record
also carries `source`, which is `local` today and exists so an imported
third-party feed can be told apart from a local verdict without a format break.

### The funnel, and the two verdicts it can reach

`inspect_upload(data, filename=, origin=)` is the one question every lane asks
before it accepts bytes. It hashes, looks up, and then lets the static scanner
have a second, non-binding opinion:

| Outcome | Effect | Event |
|---------|--------|-------|
| Listed digest | REFUSED. Nothing is written, extracted, indexed or shown to the model | `upload_blocked` |
| Static scanner finds high/medium patterns | DELIVERED, with a note where the lane has a text channel | `upload_flagged` |
| Neither | Delivered unchanged | none |

The asymmetry is the design, not a shortcut. Those heuristics have false
positives by construction - a legitimate deployment script uses `os.system` - and
an attachment is not a SKILL.md the agent will follow as instructions. Blocking
on them would refuse ordinary work daily; a warning that reaches both the person
who attached the file and the admin's dashboard is what the finding is worth.
Config gates: `upload_threat_scan_enabled`, `upload_scan_advisory_enabled`.

The advisory pass runs the CODE rules only (`scanner.scan_text_content`), not the
prompt-injection body rules: those would say more about a document's topic than
about its danger. It skips content that is not valid UTF-8 and anything over
512 KB.

### Every lane that asks

Ingress means bytes arriving from someone else. All of these call the funnel
before the bytes reach anything that reads them:

| Lane | Where | On a hit |
|------|-------|----------|
| Web chat files | `process_uploaded_files`, `process_files_to_sidebar_list` | `[BLOCKED]` replaces the content in the transcript; nothing persisted, nothing RAG-indexed |
| Web chat images | `_persist_attached_images_to_files` | Entry dropped (NOT kept inline, which is that loop's usual fallback and would hand the bytes to vision) |
| Workspace upload | `POST /api/session/workspace/upload` | 403, nothing written |
| Room shared folder | `POST /api/a2a/rooms/{id}/file` | 403 back over the wire, workspace untouched |
| Skill zip import | `skills_registry.import_skill_zip` | Refused on the staged copy. NOT overridable - see below |
| Skill authoring | `create_skill` / `update_skill` tools | Refused with the reason |
| Telegram | `_download_telegram_file` and the voice path | Returns None; callers already treat that as a failed download |
| Discord | `_enqueue_discord_image`, `_handle_discord_document` | Returns False before the queue or any extraction |
| WhatsApp | `_transcribe_voice_file` | Not transcribed |
| Mail attachments | `MailService.get_attachment` | None. The gate is on the FETCH, not the sync: mail arrives regardless, and the only thing that can be refused is handing the bytes onward |
| Cloud sync | `SyncEngine._execute_download` | File deleted, no manifest row, `errors` incremented. The next sync re-downloads and re-refuses - honest, because the file genuinely is still up there |
| A cloud file shown in the Document Viewer | `cloud_storage`, `show_in_viewer` | Not read, saved or shown; the agent is told why |
| Browser downloads | `browser_interactive._sweep_container_downloads` (the hand-off from the browser container into the workspace's `Downloads/`) | The bytes go nowhere; the refusal is written to the `webui` domain log, and the funnel has already logged the event |

Not ingress, and deliberately not gated: live microphone audio (not a file), and
the agent's own `write_file` tool (an agent action, not foreign content).

### Filling the list

Auto-listing happens at exactly one point: **deleting a quarantined skill**
(`POST /api/security/skills/{id}/delete`). That is where a human has CONFIRMED
the verdict, and the last moment the bytes still exist to hash. Two records go
in: the bundle fingerprint (`scanner.hash_skill_folder`) and each guilty FILE.
Both are needed - repack the same payload with one extra blank line and the
bundle digest is new, while the payload's own digest is not.

Which files count as guilty: those a scan finding names. Listing every file in
the bundle would poison the list with whatever ordinary code it happened to ship.
When no finding names a file (a bundle quarantined by hand), the fallback lists
every file above a 64-byte floor - below that, digests are shared by thousands of
harmless bundles.

A scanner HIGH does NOT auto-list. It already has its answer (block, with an
admin override), and auto-listing would silently remove that override, because a
listed digest is refused with no way past it.

### Resolution endpoints

| Endpoint | Method | Admin TOTP | Effect |
|----------|--------|------------|--------|
| `/api/security/threats` | GET | no | The list, plus today's blocked and flagged counts |
| `/api/security/threats` | POST | no | List a digest by hand. Takes 64 hex characters, never a file upload - the browser hashes locally, so listing a sample never puts it on the machine it is meant to be kept off |
| `/api/security/threats/{sha256}/remove` | POST | yes | Delist |

Same asymmetry as the quarantine routes, for the same reason: adding an entry
only refuses more content, while removing one re-opens every ingress lane to
those bytes at once, so a stolen admin session alone must not suffice.

The machine owner can do all of it from a terminal instead:
`vaf security threats list | check <path> | add <path> --reason "..." | remove <sha256>`.
Same store, same events - the CLI is not a second implementation.

### For embedders

`inspect_upload`, `record_threat` and `UploadVerdict` are on the public facade;
`refuse_known_bad` (the boolean form, for lanes with no way to answer the sender)
and `inspect_upload_file` (streamed, for content already on disk) live in
`vaf.core.threat_db`. See [EMBEDDING.md](../EMBEDDING.md).

---

## Frontend surface

The dashboard renders as the "Overview" view of the Logs window
(`OverviewPane` in `web/components/NotificationsModal.tsx`), which is the
default view when the window opens: a hero worst-of roll-up over the module
rows, each opening a detail popup, plus the skills donut with the resolution
actions above.

The hero also carries **today's blocked count as a clickable badge**, opening
the unfiltered event list for the day. It exists because the roll-up reads
module STATES, and states alone let the shield print "no anomalies" on a day
when a HIGH-scored skill install had been stopped and an admin had overridden a
HIGH import - both visible only as two numbers in the skills panel. Two of
those counters now feed the roll-up as attention reasons, and the distinction
is deliberate: a BLOCK is the guard working (a count, like the firewall row
that stays green while reporting deflections), while an OVERRIDE (a human
stepping past a refusal) and a re-scan ALERT raise the shield to amber for the
rest of the day.

For admins the frontend polls `GET /api/security/alert-count`
every 60 seconds; a red dot appears on the sidebar Logs button while the
newest security event is newer than the per-browser seen marker (localStorage
key `vaf_logs_seen_ts`), and opening the security log marks everything seen.
Layout, colors, and the full window structure are documented in
[WEB_UI.md](../web-ui/WEB_UI.md).

---

## Testing

CI-guarded contracts (run with the repo venv):

- `tests/test_security_overview_route.py`: sandbox status derivation semantics
  (ok running/ephemeral, warn on docker down, honest hardening booleans from
  the live inspect payload).
- `tests/test_security_events.py`: dual sink, parseable log-line format, flood
  throttle, no-secrets field surface, firewall-module derivations.
- `tests/test_security_event_kinds_sync.py`: the kind registry against its
  readers - every emitted kind is declared, documented in the table above and
  labelled in the dashboard (in both message catalogs), with no dead rows. The
  scan has its own floor assertion, so a broken scan fails instead of passing
  while measuring nothing.
- `tests/test_skills_rescan.py`: post-install tampering surfaces (manifest
  updated to high, `skill_scan_alert` raised, clean sweep changes nothing,
  summary persisted).
- `tests/test_skills_dashboard_e2e.py`: installing a medium/high skill through
  the real scanner + registry flips the skills state to warn/critical.
- `tests/test_supervisor_scoping.py`: the supervised-units panel's backing API
  is caller-scoped (non-admins only see and cancel their own sessions' units).
- `tests/test_thinking_status_route.py`: the background-agent panel's snapshot
  is read-only, admin-gated, and carries only whitelisted request fields.
- `tests/test_threat_db.py`: the known-bad list itself (both hash families, the
  tombstone delist, the format tag, torn lines, the 0600 mode, both config gates).
- `tests/test_upload_scan_wiring.py`: every ingress lane above, driven through the
  real ingress function rather than the funnel alone, so a lane that stops asking
  fails here.
