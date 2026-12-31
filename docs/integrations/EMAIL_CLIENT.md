# Email Client Architecture

Design doc for VAF's email subsystem. Read this BEFORE changing any mail-related
file: the engine package `vaf/mail/` (`store.py`, `sync.py`, `parser.py`,
`imap_client.py`, `service.py`, `sender.py`, `compose.py`, `writeback.py`,
`supervisor.py`, `tool_bridge.py`, `migrate.py`, `addressing.py`), the routes
`vaf/api/mail_routes.py` and `vaf/api/email_routes.py` (the shared OAuth + accounts
hub), `vaf/core/email_accounts.py` (route-independent account-config SSOT),
`vaf/core/oauth_pkce.py`, `vaf/core/credential_store.py`, the agent tools
(`vaf/tools/mail_*.py`, `send_mail.py`, `read_mail.py`, `find_mail.py`,
`label_mail.py`, `mark_mail_answered.py`, `list_email_accounts.py`,
`reply_mail.py`, `manage_mail.py`), and the web surfaces
`web/app/mail/page.tsx` (three-pane `MailClientView`),
`web/components/connections/MailClient.tsx` (window modal) and
`MailAccounts.tsx` (in-client account panel).

Related docs: [CONNECTIONS.md](CONNECTIONS.md) (connection/channel model,
email account setup), [CONFIG_SCHEMA.md](../setup/CONFIG_SCHEMA.md) (email keys),
[USER_ISOLATION.md](../security/USER_ISOLATION.md) (scoping rules).

## What this is

ONE mail client. `vaf/mail/` is a real IMAP engine - per-scope local store,
incremental UID sync, push via IDLE, offline bodies, threads, full-text search,
HTML rendering, a durable write queue and native SMTP submission - and it is the
only mail lane there is. The earlier integration (a header-poll viewer over three
provider dialects, with its own store, routes and UI) was removed; so was the
`mail_engine_v2_enabled` flag that used to switch between them. There is nothing
left to toggle and no second implementation to keep in sync.

`mail_engine_write_enabled` is the one remaining switch, and it is NOT a rollout
flag: it gates writes back to the MAIL SERVER (flag/move/append replay). It
defaults to off, so the engine stays read-only against mailboxes until an admin
enables it. Local-first state (read marks, stars, archive, categories) always
applies immediately; sending is never gated by it, because a queued mail must be
able to leave.

Decisions that shaped this (owner-approved): the engine is IMAP-uniform (the
Gmail-API/Graph transports are gone); email stays OUT of the messaging channel
model (`KNOWN_CHANNELS`), so `send_to_user` cannot deliver via email, while it IS a
Front Office ingress channel (`FRONT_OFFICE_CHANNELS`, the ingress policy's `email`
entry); the sync engine's new-mail event (`supervisor.on_new_mail`) has one subscriber,
the answering lane in `vaf/mail/inbound.py` (see [FRONT_OFFICE.md](../agents/FRONT_OFFICE.md#mail)),
and no other automation trigger; message bodies are encrypted at rest via the secure_store DEK;
body-cache retention defaults to 12 months with headers kept indefinitely.

## Not built yet

Deliberately deferred, listed so nobody looks for them in the code:

- WebSocket delta events. The client polls every 60 s instead; the per-account
  `state` counter and the `email_state`/`email_delta` event shapes are designed
  (see "API and Web UI") but not wired.
- Gmail X-GM-MSGID cross-folder dedup - until it lands, `[Gmail]/All Mail` stays
  in the lazy sync tier.
- Server-synced drafts (compose is local until sent).
- Per-sender persistence of the remote-image opt-in (today it is per view).
- Mobile pass per [MOBILE_UI.md](../web-ui/MOBILE_UI.md).
- Body-aware phishing scoring: the scorer still sees only subject, snippet and
  sender, even though bodies are local now.
- Attachment listing/reading agent tools.
- Mailboxes where IMAP is administratively or contractually impossible (Microsoft
  365 F3/Kiosk licences, tenants with IMAP disabled) are NOT supported. The engine
  is IMAP-uniform by decision; such an account cannot be served.

## Architecture

### Engine (`vaf/mail/`)

- Store: one SQLite DB per user scope (`data_dir/scopes/<uuid>/mail.db`, WAL).
  Tables: `accounts`, `folders` (uidvalidity, uidnext, highestmodseq,
  special_use), `messages` (DB-assigned primary key; IMAP coordinates
  account/folder/UIDVALIDITY/UID stored as mutable server pointers, never as
  identity; flags + `server_flags` shadow copy for conflict diffs; References/
  In-Reply-To; thread id), `message_raw` (zstd-compressed RFC 822 blob up to
  ~256 KB, encrypted at rest; larger bodies fetched on demand via partial
  FETCH), `attachments` (metadata; payloads as files under the scope dir),
  `threads`, `ops` (durable operation queue), an FTS5 search index
  (unicode61, remove_diacritics 2) populated in the same transaction as
  ingest, plus a `schema_version` table (lazy migrate-on-open). Schema version 2
  adds `message_auth` (one verdict per message: who wrote it, did the sender
  authenticate), `cases`, `case_messages` and `sent_ids` (see "Verification and
  cases"); a version 1 store migrates on open, additively, and the verdicts of
  its existing rows arrive through the backfill. Invariant:
  every derived table (threads, FTS, counters) is rebuildable from raw
  messages + the server; reindex is a cheap command.
- FTS index, two forms. Preferred is **contentless** (`content=''`), which keeps
  the index without a second copy of every subject and body - the reason bodies
  can be indexed without doubling on disk. Deleting from a contentless table
  needs `contentless_delete=1`, i.e. SQLite 3.43+, and the store deletes from
  this index on every removal, purge and reindex. Older SQLite rejects that
  option while the table is being CREATEd, which used to take the whole store
  down with it; since `requires-python` allows 3.10, whose bundled SQLite on
  Windows and macOS predates 3.43, that is a real install and not only a CI
  matrix cell. So support is probed at schema creation and an ordinary,
  content-storing FTS5 table is used instead where it is missing: same
  INSERT / DELETE-by-rowid / MATCH / bm25 surface and the same tokenizer, at the
  cost of disk. Which form a database got is recorded in `schema_meta.fts_variant`,
  because that is a property of the file, not of the machine reading it. Note that
  simply omitting the option is not a fallback - a contentless table without it
  refuses `DELETE` outright.
- Sync: RFC 4549 baseline (cache keyed on mailbox+UIDVALIDITY+UID;
  UIDVALIDITY change wipes the folder cache; new mail via
  `UID FETCH lastseen+1:*`; flag/expunge resync via windowed FLAGS fetches in
  ~100-UID batches). CONDSTORE/QRESYNC only as capability-gated accelerators
  (Office365, Yahoo, GMX/web.de, T-Online lack them; iCloud's QRESYNC is
  buggy - use defensively). Gmail is modeled natively via X-GM-EXT-1
  (X-GM-MSGID, X-GM-THRID threads, X-GM-LABELS, X-GM-RAW search);
  Archive = remove INBOX label, Delete = MOVE to `[Gmail]/Trash`, never relying
  on the account's auto-expunge setting. MOVE with a COPY+EXPUNGE fallback that
  is UIDPLUS-gated (without UIDPLUS the op is parked rather than risking a plain
  EXPUNGE); SPECIAL-USE folder discovery with a localized well-known-name
  fallback table. New mail: one IDLE connection pinned to INBOX (re-issued
  ~every 25 min; a dead socket means resync now; periodic NOOP safety net for
  the Office365 IDLE bug) plus a periodic sweep of the other folders. Folder
  tiering: INBOX eager (headers+bodies), Sent/Drafts/Archive headers eager with
  bodies lazy, every other folder ON OPEN - the client issues a one-time
  `POST /api/mail/sync/{account}?folder=<name>` when an opened folder comes back
  empty.
- Workers: a MailSyncSupervisor asyncio task in the web backend (a subclass of the shared
  `vaf/core/sync_supervisor.SyncSupervisor`, which the calendar sync shares; started once per
  process by `start_supervisor()`, although a backend restart runs the server's lifespan again); one
  crash-isolated worker per account (synchronous IMAPClient driven via
  `asyncio.to_thread`), restartable individually so one broken account never
  stalls the others. It is the ONLY sync lane. CLI-only mode runs no workers
  (on-demand sync remains). Account selection: the sweep and the IDLE watchers
  poll only accounts passing `_wants_sync` - `enabled` AND `mail_enabled` (a
  calendar-safe mail delete clears it, and re-syncing would resurrect the
  messages the delete just purged) AND `auto_sync_enabled` (the per-account
  panel toggle; ignoring it would make switching auto-sync OFF *raise* the
  polling rate). The send drain deliberately runs over the wider `enabled`-only
  set, so a queued mail still leaves an account whose mailbox is no longer
  polled. Writes go through the durable op queue: UI/tools write the local DB
  immediately and enqueue idempotent operations (flag, move, append, delete)
  replayed against the server using the `server_flags` diff, with an atomic
  claim so two executors can never deliver the same send twice.
- Native send (`vaf/mail/sender.py`): one delivery core for every account.
  Dispatch by `(provider, imap_ready)`: `imap` -> SMTP password;
  `gmail`/`microsoft` AND `imap_ready` -> SMTP SASL XOAUTH2 (Gmail union token,
  Microsoft `microsoft_imap` token - the same lanes the IMAP client uses). An
  OAuth account that is not `imap_ready` has NO delivery lane and `send()`
  refuses PERMANENTLY with an error naming the fix (reconnect the account),
  logging a distinct NO_DELIVERY_LANE line. Refusing beats falling through to
  SMTP, which would attempt XOAUTH2 with a token that has no mail scope and turn
  a clear instruction into an opaque auth error; and 'permanent' beats
  'transient', which the outbox would retry five times and then park in silence.
  Delivery uses stdlib `smtplib` (every caller is synchronous - agent tool run or
  OpExecutor drain via `asyncio.to_thread` - so no event-loop bridge is needed and
  the SMTP conversation is driven step by step for honest hand-off
  classification). A `handed_off` flag flips at the DATA command: a failure before
  it is transient/permanent, at or after it is ambiguous (parked, never re-sent).
  To a server that offers SIZE (RFC 1870) MAIL FROM names the size of the message, so a mail
  over the server's limit is refused before it is uploaded.
  Every answer of the server is read, because smtplib's `mail()`, `rcpt()` and
  `data()` return a refusal instead of raising it: a refused MAIL FROM is transient
  (4xx) or permanent (5xx); any refused recipient stops the whole mail before DATA
  (RSET, nothing sent, the error names each refused address with its code;
  permanent when any refusal is 5xx, transient when all are 4xx), because the
  outbox has no "partly delivered" state to show; a refused DATA command or a final
  answer other than 250 after the dot is the server's definite "no", 4xx transient
  and 5xx permanent, and the ledger stamps it `failed`, never `sent`. Only a
  disconnect or timeout after DATA stays ambiguous.
  The stored Sent bytes are sent with their content verbatim, so the delivered
  Message-ID is byte-identical to the local copy and replies join the same thread;
  only the line ends change on the wire, to CRLF (RFC 5321 2.3.8, `_wire_bytes`),
  because a server hardened against SMTP smuggling refuses a bare LF in DATA. The
  stored bytes and the Sent APPEND keep their own line ends. Every lane
  queues through `MailService.queue_send` (the one send funnel): the compose
  window with its undo window, the agent's `send_mail`, `reply_mail` and
  `forward_mail` tools with no delay and an immediate drain
  (`deliver_queued_sends`), and a Front Office answer as a held draft. The funnel
  mints the Message-ID on the sending address's own domain (a case anchor when the
  mail belongs to a case), records it in `sent_ids` before the wire, and
  `writeback._op_send` stamps the delivery, files the Sent copy on plain IMAP
  when writes are enabled, and marks the answered mail (`reply_to_pk`, or the
  `In-Reply-To` resolved through `pk_by_message_id`) so the inbox stops saying it
  waits. Before the funnel the three tools built the wire bytes themselves and
  left no local copy and no answered mark on plain IMAP. Bcc is
  stripped from the delivered wire and rides the SMTP envelope only;
  `normalize_recipients` lives in `vaf/mail/addressing.py`, next to its matching
  counterpart `header_addresses` (the complete lowercased mailboxes named in one
  header string), which the per-address queries of both mail stores and the
  contact timeline's direction rule use so that `ann@example.com` never matches
  `joann@example.com`. The same module is the one place an address header is parsed:
  its `getaddresses` and `parseaddr` are the standard library's, strict by default,
  and on a Python whose stdlib predates the strict parsing (3.10.11 and 3.11.9, the
  last Windows and macOS installers of those series) it applies the fix's checks
  itself, so `me@example.com <stranger@example.org>` never reads as mail from the
  address in the display name. `strict=False` is the lenient parse, used by the case
  token scan so one bad mailbox does not hide a good one beside it.
  `tests/test_mail_addressing_strict.py` compares the emulation with the stdlib's own
  strict parser and refuses a direct `email.utils` parse anywhere else in `vaf/`. `writeback._op_send` is the only caller of `sender.send`;
  the tools reach it through the outbox.
- Libraries: IMAPClient (BSD-3) as the IMAP driver, stdlib `smtplib` for SMTP
  submission (every caller is synchronous, so an async SMTP client buys nothing;
  aiosmtplib was declared for a while, never imported, and has been dropped - do
  not re-add it without a caller that needs it), stdlib `email` with
  `policy.default` for parsing (per-message error
  boundary: a malformed message must never abort a folder sync), nh3 (MIT) for
  HTML sanitization, zstandard for blob compression. aioimaplib is rejected
  (GPL-3.0). bleach is EOL - never adopt it.
- Auth lanes: (1) password / app password (GMX, WEB.DE, mail.com, T-Online,
  iCloud, Yahoo, AOL, consumer Gmail, Zoho, Fastmail, mailbox.org, Yandex,
  Mail.ru and the European access providers) served by ONE provider table,
  `MAIL_PROVIDERS` in `vaf/core/email_accounts.py`. It carries the server
  settings AND the reason a login gets refused, and `IMAP_SMTP_DEFAULTS` is
  DERIVED from it, so a provider can no longer arrive with hosts but without
  guidance - which is exactly how thirteen preset domains ended up sharing two
  help texts. `auth_failure_hint()` answers for every domain, known or not: an
  unknown one gets the generic "check the password and the provider's own IMAP
  settings" advice rather than nothing. `test_imap_login` attaches it only when
  the SERVER refused the login, and the account route additionally returns it in
  parts (`hint_detail`: provider, auth kind, whether IMAP has to be switched on,
  the help page) so the panel renders it in the reader's language instead of
  English prose. Providers with no server of their own (Proton behind Bridge,
  Tuta without IMAP) are in the table but out of the host presets, so nothing
  defaults them to a foreign host; (2) Google OAuth-IMAP via
  XOAUTH2 (`https://mail.google.com/`, a restricted scope) - the mail connect
  requests it up front as a UNION that still contains calendar, so ONE consent
  yields a working account and the shared token keeps the calendar sync alive
  (`vaf/core/calendar_sync.py` pulls and pushes with it);
  (3) Microsoft OAuth-IMAP via XOAUTH2
  (`https://outlook.office.com/IMAP.AccessAsUser.All` + `SMTP.Send` +
  `offline_access`; basic auth is retired). Microsoft needs TWO consents by
  construction: its IMAP/SMTP tokens live on the outlook.office.com resource and
  cannot be combined with Graph scopes in one token, and `calendar_client` reads
  the Graph record. VAF ships a Google client id; Microsoft requires an
  admin-configured one, and the account panel disables the button when it is
  missing (`GET /api/email/oauth-status`).

### API and Web UI

- `/api/mail/*` serves all mail data: status, folders, threads, messages, bodies,
  attachments, search, compose/send with undo, the op queue, the image proxy and
  account CRUD. Object vocabulary follows JMAP (RFC 8621) naming for
  Mailbox/Thread/Email shapes, but VAF does NOT implement the JMAP wire protocol
  (deliberate no-overengineering decision).
- `GET /api/mail/threads` rows carry the inbox's `waits`, `waits_reason`, `done` and
  `answered_by_agent` (the rule `vaf.core.inbox.mail_thread_state` and the done marks the
  inbox window reads, see [INBOX.md](INBOX.md)); a read-flag change through
  `PATCH /api/mail/messages/{pk}/flags` and a sync that saw new mail, flag updates or
  vanished messages announce `inbox_changed` to the person's browsers (the sync
  supervisor's `on_change` observer, registered by the web server). The mail window shows
  the same amber "Waits for you" chip on a thread row as the channel windows and the inbox,
  and its list header offers the "N waiting for you" button that opens the next waiting thread.
- `/api/email/*` is the shared OAuth + accounts hub ONLY: oauth start/callback/
  status plus account CRUD/test/verify. It is not mail-specific - the Calendar
  wizard mints its consent through the same `/oauth/start` (calendar_routes has no
  OAuth endpoint of its own) and the Connections tile and Calendar dashboard read
  `/accounts`, which is why the module outlived the mail teardown. The callback
  path is registered verbatim at Google and Azure, so renaming it by one character
  breaks sign-in for mail, calendar and cloud at once;
  `tests/test_email_routes_surface.py` pins the surviving path set as data.
- HTML rendering: sanitized server-side with nh3 at the trust boundary (scripts,
  handlers and dangerous URL schemes stripped, `cid:` parts resolved from the
  store), rendered into a sandboxed `srcdoc` iframe whose CSP is
  `default-src 'none'; img-src data: <origin>; style-src 'unsafe-inline'`. Remote
  content is blocked by default. See "Remote content and tracking" below for what
  the opt-in proxy does and does not protect - the summary version is not enough
  for a privacy review.
- WebSocket deltas (designed, not wired - see "Not built yet"): a per-account
  monotonic `state` counter with `email_state` + `email_delta` events, a client
  that detects a gap resyncing via REST, events scoped at the EMIT site
  (`push_update_to_user`) and never broadcast. Every new event field must be
  forwarded explicitly in `web/app/page.tsx` (known dropped-field bug class) and
  covered by a CI guard.
- UI: the mail client is an in-app WINDOW MODAL (`MailClient.tsx`, same 95vw x
  90vh chrome as the other connection dashboards) opened from the Connections
  "Email" tile - NOT a standalone full-screen route; the `/mail` URL is only a
  direct-access fallback rendering the same `MailClientView`. Three-pane layout:
  folder sidebar (special-use folders with unread/total counts, collapsible
  labels), conversation list, reader. The gear opens the in-client account panel
  (`MailAccounts.tsx`), which owns the whole account surface: list with
  IMAP-ready state, add an IMAP account (test then save, with host/port overrides
  for IMAP *and* SMTP), connect or reconnect Gmail/Microsoft through the shared
  OAuth hub, verify, label, auto-sync toggle, calendar-safe remove. Desktop and
  mobile per [WEB_UI.md](../web-ui/WEB_UI.md) /
  [MOBILE_UI.md](../web-ui/MOBILE_UI.md).

### Agent tools contract

Ten mail tools plus the cross-channel `inbox` (its mail lane lists the threads, see
[INBOX.md](INBOX.md)): `read_mail`, `find_mail`, `send_mail`, `reply_mail`,
`forward_mail`, `archive_mail`, `delete_mail`, `label_mail`,
`mark_mail_answered`, `list_email_accounts`. They keep the row/body output shapes
the earlier tools had and read the engine store internally. The destructive verbs
are deliberately NOT on the front-office allow-list. `delete_mail` is trash-only:
it MOVEs to the trash folder and never expunges.

**A folder is named by the part it plays, and a missing folder says so.** The name a mailbox
gives a special folder depends on the provider and its language: a German Gmail keeps its sent
mail in `[Google Mail]/Gesendet`, Exchange in `Sent Items`. `MailStore.folder_matches` resolves
what a caller calls a folder, for the search, the thread list and the message list alike, and
it does so PER ACCOUNT (only the selected one when the call names an account): the account's
own folder of that name first, then a role (`inbox`, `sent`, `drafts`, `trash`, `spam`,
`archive`) or any provider's well-known name for a special folder (`SPECIAL_USE_FALLBACK`, the
table the sync classifies folders with, now kept in `vaf/mail/store.py`; `[Gmail]/All Mail` is
`\All` there, the whole mailbox again, not an archive), then a name in another case. Per
account, because one account's folder literally named `Sent` must not stop the word from
meaning another account's `Gesendet`. A folder that means nothing in the mailbox makes
`find_mail` and the mail lane of `inbox` answer `Tool Error: this mailbox has no folder '...'.
Its folders: ...` (`tool_bridge.unknown_folder`) instead of "no match"; `find_mail` also counts
the folders of an account only the legacy store holds, because its search read those rows too.
Live incident: the agent searched `[Gmail]/Sent Mail` in a German Gmail,
got "No emails matching", and told the person a mail sent the evening before had not gone out.
Guard: `tests/test_mail_folder_roles.py`.

**A send the person ordered in the web chat waits for them.** `send_mail`, `reply_mail` and
`forward_mail` took the person's word as the decision and delivered in the same turn: in a live
incident a mail left to a real external address the moment the person asked for one to be
written. A chat turn on the web surface now passes `hold=True` into `queue_send`, so the message
is BUILT (bytes, Message-ID, ledger row) and parked as a held draft, and the tool answers that
nothing was sent. The chat turn ends there, and the card in the conversation sends, edits or
discards it, and so do `vaf outbox send|discard|edit`
and the mail window's own draft buttons (a send from the card or the mail window wakes the chat
the draft came from, `outbound_hold.wake_after_send`). Deleting that chat discards the drafts
that still wait in it, archiving keeps them; the decision itself is
[`vaf/core/outbound_hold.py`](../../vaf/core/outbound_hold.py) and the switch is
`outward_send_hold`. A request of the Veyllo App's own agent is held the same way, whatever the
switch says (its text may carry what that agent read elsewhere; the card waits in the web UI's
Veyllo App room, and the device that asked shows the same draft as a confirmation card with every
recipient, the subject, the attachment names and the whole text: Yes sends it, No discards it,
and no answer in ten minutes leaves it waiting in the web UI; one decision wins on both
surfaces, see [VEYLLO_APP.md](VEYLLO_APP.md#the-apps-agent-can-ask-your-agent)). Every other lane is untouched: automations, workflow steps, other channel
turns, the Front Office answer and a timer the person scheduled all send as before, because
nobody is there to click.

**Addresses in other scripts are delivered.** `иван@пример.рф` and `alice@bücher.de` go out
like any address; `vaf/mail/addressing.py` gives every address its envelope form
(`envelope_address`). A domain outside ASCII becomes its A-labels under strict IDNA2008 (RFC
5891-5893, the `idna` package's `alabel`; ASCII letters in such a label are lowered first,
which DNS treats as the same name). Measured on the alternatives: the standard library's
`idna` codec (IDNA 2003 with nameprep) turns `faß.de` into `fass.de` and a full-width
`ｅxample.com` into `example.com`, and UTS46 mapping still folds the full-width letter, the
`ﬁ` ligature and the Roman numeral `ⅷ`; each of those is another, separately registrable
domain, so a mapping codec hands the mail to a stranger. For every label IDNA2008 accepts,
the A-label is `xn--` plus the label's raw punycode, which is the bracket the cards show
beside the address, so the card names the domain the mail goes to. A local part outside ASCII
stays as written and needs the server's SMTPUTF8 (RFC 6531): such a mail is built with raw
UTF-8 headers (RFC 6532, `compose.UTF8_POLICY`; the default policy would replace the address
with an encoded word and drop it), sent with `MAIL FROM:<...> SMTPUTF8 BODY=8BITMIME`, and
edited on its card with the same policy (`compose.revise_message`), so a revision keeps every
recipient. Every other mail keeps ASCII headers, with the A-label in its addr-specs and the
names RFC 2047-encoded; a mail whose addresses are all ASCII is built byte for byte as before.
The op payload keeps the addresses as written, which is what the cards show and mark. The
Message-ID VAF mints on the sending address's domain (a case anchor included) carries that
domain's A-labels, because a Message-ID is never UTF-8, and the SMTP login of an account on such
a domain uses its A-label form as well: smtplib writes AUTH in ASCII. NAMED BOUNDARY: an account
whose own address has a local part outside ASCII cannot log in through smtplib at all, and its
sends fail with a permanent error.

Whether a server offers SMTPUTF8 is read after its last EHLO, and a server without it is
refused PERMANENTLY before any credential is spent and before `MAIL FROM` ("... does not
accept addresses with characters outside plain ASCII before the @ ... Nothing was sent."), so
a held draft goes back to `held` with that reason. Every SMTP session records the answer in
the account's own state (`smtp_utf8`: `offered`, `checked_ts`, written by `writeback._op_send`
through `MailStore.set_account_state`, whose read and write share one write lock because the
answering lane writes its cursor into the same JSON from another thread). A "no" younger than
seven days (`SMTPUTF8_RECORD_MAX_AGE_SEC`) refuses the next such mail in `queue_send`, before
any card; an older one lets the send ask again, and an ordinary send to a server that gained
the extension clears it. NAMED BOUNDARY: `queue_send` opens no SMTP connection (it holds a
scope, not the account's SMTP settings), so the first such mail from an account with no record
is decided by the server at send time.

What is still refused, in `queue_send` before anything is built or queued, for every recipient
and the account's own From address: `UndeliverableAddress`, a `ValueError` with a `code` and the
`address` as written. `domain`: IDNA2008 refuses the domain (`alice@ｅxample.com`, `a@ﬁle.com`,
a Kelvin sign that `str.lower()` would turn into `k`); `domain_case`: the domain is valid only
in small letters (`a@ПРИМЕР.рф`) or its A-form is longer than 253 octets; `local_part`: the
part before the @ holds a control or surrogate character, in any script (`a\x00b@example.com`
included); `smtputf8`: the record above. Its text shows the address as the cards do, in ASCII
marks (`alice@<U+FF45>xample.com [xn--xample-hy68a.com]`), names no protocol, says "Nothing was
queued." and ends with the next step. The agent's tools answer `Failed to send email: ...` (no
draft, no card), `POST /api/mail/send` answers 400 with `detail` (that text), `code` and the
shown `address`, and the compose window says the refusal in the reader's language by its code
(`mailV2.compose.refused.<code>`, the address marked and in its own `<bdi>` as on the draft
cards); a code it has no sentence for shows the server's text inside its "Could not be sent"
line, and any other failure keeps the generic one. A Front Office answer logs `REPLY FAILED`
with the code's phrase (`UndeliverableAddress.reason`) and without the address, sets its case to
`failed` and the thread's inbox row says so (`waits_reason = "reply_failed"`, see
[FRONT_OFFICE.md](../agents/FRONT_OFFICE.md#mail); for an answer already in the outbox the op
executor writes that case status, so a sweep or a retried op that ends the send keeps it
true and an `ambiguous` hand-off never claims the answer did not leave), and a send
refused for an address is written to the app log the same way (`SendResult.refusal`), while
the draft keeps the whole text for its card. A look-alike that IS a
valid domain (`alice@exаmple.com`, a Cyrillic а) is delivered, not refused: the cards show what
does reach them through `vaf/core/shown_text.py`, the address first and whole, every character
outside plain ASCII marked. A Sent APPEND of a UTF-8 mail to an IMAP server without
`UTF8=ACCEPT` may be refused; that tail is best effort and logged (the mail was sent). Guards:
`tests/test_mail_international_address.py` (the envelope, the headers, a socket stub with and
without SMTPUTF8, the record, the window's codes against every catalogue) and `tests/test_mail_non_ascii_recipient.py` (the refusals on
every surface).

The agent can ASK what became of a draft: the `list_drafts` TOOL (`vaf/tools/list_drafts.py`,
not the `MailService.list_drafts` method below) reads the same ledger as the card, this chat's
drafts or one by its ref (`mail:12`), sent, discarded, replaced or still waiting. It is the
outbox's own word; the Sent folder confirms a mail later, once the sync has it.

What the person sees is the whole mail: `list_drafts` (and the unified row `pending` builds
from it) carries every recipient (`to`, `cc`, `bcc`) and the attachment names from the op's
metadata, because a card that showed the To line alone let a Bcc or a document go out unseen.
Sending is one function on every surface, `release_held_draft` (the card's route, `vaf outbox
send` and `POST /api/mail/drafts/{op_id}/send` all call it): it releases the op, drains the
account, and reads the outcome BY STATE. `done` is delivered, `pending` is released to the
sweep, and both answer ok. `failed` means the transport answered and the mail did not leave:
the op goes back to `held` with the reason in `last_error`, so every surface keeps the draft
(`MailService.draft_state` reads it as `failed` with the error) and the next Send starts with
a fresh attempt budget (`approve_op` resets `attempts`; `MAX_ATTEMPTS` bounds what the sweep
tries on its own after one approval). A `failed` op whose ledger stamp is `ambiguous` was
handed to the server and never confirmed: it goes back to the person as `ambiguous`, the
approval itself refuses it (`approve_draft`), and only a discard ends it, because SMTP has no
idempotency key and nobody may send it twice on the person's behalf.

**Editing a held draft keeps it the same mail.** `MailService.revise_draft` changes the subject
and the text INSIDE the stored RFC822 bytes (`compose.revise_message`: the plain part is
replaced with the same format=flowed encoding, the Subject header in its own position) and in
the payload fields an API sender builds from, in one UPDATE (`MailStore.revise_held_op`), and
marks the op `edited`. Every recipient, the Bcc, the Message-ID and every attachment stay byte
for byte as built, so what the person approves is still what leaves. Only a `held` op can be
revised, and not one whose last attempt may have gone out (`ambiguous`). A draft a newer one
replaced is a discard with `replaced_by` on the op (`MailStore.discard_op`), so every reader of
the op state keeps its meaning. An empty subject is stored as "(No subject)", the header the
message carries. `list_chat_drafts` lists, for the cards in one conversation, every draft that
chat still has held plus the newest decided ones (the history is bounded, the open drafts are
not), in the card's words (`chat_draft`): a released op the outbox has not delivered yet
(`pending`, `sending`) is `sending`, only `done` is `sent`, and a parked `failed` op is
`ambiguous` when it may have gone out (the ledger's stamp, or `reclaim_stale_ops`'
`INTERRUPTED_SEND`). A confirmed failure is sent again from the card: the op goes back to
`held` and through `release_held_draft` like any draft.

**A decided mail keeps its words, not its message.** An op holds the built RFC822 message
(`raw_b64` in its payload, attachments included) for as long as it can be sent: `held`,
`pending`, `sending` and `failed`, the last without a time limit, because the person can still
retry it. The UPDATE that sets `done`, `discarded` or `cancelled` removes the message
(`MailStore.mark_op`, `discard_op`, `cancel_op`), so a crash leaves the old state with the
message or the new one without it. The Sent copy is filed before `done`. Recipients, subject,
text and the names of the files stay in the row, and the card and `list_drafts` read those.
Nothing leaves one of the three states: every state change names the state it starts from.
An op without its message is never sent: `_op_send` refuses it for good. Every connection sets
`PRAGMA secure_delete`, so removed content is overwritten in the database file. The write-ahead log
beside it (`mail.db-wal`) can hold it longer: the supervisor empties the log once per 20 hours, when
no mail is waiting to leave (`MailStore.maybe_empty_log`). A VAF backup taken before the decision
holds the message until that backup is rotated, and what a disk or a file system keeps of
overwritten blocks is not VAF's to say.

SQLite reuses the space of what was removed but never shrinks the file. After a sweep the mail
supervisor therefore gives it back once per 20 hours at most, for every scope with a mail account
(`supervisor._tidy_store`, `MailStore.maybe_compact`): only from 64 MiB of unused space on
(`COMPACT_MIN_FREE`), not while a mail is being sent, and only with twice the size of the content
free on the disk. An attempt that fails leaves the file as it was. Writers wait meanwhile, and a
send that was claimed right before writes its outcome when the store is free again
(`OpExecutor._recorded`, up to ten minutes for one send), so a delivered mail is not left as a failed one. SQLite
keeps a temporary copy in the system's temp folder, without a name and readable by this user only;
it holds the messages of waiting mails as the store does, not encrypted. The supervisor runs in the VAF
service, so a machine where only `vaf run --local` is used keeps the larger file.
Guarded by `tests/test_mail_decided_messages.py`.

The agent stamps `username` + `user_scope_id` into tool kwargs at dispatch
(`agent.py`) and the workflow engine does the same (`workflows/engine.py`); tools
never trust model-provided identity. Whether a caller may be served at all is
decided in ONE place, `mail_utils.mail_v2_active(store_username, user_scope_id)`:
the store is scope-keyed with no username dimension, so a legacy per-username
caller (username set, NO scope) has no store of its own and serving it would
resolve through the local admin scope and hand that caller the ADMIN's mailbox,
reads and writes. That caller is refused, matching the two layers that already
refuse it (`email_sync_store`'s `_legacy_user` branch and
`sync_supervisor.collect_email_accounts` (the mail supervisor's `_collect_accounts`), which never syncs `email_config_by_user`
accounts). Such an install heals itself: the user reconnects the account once and
lands on a scope-keyed config. Guards: `tests/test_mail_tools_import_guard.py`
(no tool imports the FastAPI route module) and `tests/test_mail_tools_v2.py`.

`vaf/core/email_sync_store.py` and `vaf/mail/tool_bridge.py` survive on purpose:
`label_mail` and `mark_mail_answered` reach the engine store through the former's
dual-write, and the latter's merge keeps an account the engine does not sync
readable rather than blanking its mailbox.

### Mail Composer

The drafting assistant in the compose box (`POST /api/mail/composer`, the button
row in `ComposeModal`). It writes a reply from the thread, or rewrites text the
user already typed. It writes INTO the textarea and stops there: the user reads it
and presses Send. There is no auto-send, no draft persistence and no new agent tool.
(The answering lane's held drafts are a different thing: outbox rows written by the
Front Office turn, see "Verification and cases" and FRONT_OFFICE.md; the Composer
never writes one.)

Do not confuse it with `vaf/mail/compose.py`, which builds the RFC 822 message
that goes on the wire. The Composer never produces or sends a message.

**One Composer, several windows.** The Composer is not mail's alone: every window
with a conversation and a compose box gets the same assistant, and the mail-shaped
part is deliberately small. `vaf/core/composer.py` is the shared, IO-free core:
the `ComposerProfile` (the fence tag, the ROLE and OUTPUT sections, the label of
the user's own side and the VOICE rule around it), the budgeted newest-first
allocation (`assemble`), the untrusted fence and `neutralize`, the memory message,
the follow-up turns and `clean_output`. It ships two profiles, `EMAIL` and `CHAT`
(a messenger chat from the channel message store, with `build_chat_context`).
`vaf/core/composer_lane.py` is the IO every Composer route shares: the settings
(the `mail_composer_*` keys govern the Composer wherever it appears), the memory
lookup (which a messenger window points at that chat's own memory namespace as
well, see below), the local-model loading and the ONE tool-less streamed
completion, booked on the calling window's usage lane. `vaf/mail/composer.py` keeps what is true of
mail only: quoted tails and signatures to strip, the Sent folder deciding whose
message it is (`is_own_message`, `build_thread_context`), the one-line quotes
from other threads. Every Composer turn, in whichever window, is still exactly one
tool-less model completion of its own; what the shared core prevents is a second
IMPLEMENTATION of the prompt and the call, not a call per window.

**UI.** The compose window is two columns. Left: the message, with a larger editor
and a light-mode toggle so a draft can be proof-read the way the recipient will see
it. Right: a CHAT with the Composer - the exchange scrolls above, the input sits
below, and Enter starts a turn. The footer carries Cancel and Send on the left and
the two Composer actions (Draft, Rewrite) on the right.

Assistant turns in the chat show a short result line, not the draft text: the draft
is already on the left in full, and repeating it would push the actual exchange off
screen. Each assistant turn also states how much of the thread was read, which is
not decoration - a draft written from 3 of 11 messages is a different artifact than
one written from all of them, and only the assembler knows which happened.

Follow-ups ("shorter", "now more formal") replay the exchange, so the model refines
what it just wrote instead of starting over from the thread. Prior assistant turns
are previous drafts, and a draft was written from mail text, so they are neutralized
on the way back in: otherwise a payload that survived into draft one could break the
fence for draft two. The replay is capped at 8 turns of 2000 characters each - every
assistant turn is a whole draft, and the thread is the part of the prompt that must
not get squeezed out.

**Containment is structural, not textual.** Mail bodies are attacker-controlled,
and the phishing filter does not read bodies (see the phishing bullet under Safety
layers). So the Composer makes exactly ONE model call with `tools=None` and
`tool_choice="none"`. An injected instruction in a mail can therefore change what
the draft SAYS, which the user is about to read anyway, and nothing else: there is
no tool to call, no op enqueued, nothing sent. Prompt hygiene sits on top of that,
not instead of it:

- Three messages, always: system rules, then the untrusted fence, then the trusted
  operator turn. Everything the user typed is in the LAST message; everything an
  attacker wrote is inside `<untrusted_email_thread>` in the middle one.
- `neutralize()` defuses the fence tags in body text, subjects and sender names.
  Without it a mail containing the closing tag ends the untrusted region early and
  the rest reads as operator input - the cheapest injection there is, so it has its
  own test.
- A flagged anchor refuses the request (409). Other flagged messages collapse to a
  placeholder line, keeping the thread shape without the payload.
- `tests/test_mail_composer_guards.py` pins the no-tools, no-op property so a later
  refactor cannot quietly hand this lane a tool.

**Prompt shape mirrors the main agent**, deliberately, so the two do not drift into
different mental models of the same job: an English system prompt in `##` sections
(ROLE / UNTRUSTED CONTENT / OUTPUT / HONESTY), then memory as its OWN system
message under the main agent's heading `## Memory context (relevant to this query)`,
then the untrusted fence, then the conversation. The memory section is present even
when retrieval found nothing, carrying an explicit "nothing matched" - also the main
agent's behaviour, and informative: "you looked and there is nothing" is different
from "you never looked".

**Which language.** The correspondent's, by default: the reply is written in the
language of the message being answered, even when the instruction is typed in
another one, because the instruction says WHAT to say, not which language to say
it in. An explicit language request in the instruction ("auf Deutsch", "answer in
English") overrides that default. The earlier rule let the instruction's language
win on its own, and a Turkish chat got a German reply because the instruction was
German.

**Whose words are whose.** Each message in the assembled thread is labelled with
who wrote it, and the user's own messages carry `from: YOUR USER (wrote this)`. The
`## VOICE` section then tells the model to read those for HOW the user writes -
greeting, sign-off, formal or casual, terse or long, which language - and to match
that register without copying wording. With no message of the user's own in the
thread it is told to use a plain neutral register and NOT to invent a personal
style; the panel says which of the two happened, so an off-sounding draft is
explainable rather than mysterious.

Ownership is decided by the FOLDER, not the From header (`is_own_message`, with
`folder_special_use` now travelling from `store.thread_messages`). A From header is
trivially forged, and a message wrongly labelled as the user's own would be read as
an example of how they write - handing an attacker the voice of every future draft,
and a claim of authority inside the fence. A message in this mailbox's Sent folder
genuinely left it. The address list is only a fallback for folders a provider never
classified, and it is refused outright for anything in Inbox, Junk or Trash, which
is precisely where a forged From lands.

**The user's own knowledge** is retrieved the way the main agent and the voice agent
retrieve it - `composer_lane.knowledge` calls `turn_memory_context` with the caller's
scope, gated only on `memory_enabled`, with `memory_rag_k` (the main agent's own key)
rather than a number invented here. In the WhatsApp window the lookup also names the
chat's own memory namespace (the session id the bridge builds for that number), so a
draft for a person the agent once answered knows what was agreed with them; the mail
window never names one, which a test pins, so a mail draft cannot reach a contact's
namespace. UNCONDITIONALLY, and deliberately so: a composer that only
sometimes remembers who you are is worse than one that never does, because you
cannot tell which run you got. The query is the user's instruction, their prompt for
this turn exactly as `task.input_text` is the main agent's; with nothing typed it
falls back to the subject of the mail being answered so a bare "write a draft" still
gets memory. That fallback is mail-controlled text and therefore lets a subject line
influence WHICH memories are retrieved - a narrower version of what the main agent
already does with any message handed to it. Results ride in the memory system
message, never inside the fence. Residual risk, stated rather than hidden: notes and
mail share one context, so an injection can still try to get the model to write
those notes INTO the draft. The prompt forbids it and the user reads the draft
before sending, but a user who sends unread can be walked into disclosing their own
material - which is what `mail_composer_memory_enabled` is for. A memory outage
degrades to "no notes", never to "no draft".

**Older mail from other threads** (`mail_composer_mailbox_search_enabled`, OFF by
default) quotes what the user asked about from the rest of the mailbox, using the
FTS5 index the store already keeps - no vector lane, no second copy of anyone's
mail. Same query rule as the memory lookup, for the same reason: the query is the
user's instruction, never mail text. The extra rules exist because these are the
LEAST verified messages in the prompt (the user never opened them): hits run
through the phishing scorer and flagged ones are dropped entirely rather than
placeholdered, the open thread is excluded, snippets are capped at 4 x 500
characters, rewrite mode never searches at all, and the result goes INSIDE the
fence - it is other people's correspondence, which is precisely what the fence is
for. Off by default because it widens what untrusted mail can reach a prompt from
"the thread you have open" to "anything matching a word you typed".

**Local model.** A cold local model is LOADED, not reported. The route asks the
running agent (`agent.load_model()`, the same call automations, thinking runs and
the headless runner make) through the loader VAF's web interface registers on the
lane (`composer_lane.set_local_model_loader`; the agent is the one the server
registered, so the lane imports no web module, and a process without the web
interface has no loader and only waits), then waits for `/health` for up to 90 s, and only
reports a failure if the model genuinely does not come up. It emits a notice frame
first so the panel can say why nothing is happening - a silent minute of
"writing ..." while a multi-GB GGUF maps from disk is indistinguishable from a
hang. Telling the user to go start the model themselves is not an answer the chat
lane gives either.

**Thinking providers.** A reasoning model (Veyllo, DeepSeek) thinks before it
writes, inside the same output budget, and no request parameter switches that off
on the Veyllo gateway (`enable_thinking`, `thinking.type=disabled` and
`reasoning_effort=none` were probed and ignored). Two consequences are handled.
The output cap (`mail_composer_max_output_tokens`, 2500) is sized so the reasoning
leaves room for the reply: at the earlier 800 a typo-ridden instruction was
deciphered for 790 tokens and nothing was left. And when the budget still runs out
inside the reasoning, the gateway closes the think block and sends that same
reasoning once more as the answer; the tags are stripped as designed, so the copy
would land in the compose box as a draft. `composer_lane.reasoning_leaked` catches
it by shape (the answer equals, or is a prefix of, what stood inside the think
block) and the panel says the model spent its budget thinking (`reasoning_only`)
instead of showing "The user wants me to ...".

**Budget.** Characters, not tokens: there is no real tokenizer on this path (the
repo has two different chars-per-token heuristics and a tokenizer only for the
local GGUF lane). 12000 chars total, 4000 per message, 8 messages, clamped to
2000-40000. That is roughly 3.5-4.5k tokens, well inside the 32768 `n_ctx` floor.
Allocation is newest-first because a reply answers the latest message; the anchor
keeps a 2000-char floor even when the budget is smaller, since a reply written
without the message being replied to is useless. Quote tails and signatures are
stripped first - the biggest win and lossless, because a quoted block IS an earlier
message of the thread and is included separately. What still does not fit becomes a
one-line summary, and anything beyond that is COUNTED and stated in the prompt;
a silent drop would let the model answer confidently about a thread it half saw.

**Why no RAG lane** (asked for, deliberately not built): a thread is 2-10 messages
and assembles from the local store in single-digit milliseconds. The repo already
made this call once - `headless_runner` inlines documents under 24000 chars in FULL
because top-k retrieval "silently drops pages the query does not semantically
match", and for a reply the dropped line is the price or the deadline. A lane would
also copy mail bodies into pgvector (a second at-rest location with its own
deletion cascade) and inherit the RAG memory charter. If threads that exceed the
budget become common, retrieval is the right fallback THEN, and additive.

### Fail-closed scoping

Every service call takes an explicit `user_scope_id`; `MailService` raises without
one and there is no silent fallback to the local admin. Account config resolves
`email_config_by_scope[user_scope_id]` first and never falls back across scopes;
`email_config` is the local admin's blob and `email_config_by_user` is a legacy
layout that is never served from the engine store. All three lists change only through
the mail routes and the account helpers (`email_accounts.save_email_config`): both
settings saves (`PATCH /api/config`, the WebSocket `save_config`) drop them for every
caller (`Config.ROUTE_OWNED_KEYS`). A save sends the page's scoped view
back, so merging it set the local admin's `email_config` to None and replaced the other
accounts' entries, and a hand-written body could point another account's IMAP or SMTP host
at a server that then received its stored credential. Deletion is explicit: removing
a mail account deletes its rows, blobs, FTS entries, queued ops and mail
credentials - but a shared gmail/microsoft OAuth token is NEVER revoked, because
the calendar sync resolves accounts by that provider; the entry survives with
`mail_enabled=False` so it disappears from the mail list while the calendar keeps
syncing (`calendar_sync.wants_calendar_sync` keeps such an entry on purpose). Deleting a user removes the scope directory and all credential keys.

## Verification and cases

Written for the same reader as the remote-content section: it says what the mail
client can know about a sender and what it cannot, because an answer sent to a
spoofed mail is the one mistake an agent must not make for its owner.

### Two questions, answered once at ingest

Every message gets a verdict row in `message_auth` (schema version 2) in the same
transaction as its envelope, computed from the bytes fetched at that moment (a
message too large to cache still gets its row). Two independent questions, two
independent answers, never mixed:

1. **Did a person write this?** `vaf/mail/classify.py` (`classify_machine`) reads
   headers and MIME structure in a fixed order: a bounce (`multipart/report;
   report-type=delivery-status`, RFC 3464, or a null `Return-Path` from a mailer
   daemon), a read receipt (`disposition-notification`, RFC 8098), a calendar
   invitation (`text/calendar` with a METHOD), an auto-reply (`Auto-Submitted` other
   than `no`, RFC 3834; `X-Auto-Response-Suppress`, MS-OXCMAIL; the `X-Autoreply`
   family; `Precedence: auto_reply`), a list (`List-Id`, `List-Post`, `Precedence:
   list`, RFC 2919 and 2369), our own mail coming back (a Message-ID in `sent_ids`,
   or an own address as From), bulk mail (`Precedence: bulk` or `junk`, a
   `Feedback-ID`, a `List-Unsubscribe` without a list, a bulk category, or the
   inbox's lexical no-reply rule `is_automated_sender`, which can only add a verdict,
   never remove a header one), and a null reverse-path on anything else. The kind
   is stored as `machine_kind` with the deciding header as `machine_reason`.
2. **Is the From address who it claims to be?** `vaf/mail/authenticity.py`
   (`verdict`) reads the `Authentication-Results` header the account's OWN provider
   wrote (RFC 8601): the topmost header whose authserv-id matches the account's
   `trusted_authserv_id` (exact or dot-suffix, so `mx4.messagingengine.com`
   matches `messagingengine.com`); every other copy is untrusted and ignored.
   Microsoft 365 and outlook.com write the header without an authserv-id (`spf=`
   first, a stray tenant token, `action=` instead of `policy.action=`, a
   `compauth=` pair), so `auth_profile: microsoft` reads the topmost id-less header.
   The verified signals are `dmarc=pass`, or a `dkim=pass` or `spf=pass` whose
   domain is ALIGNED with the From domain (RFC 7489 section 3.1: equal, or an
   ancestor of it; a signature by a child of the From domain is deliberately not
   aligned, which is stricter than DMARC relaxed mode and fails safe without a
   public suffix list). `compauth=pass` is Microsoft's heuristic composite and
   never verifies on its own; `dmarc=bestguesspass` is not a pass; ARC is recorded
   and never a pass by itself (VAF trusts the provider's DMARC verdict, it does not
   evaluate seals). The result is one of four states: `verified` (aligned_by dmarc,
   dkim or spf), `via` (a pass exists on another domain, Gmail's "via" state, the
   domain kept as `via_domain`), `unverified` (a trusted header with no pass, or
   `dmarc=fail`), `unknown` (no trusted id learned for the account, or no matching
   header). Identity flags ride beside the state, because DKIM and DMARC bind the
   From field but never judge its meaning: `reply_to_mismatch` (Reply-To outside the
   From domain's tree), `own_domain_spoof` (a mail claiming one of the account's own
   domains, or one of the owner's own addresses, that did not verify), `dmarc_fail`,
   `no_message_id`, `multiple_from`. A provider's shared domain (`gmail.com`,
   `web.de`, every domain in `email_accounts.SHARED_MAIL_DOMAINS`, which is derived
   from the provider table) is never an own domain: it belongs to every customer of
   that provider, and treating it as the owner's flagged every other Gmail user as a
   forgery and hid their mail from the agent. For such an owner the address carries
   the claim. The owner's own address with no Authentication-Results header at all is
   not flagged either: that is the owner's own copy (the Sent folder, a draft), because a
   provider stamps only mail it received. One that carries a header keeps the flag, the
   provider's failing one or one the trusted id does not match, because an unmatched
   header is what a message relayed from elsewhere brings.

What an IMAP client cannot do, stated so nobody looks for it: it cannot re-run SPF
(that needs the connecting IP and MAIL FROM at SMTP time, and the `Received`
lines it did not add are not evidence, RFC 5321 section 7.6). It COULD re-verify
DKIM from the stored raw bytes with a DNS lookup of the selector's key (RFC 6376
section 2.2 names MUAs as verifiers); that lane is not built: it needs two new
dependencies (`dkimpy`, `dnspython`) and a DNS lookup inside the sync worker, and a
rotated or revoked key turns an old signature unverifiable (RFC 6376 section 5.2).
The verdict is therefore computed once, at receipt, from the provider's header, and
replaced only by an explicit backfill under a new policy; it is never re-derived
live. The residual assumption is RFC 8601 section 4.1: the provider strips forged
copies of its own authserv-id before delivery (Gmail, Microsoft and Fastmail do).

### Learning the provider's id

Sender verification is on by default. The trusted authserv-id is per account
(`email_config_by_scope[...].accounts[]`: `trusted_authserv_id`, `auth_profile`
rfc8601|microsoft|none, `authserv_source` mailbox|manual, `authserv_learned_at`,
`authserv_samples`, `aliases`) and is never typed from memory. It comes from one of
three places, in this order:

1. **Set on the account**, learned before or typed by hand
   (`PATCH /api/mail/accounts/{id}`, `authserv_source: manual`).
2. **Known for the provider.** A provider whose id is a fact rather than a guess
   carries it in the provider table (`authserv_id` on the `_PROVIDER_RECORDS` row in
   `vaf/core/email_accounts.py`; today Gmail's `mx.google.com`, read off real delivered
   mail), found by `email_accounts.known_provider` from the OAuth provider, the IMAP
   host or the address's domain. Microsoft needs no id (the `microsoft` profile, from
   the account's provider). Nothing is written onto the account; the panel shows
   `authserv_source: provider` with the provider's name.
3. **Learned from the mailbox.** `MailService.learn_sender_check` reads the topmost
   authserv-id, the topmost header and the From domain of the account's newest inbox
   messages (`MailStore.inbox_auth_samples`), accepts the majority when enough samples
   agree at ninety percent (`authenticity.learn_authserv_id`), recognises the Microsoft
   id-less form (`looks_microsoft`), saves it and recomputes every stored verdict under
   the new policy. It runs after every sync on its own (`MailService.settle_verification`,
   called by the sweep in `vaf/mail/supervisor.py` and by the Sync button's route), and
   on the account panel's **Sender check** button
   (`POST /api/mail/accounts/{id}/learn-auth`). The automatic learn asks for more
   evidence than the button: at least twenty samples from at least five different
   sender domains (`AUTO_LEARN_MIN_SAMPLES`, `AUTO_LEARN_MIN_DOMAINS` in
   `vaf/mail/verification.py`), because nobody looks at its result. A mailbox at a
   provider that writes no header of its own shows only what senders put there, and a
   few forged headers from one sender in a new, nearly empty mailbox must not become the
   trusted id. The button keeps three samples, since whoever presses it sees what was
   learned and from how many mails.

The same pass after every sync recomputes each verdict computed under another policy
(`MailService.reassess` over `backfill_verification`, which reads the header snapshot
every verdict row keeps in `headers`, so a message whose raw bytes were never cached
or were evicted by retention still gets its verdict; a migrated row without a snapshot
is re-parsed from its cached raw; at most 5000 rows per pass, the next sync goes on).
A newly known provider id or a changed rule therefore reaches the mail already stored,
not only new mail. Until an id is known every sender stays `unknown`, the badge shows
nothing, and the panel says it sets itself up once the inbox holds enough mail.
`policy_key` on every verdict names the policy it was computed under (trusted id,
profile, own addresses, own domains), which is how the pass knows a row is stale. A
stale trusted id is the one way to get a wrong verdict (a forged header carrying an id
that is not the provider's would be read), which is why the id is learned from the
mailbox and shown next to its sample count.

### What reads the verdict

- Every `/api/mail` read response carries `auth` per message (thread rows: the newest
  message's) through `MailService.attach_auth`, in the shape of
  `verification.summary`: `state`, `source`, `aligned_by`, `via_domain`, `dkim_domain`,
  `from_domain`, `dmarc`, `flags`, `machine_kind`, `machine_reason`.
  `GET /api/mail/messages/{pk}/verdict` returns the full row with the reasons and
  the header snapshot.
- The mail window shows Gmail's three states on the thread row and in the reader
  header: a green shield for a verified sender (with the method and domain), a grey
  shield for "via", a warning shield for an unverified sender, red when the mail
  claims the owner's own domain; machine mail shows its kind instead. Nothing while
  the state is unknown, so the badge keeps its meaning. The inbox's mail rows carry
  the same summary as `verification`.
- The phishing scorer (`mail_utils._phishing_score`) reads the row's `auth`: an
  own-domain spoof or a DMARC failure adds 5, a Reply-To mismatch 2; and the
  trusted-sender-domain bypass applies only to a row whose verdict is `verified` (or
  carries none): a trusted domain that did not authenticate is exactly the mail a
  spoofer sends. Look-alike domains are not scored (see the filter's reach below).
- The inbox (`vaf/core/inbox.py`): a bounce, a read receipt, an auto-reply, a list
  message or a null reverse-path is bulk mail whatever its label (a header fact
  outranks the tab, the way the Junk folder does), the kind `bulk` keeps the person's
  primary label as the last word (it is partly a guess), and machine mail never
  waits for an answer; a calendar invitation is the one machine kind a person sent
  and keeps waiting.
- The agent rows (`_agent_row`) carry `auth`, so the mail tools and the Front
  Office lane can read the state without a second query.

### The send ledger and cases

`sent_ids` remembers every Message-ID VAF sends (`MailStore.record_sent_id`, written
at enqueue so the row exists before the wire; `mark_sent_delivery` stamps the
delivery), which is what lets `classify_machine` recognise our own mail re-entering
the mailbox. `cases` and `case_messages` (a conversation the agent answers in, its
participants and status, and how each message was attributed to it) are created
by the same migration; the attribution and the answering lane that fill them are
described in [FRONT_OFFICE.md](../agents/FRONT_OFFICE.md). No CLI command exists
for the verdicts: the mail client has no command group at all today, and the
verdict is reachable through the agent rows and the routes; a `vaf mail` group is
the named boundary here, to be built when a headless install measurably needs one.

## Remote content and tracking

Written for a privacy or enterprise review. It states the limits as plainly as the
protections, because the code comments here previously overstated both and that is
the kind of error a reviewer is entitled to catch rather than inherit.

### Two layers, and which one is the trust boundary

1. **The sanitizer** (`MailService._sanitize_html`, which hands the mail allowlists and its
   attribute filter to the shared `sanitize_html` in `vaf/core/html_sanitize.py`, the one
   nh3 call in the tree) is the trust boundary. Tag and
   attribute allowlists kill every classic remote vector - `srcset`,
   `picture`/`source`, `video poster`, `iframe`, `object`/`embed`, `link rel`,
   `@font-face`, `form action`, `base href`, `meta refresh`, external SVG refs,
   `background=` - and `img@src` is dropped unless it is `cid:` or a small
   `data:image/*`. Inline `style` is dropped whole if it can reference an external
   resource: `url(`, `image-set(`, `src(`, `expression(`, `@import`, or ANY
   backslash (a single backslash is a CSS escape, so `u\72 l(` renders as `url(`).
   Every drop increments `blocked_remote`, so the reader is told.
2. **The iframe CSP** is the second layer, not the first. It exists because a
   sanitizer bug must not become a leak - and it earned its keep: three style
   payloads (`u\72 l(`, `image-set()`, `src()`) did reach the frame with a
   third-party URL intact while reporting `blocked_remote == 0`. The CSP refused
   the fetch, so nothing leaked, but nothing warned either. Both holes are closed
   and pinned by `tests/test_mail_service_sanitizer.py`. The lesson stands: any
   OTHER consumer of `_sanitize_html` (an agent tool, an export, a future mobile
   view) has no CSP behind it, so the sanitizer must be correct on its own.

### What loading images actually does

Clicking "Load images" re-fetches the body with `allow_remote=true`; the sanitizer
then rewrites each `img@src` to `/api/mail/image-proxy?url=<original>`. The browser
requests it from VAF's own origin, and the backend fetches the image.

**Protected:** the reader's browser identity. Exactly three headers go out (`Host`,
`User-Agent: VAF-Mail-ImageProxy`, `Accept: image/*`) - no cookies, no Referer, no
real User-Agent, no Accept-Language, no DNT. The handler takes no `Request` object,
so it cannot forward one by accident. Also: SSRF-guarded (resolve once, pin the IP,
ports 80/443 only, private and metadata addresses refused), redirects not followed,
`Content-Type` must be a single raster type from the allowlist in `vaf/core/safe_media.py` (png, jpeg, gif, webp, avif, bmp, ico) and the response carries that table's canonical type, never the sender's string - a check on "starts with `image/`, is not SVG" passed `image/png, text/html` (two headers joined), and browsers take the last type of such a list. 5 MB cap, `nosniff` on the response. Inline parts (`/api/mail/messages/{pk}/parts/{ref}`) use the same allowlist and serve anything else as `application/octet-stream`.

**NOT protected, and this is structural rather than a gap to be fixed:**

- **The reader's IP is not hidden.** VAF's backend runs on the reader's own machine
  (uvicorn binds `127.0.0.1`), so the sender's host observes the same public or NAT
  egress address a direct browser fetch would have used. What the proxy removes is
  the fingerprint, not the address. Only a deployment where the backend runs
  elsewhere changes this - and there the observed address identifies the
  ORGANISATION, which under some threat models is worse than one workstation.
- **Tracking still works.** A tracking pixel's payload is not the image bytes, it
  is the retrieval of a per-recipient URL. That URL is forwarded verbatim including
  its query, there is no server-side cache, and there are no tracker or 1x1
  heuristics. On a click the sender learns that this recipient opened this message,
  and when - with a MORE accurate read timestamp than an auto-loading client would
  give, because the fetch happens on the click rather than on delivery. Blocking by
  default is the protection; the proxy is not an anti-tracking device.
- **DNS is not private.** The hostname is resolved before the SSRF verdict, so the
  resolver (and transitively the sender's authoritative nameserver) sees the lookup
  even when the fetch is then refused. No DoH/DoT.

### Managed networks

`system_proxy_for` (`vaf/network/binding.py`) makes the image proxy honour the
conventional egress-proxy variables, so an organisation that forbids direct
outbound traffic can see and filter what the mail renderer fetches - and so image
loading works there at all. `https_proxy`/`HTTPS_PROXY` for https targets,
lowercase `http_proxy` only for http (the uppercase form is attacker-influenced in
CGI-style deployments), `no_proxy`/`NO_PROXY` matched by exact host, dot-suffix or
`*`, and a non-http proxy value ignored rather than half-applied. The
lowercase-only rule is a POSIX-only protection: Windows environment variables are
case-insensitive and Python mirrors that, so there the two names are one variable
and nothing distinguishes them. Acceptable, because the CGI vector needs a CGI
server mapping request headers into the environment and VAF runs that way on no
platform - but a guarantee that holds on one OS has to say so, and asserting it
everywhere is what made the test pass locally and fail on the Windows runner.

There is deliberately no config key: the environment variable IS the operator's
control, and a second switch to override the first would only create drift. With no
variable set nothing changes.

Behind a proxy the guarantees shift, and the shift is the point: pinning an IP is
impossible through CONNECT, so the proxy performs egress control and name
resolution. VAF keeps the check that still works - a host that resolves LOCALLY to
a private or metadata address is refused before the URL is handed over - and passes
through only split-horizon names the local resolver does not know.

## Safety layers (must survive any rebuild)

- TLS enforced and not disableable: `ssl.create_default_context()` for IMAPS /
  SMTPS / STARTTLS; port 465 implicit TLS, otherwise mandatory STARTTLS.
- SSRF guard: `assert_safe_remote_host` before every IMAP/SMTP connect;
  private hosts only via admin-only `email_allow_private_hosts`.
- Credentials never in config, never returned to tools/agents; account ids
  masked in logs (`_mask_account`: first 3 chars + `***`; never log full
  provider response bodies).
- Phishing visibility split (inbound prompt-injection defense): suspicious
  messages are hidden from agent mail tools while the human mail client still
  shows them with a warning. The client re-surfaces this via
  `MailService.annotate_visibility`, which shims the store row fields
  (`from_addr`->`from`, `snippet`->`body_snippet`, `category`) into the SSOT
  scorer `mail_utils.annotate_messages_with_agent_visibility` and stamps
  `suspicious_for_agent` / `suspicious_reasons` onto every `/api/mail` read
  response (threads, thread detail, messages, search); the reader renders a
  warning banner and the conversation list a warning badge. Config keys
  `email_agent_phishing_filter_enabled` / `_score_threshold` /
  `_trusted_sender_domains` (all admin-only).

  What the scorer reads, with its points: the provider's spam category 10, an
  `xn--` From domain 3 (`punycode_domain`), social-engineering words 2, an executive
  name on free mail 3, a phishing pattern 1, and from the row's stored verdict
  (`auth`, see "Verification and cases") an own-domain spoof 5, a DMARC failure 5
  and a Reply-To mismatch 2. The trusted-domain bypass applies only to a verified
  row. NAMED BOUNDARY: look-alike domains are not scored. The `xn--` rule sees only
  the A-label form, so the same internationalised sender written in U-labels scores
  0, and a mixed-script domain (`pаypal.com` with a Cyrillic а) scores 0; nothing in
  the tree tells a confusable from a legitimate IDN, and marking every non-ASCII
  domain would hide every such sender at the default threshold. The cards mark such
  addresses (`vaf/core/shown_text.py`); the scorer does not.
  Know the reach of this filter before relying on it, because it is narrower than
  "the agent is protected from mail": it runs at the two LIST call sites
  (the mail lane of `inbox`, `find_mail`) and drops whole messages there. `read_mail` does not
  run it and returns the raw body. The scorer never looks at body text at all, so a
  message whose sole content is an instruction to the model scores zero. Nothing
  wraps or marks mail as untrusted before it enters the prompt - tool results are
  appended verbatim as `role: "tool"`. Once mail text is in the MAIN agent's
  context there is no allow-list in front of the tools (the front-office list only
  covers contact-initiated turns), so an injected instruction can reach shell,
  filesystem, mail-send and messenger tools; only a few of those confirm.
  Consequence for anything NEW that feeds mail to a model: containment has to be
  structural - no tools on that call - rather than a filter that a crafted body can
  talk its way past.
- Answered indicator: the store tracks `answered_at` (set when a reply is
  sent); `store.list_threads` exposes an `answered` count (plus the newest message's id, folder, special use and answered mark, which the inbox reads to say whether the last word was ours) and the client shows
  a reply marker on answered conversations and "Answered on {date}" in the reader,
  so a mail is not answered twice.
- Gmail-style categories: Gmail's inbox tabs
  are NOT labels - they are saved searches over hidden system categories, so
  `FETCH X-GM-LABELS` carries no tab at all and the original label mapping could
  never match (verified against a live mailbox: every ingested message was stamped
  `primary`). The category is therefore resolved with `SEARCH UID lo:hi X-GM-RAW
  "category:<tab>"`, one search per tab (promotions/social/updates/forums), scoped
  to the UID range being ingested and to the inbox, degrading to `primary` on any
  error. The client shows a category chip on non-primary conversations and a
  relabel picker in the reader. Categories are applied on INSERT only, so a manual
  relabel is never overwritten by a later sync. The inbox window hides a thread under a
  bulk label (promotions, social, updates, forums, newsletter, spam, junk, marketing,
  notifications, ads), in the Junk folder, or unlabelled from an automated sender, and
  lists primary and every label of the person's own; the relabel picker is the person's
  way to hide or show a sender there (see [INBOX.md](INBOX.md)). A sender rule's answer
  is stored even when it says primary, so a person's primary relabel reaches the sender's
  later mail on every provider.
- Sender-rule learning on relabel (deliberate: every relabel learns a rule):
  `PATCH /api/mail/messages/{pk}/category` runs `relabel_and_learn` ->
  it relabels the one message, derives a sender pattern from its From header
  (`email_accounts.pattern_from_from_addr`, the one SSOT copy re-exported by
  email_routes), upserts a `sender_category_rules` entry
  (`email_accounts.upsert_sender_rule`), then backfills EVERY stored mail from that
  sender (`MailService.apply_sender_rules_backfill`, also exposed standalone at
  `POST /api/mail/messages/apply-sender-rules`). The response carries `updated`
  (count changed) so the client refreshes the list when the backfill touched more
  than the one mail. All of it is a LOCAL classification (nothing written to the
  mail server), normalized to lowercase/underscores/64-char cap, and NOT gated by
  `mail_engine_write_enabled`. The rule is ALSO applied at
  ingest (`ImapSyncEngine._apply_sender_rules`), where it overrides the
  provider tab - without that a learned rule only ever relabelled EXISTING mail
  and silently missed every new arrival, which is the opposite of what `label_mail`
  promises. Rules are read once per sync run and the matching itself stays in the
  config SSOT (`apply_sender_rules_to_category(..., rules=...)`).
- Connecting mail requests engine-capable scopes up front. For Google the
  mail connect passes `imap=true`, so ONE consent yields an account the engine can
  serve; the IMAP scope set is a union that still contains calendar, so the shared
  token keeps Calendar working. Without this every newly connected Google account
  was born unable to use the DEFAULT mail engine and needed a second consent round
  forever - a permanent state, not a migration step. Microsoft is different BY
  CONSTRUCTION: IMAP/SMTP tokens live on the outlook.office.com resource and cannot
  be combined with Graph scopes in one token, and `calendar_client` reads the Graph
  record - so the Microsoft mail connect keeps minting Graph first and the mail
  token is a second, unavoidable consent. There is therefore no "upgrade" concept
  in the UI: an account that cannot serve the engine offers the ordinary
  **Reconnect** action, which runs the same sign-in as connecting
  (`GET /api/email/oauth/start?provider=..&imap=true&account=<email>`). The account
  panel starts it itself so it works on the standalone `/mail` route where the setup
  wizard is not mounted. `account` becomes the OAuth `login_hint`, without which a
  multi-account user reconnects whichever mailbox the browser is signed in as (the
  identity comes back from the token, not the request). Consent completes in the
  system browser, so the panel polls and re-checks on window focus. The tab is taken
  in the click and sent to the address once the start answers (`web/lib/authTab.ts`,
  shared by the mail, calendar, cloud and MCP sign-ins): opened only after the fetch,
  a browser with its popup blocker on refused it silently once the click was more
  than a few seconds old. A tab refused anyway leaves the address as a link in the
  waiting banner. A
  password/app-password account is IMAP-capable by definition and never carries
  `imap_ready`, so the UI gates that badge on the provider too.
- Silent-failure classes the single-lane design depends on. Each one fails without
  a word, and with no second lane to fall back to each would be permanent:
  - A send with no usable lane is classified `permanent`, not `transient`. A
    transient verdict is retried five times and then parked, and nothing read that
    state - the compose dialog reported success and the mail never left. The client
    now polls `GET /api/mail/ops` (which also returns `last_error` and the subject)
    and shows a banner for parked sends. The banner is ACTIONABLE
    (`POST /api/mail/ops/{id}/retry`, `DELETE /api/mail/ops/{id}`, both only valid
    on a `failed` op): a parked send that can be neither retried nor dismissed is a
    warning the user can never clear, which is exactly what the first live test hit
    - the parked op predated the XOAUTH2 fix, so a retry succeeds now.
  - The message list clears on a failed load and carries a header naming the folder
    it belongs to. Keeping the previous rows made a failed reload indistinguishable
    from the selected folder's real content (live test: the drafts folder appeared
    to contain inbox mail).
  - Folder unread/total badges are re-read on the 60-second refresh and after every
    action that changes them (opening a thread, archive/trash, sync). They were
    fetched ONCE with the status on mount, so every badge froze at whatever it was
    when the client opened - `list_folders` costs well under a millisecond for ~50
    folders, so there is no reason to fetch it only once. The Sync button also
    reports a refusal: the route answers 200 with `{ok: false}` for an account with
    no usable connection, which used to produce a spinner and nothing else.
  - `import_legacy_artifacts` is keyed PER ACCOUNT (`legacy_import_done:<id>`, JSON
    value carrying `attempts`; a bare-timestamp marker from the store-wide era still
    counts as done). It ran once per account but marked itself done store-wide, so
    the first account to sync consumed the marker and every later account lost its
    labels and answered markers. It is also NOT marked done while legacy rows have
    no counterpart in the store yet - the first sync is UID-bounded, so an older
    mail deserves another try - with `_MAX_ATTEMPTS` bounding rows that never
    arrive. It now also runs on the manual `POST /api/mail/sync/{id}`, not only on
    the supervisor sweep (a user with auto-sync off never got it).
  - Adding a password account for an address already connected via OAuth is
    REFUSED (`email_accounts.oauth_provider_for`): it would replace the entry, and
    `calendar_client` resolves calendars by exactly that provider, so the calendar
    lost the account without a word. The error points at Reconnect, which grants
    everything the engine needs.
- Lazy folders: `sync_account` covers the eager/headers tiers only; other
  folders sync ON OPEN. Nothing was requesting them, so every label stayed
  permanently empty - the client now issues a one-time
  `POST /api/mail/sync/{account}?folder=<name>` when an opened folder comes back
  empty, then re-reads.
- Account list in the client: `GET /api/mail/status` returns the UNION of the
  engine store's accounts and the configured mail accounts, with config-only entries
  marked `synced: false`. The client renders those with a "needs IMAP re-consent"
  hint that opens the account panel, instead of dropping them - listing only the
  store would make an account still awaiting re-consent look deleted.
- High-risk outbound gate in `send_mail` (exec-impersonation to free-mail,
  high-risk request language, attachment-exfiltration wording, coercive
  urgency) requiring an explicit confirm re-call. The word list lives ONLY in
  `mail_utils.py` (`_EXEC_IMPERSONATION_WORDS`), the free-mail domains ONLY in the
  provider table (`email_accounts.SHARED_MAIL_DOMAINS`, derived from
  `MAIL_PROVIDERS`); `send_mail.py` imports both - do not create copies.
- Attachment sending resolves paths under the shared per-user filesystem
  jail (`compute_user_jail` in `vaf/tools/filesystem.py`, same mechanism as
  LibrarianTool/WriteFileTool): a non-admin user cannot attach files outside
  their own data. Symlinks are resolved at check time and the real path is
  re-checked. The attachment is opened as the file that was checked (`walk_allowed`,
  `JudgedEntry.open`), and its BYTES are read inside the jail window and embedded in the
  MIME, for every account. An attachment that is no longer the checked file ends the send, and
  the answer says that no mail was sent (the non-imap_ready delegate that used to read
  paths in the transport is gone). Guarded by `tests/test_mail_config_and_jail_guards.py` and
  `tests/test_checked_file_is_opened.py`.
- The attachments of one mail may take 50 MiB together (`mail/service.ATTACHMENTS_LIMIT`),
  because the whole message is built and kept in memory and in the outbox. `send_mail` stops
  reading at the limit and says that no mail was sent; `queue_send` refuses the same for a caller
  that brings its own bytes. The server's own limit, often smaller, is the server's to say (see
  "Native send").
- Rate limiting: failed IMAP credential tests feed the per-IP login limiter.

## Registry copies checklist (CLAUDE.md Rule 2)

Any mail change that adds tools, config keys, or events must update ALL of:

1. Mail-tool kwargs-injection tuples: `agent.py` (search for the mail tool
   tuple in `execute_tool` dispatch) AND `workflows/engine.py` (same tuple).
2. `front_office_tools.py` allow-list (decide deliberately; destructive mail
   verbs stay out).
3. `thinking_mode.py` `_SENT_TOOLS` (any new outbound mail tool).
4. `context.py` pruning allow-list and `agent.py` `_NONPROGRESS_TOOLS`.
5. `agent.py` email keyword heuristics and send-success phrase list.
6. `config.py` DEFAULTS + admin gating (`GLOBAL_CONFIG_KEYS` /
   `GLOBAL_CONFIG_KEY_PREFIXES`; `email_agent_` and
   `email_allow_private_hosts` are admin-only) + CONFIG_SCHEMA.md row AND its
   key-count line (guarded by `tests/test_mail_config_and_jail_guards.py` and
   `tests/test_speech_config_schema_sync.py`).
7. `web/app/page.tsx` WebSocket field forwarding for every new mail event.
8. `mailV2` strings in BOTH `web/messages/de.json` and `web/messages/en.json`
   (de is the master and the fallback; no CI guard compares the two catalogs).
9. [CONNECTIONS.md](CONNECTIONS.md) email section and this document.
10. `outbound_hold.MAIL_HOLD_TOOLS` (any new tool that puts mail on the wire must be
    parked on the person's own chat turn like its three siblings, or it is the one
    door left open; guarded by `tests/test_outbound_hold_wiring.py`).

Not every item applies to every change, and saying so beats leaving a reader to
guess: the Mail Composer touched 6, 8 and 9 only. The verification round
(schema v2) touched 8 and 9 and the per-account fields, which live inside the
account entries rather than in `config.py DEFAULTS`; it adds no tool, no
WebSocket event and no config key. It adds no tool, so the tool
tuples, the front-office list, `_SENT_TOOLS` and the pruning allow-list are N/A;
it adds no WebSocket event, so item 7 is N/A.

## License ledger (pattern sources; never copy code)

Architecture patterns studied: Thunderbird incl. Panorama (MPL-2.0),
Mailspring + Mailspring-Sync (GPL-3.0), Geary (LGPL-2.1+), Evolution/EDS
(LGPL-2.1), K-9 Mail / Thunderbird for Android (Apache-2.0), Nextcloud Mail
(AGPL-3.0), Roundcube (GPL-3.0+), Cypht (LGPL-2.1), jmap-perl (MIT), Dovecot
(MIT/LGPL-2.1), Notmuch and isync/mbsync (GPL, read-only inspiration).
The strict address checks in `vaf/mail/addressing.py` follow the behaviour of
CPython's fix for CVE-2023-27043 (PSF-2.0), written anew for the older runtimes.
Protocol algorithms come from IETF RFCs (freely implementable): 2177 (IDLE),
3676 (format=flowed), 4315 (UIDPLUS), 4549 (offline sync), 5256 (threading),
5890-5893 (IDNA2008), 6154 (SPECIAL-USE), 6531 (SMTPUTF8), 6532 (UTF-8 headers),
6851 (MOVE), 7162 (CONDSTORE/QRESYNC), 8621 (JMAP data
model). Runtime dependencies: IMAPClient BSD-3-Clause, idna BSD-3-Clause,
nh3 MIT (ammonia MIT/Apache-2.0), zstandard BSD, optional DOMPurify
Apache-2.0/MPL dual. GPL/AGPL projects are pattern references only.
