# Connecting the Veyllo App

The Veyllo App talks to your own agent on your VAF: you chat with it from anywhere, it sends
you its messages (reminders, automation results, sub-agent results), and your agent can hand
a task to the Veyllo App (`user_phone`). This page says how the link works,
what each party can see, what it costs and where its limits are.

The code lives in `vaf/core/app_link/` (its module docstring names the pieces), the routes in
`vaf/api/app_link_routes.py`, the terminal commands in `vaf/cli/cmd/devices.py` and
`vaf/cli/cmd/relay.py`.

## Two ways, one protocol

- **Through the Veyllo relay** (from anywhere). VAF opens ONE outbound connection to the
  relay, and only while it is needed: a relay QR code was scanned, or a device uses the
  relay. Without that there is no connection at all. The relay forwards bytes between the
  app and VAF; nothing reaches VAF through it except the link protocol of paired devices.
  The sign-in, the web UI and the API are never reachable through the relay.
- **Directly** (`wss://<address>:<https port>/api/app-link`). The Veyllo App reaches VAF on
  the local network or through your own VPN on the device. Offered only while Local Network and
  its TLS are on (the protocol is `wss` only); the address is admitted like every other
  connection ([NETWORK_FEATURES.md](../setup/NETWORK_FEATURES.md)). Nothing is sent to
  Veyllo for these messages and they cost nothing.

Both ways carry the same bytes: a TLS 1.3 session between the app and VAF that ends inside
VAF (ALPN `vaf-link/1`). The relay only adds a 17-byte envelope (`0x01` and a 16-byte
connection id). A relay QR code that also lists direct addresses lets the app switch to the
direct way later without pairing again.

## Pairing

Pairing happens in the web UI, in **Settings, Connections, Veyllo App**
(`web/components/connections/VeylloAppSetupWizard.tsx`):

1. The window walks through numbered steps, the current one ringed: first what the app can
   do, then what Veyllo sees on each way and what each way costs, each under its own heading
   (the cost names no amount and links the prices on veyllo.app in the UI's language), then
   it asks for **your own** 2FA code, typed into the footer between Back and "Show QR code".
   A code that is empty or not six digits, or one VAF calls wrong or spent, marks the field
   red for a moment. That opens a
   pairing window for your account for ten minutes; nobody can create a QR code for another
   account, an admin neither. With the relay switched off and no direct address either, the
   window says pairing is not possible and asks for no code.
2. VAF shows a QR code, drawn on this machine (the routes answer it as a PNG; no renderer
   elsewhere ever sees it), with the time it is still valid. Below it a switch chooses the way:
   **Veyllo Relay** (from anywhere, charged per message, Veyllo sees only metadata) or
   **Local** (only on your own network or over your VPN, free, nothing through Veyllo).
   Switching issues a new QR code without a second 2FA code and withdraws the earlier one.
   While an admin has the relay switched off there is no switch, only the Local code. The QR
   code carries a one-time value of 32 random bytes, the fingerprint of this machine's local
   certificate authority, and for the relay a separate relay value. Everything secret sits in
   the URL's fragment, which a browser never sends; the code is valid for ten minutes and is
   neither logged nor stored on disk.
3. The app creates a key in the device's hardware store, checks VAF's certificate against the
   authority's fingerprint from the QR code, and sends a certificate request with the
   one-time value. VAF checks the request first (a bad one does not use up the code), then
   the code: a code used once is "used", an unknown or expired one "expired", a second
   pairing while one waits for confirmation "busy".
4. The window asks "Is this your device?" and shows the device's model, platform and app version
   and its key fingerprint (four groups of hex, exactly as the app shows them). Only after you
   confirm, within two minutes, is the device created, its certificate issued by VAF's separate
   device authority, and the Veyllo App switched on for your account. The window then says
   "Connected" with the device's model; in the app, your VAF is called "Main-Agent (VAF)".

The window asks the server every two seconds while it is open, visible and the pairing is still
running. Closing it (the X, Escape, a click beside it) withdraws a QR code that is still live
and refuses a device that is waiting for the confirmation, so no pairing nobody watches stays
open. Refused, expired and failed pairings each say what happened and offer a new code. Where the
device list was written by another version of VAF, nothing is added to it: the confirmation answers
`{"state": "failed", "reason": "list_format"}`, and the window says that VAF has to be updated first.

Every refused pairing is a security event (`app_pairing_refused`), every paired and removed
device too (`channel_paired`, `channel_unpaired`).

The protocol's vectors (the QR code, the frames, the fingerprint) are in
`tests/fixtures/app_link/`, made by `scripts/app_link_vectors.py`. File transfer ids (`xfer`)
are 16 random bytes as base64url without padding (22 characters).

## What each party sees

- **The relay (Veyllo)** sees that this installation has an instance, how many devices are
  members, their IP addresses, when they connect and how many bytes flow. It cannot read the
  content and cannot act as VAF: the app checks VAF's certificate against the authority from
  the QR code, and VAF knows a device only by its certificate. A relay that changes, replays,
  reorders or cuts bytes ends the session; a relay that moves one device's stream to another
  connection id still gets that device, because the id never decides who is talking. The
  relay's connection goes only to the API's host (`relay_api_base`) or `relay.veyllo.com`.
  VAF resolves that name itself, checks that the address is public and connects to that one
  address (IPv4 first, no fallback to another), with TLS checked against the name. Behind a
  site proxy the proxy resolves the name instead, as it does for all of VAF's outbound
  connections. A redirect of the relay is followed only to the relay's own address and port.
  A session that has not said who it is gets 20 seconds and small frames only.
- **The agent in the Veyllo App** uses your VAF as a tool and reads its answers with the app's
  own chat model; there is no switch for that. The pairing window says so in one sentence and
  links Veyllo's privacy policy (https://veyllo.app/legal/privacy), which names it.
- **Google and Apple** see when a push notice reaches the device (it carries no content).
- **The app is closed source.** The end-to-end promise holds against the relay, not against a
  changed app. When you use Veyllo's models in the app, that content goes to Veyllo.
- **A paired Veyllo App can release the tools kept off chats.** A tap on its card runs one
  call of the host shell, host Python, SSH, FTP and the other tools kept off messaging
  channels for your account ([below](#tools-in-the-app-chat)); for an admin account, which
  the account allowlist does not limit, that includes the host shell. Unpairing the device
  takes that away.

## Messages, replies and the Veyllo App being away

Your message becomes a turn of your agent in your account's one Veyllo App chat; the account
comes from the device, never from the message. The reply streams to the Veyllo App and ends
with its final text. It is the text a messenger gets (`_prepare_channel_outbound`), so a file
link VAF wrote arrives as the path it opens; while it streams, a link still waiting for its
closing `[/link]` is held back and follows as that path once it closes (`before_open_link` in
`vaf/core/terminal_text.py`), so the app never shows its markup. The streamed text comes from
the link's listener on VAF's event port (`_on_agent_event` in `vaf/core/app_link/bridge.py`):
each generation round your agent's turn publishes for your chat, stamped with your account, so
it is the text the web chat shows, with a password you typed in the chat as `[redacted]`. Named
boundary: the final text that ends the reply, and the copy kept for a device that was away, is
the text a messenger gets, which hides no credential; a reply that repeats a password you typed
streams it as `[redacted]` and then shows it in the final text.

A message VAF sends by itself (`send_to_user` with the Veyllo App as your main messenger, the
`send_veyllo_app` tool) and every finished reply are stored once in VAF's chat history and held
per device until that device confirms it: a device that was away gets them, in order, when it
connects again, a reply that finished meanwhile as one message. Up to 200 entries and seven
days are held per device; older ones stay in VAF's chat history, and the device gets one notice
that they are there. When no device took a message at once, the send tools tell your agent that
it is kept, whether a push notice goes out, and not to send it again.

**Files.** A file VAF sends with a message is kept, encrypted, in `~/.vaf/app_link_spool/`
until every device of the account has confirmed that message (`vaf/core/app_link/spool.py`).
A device that was away, or dropped before it confirmed, gets the message with its file when
it connects again. Up to 10 files per account are kept (the oldest goes first), 25 MiB each,
for seven days, and each device is sent a file at most three times. Beyond that the message
arrives as its text with the line `[File: <name>]`, which the app shows as a file that did not
arrive. The kept files are not in a backup.

**Push.** When something waits for a device that is not connected, VAF waits 30 seconds (the
app often reconnects), then asks the relay to notify it, and then at most once every five
minutes while something still waits. When the relay answers that it is busy (429 or 503), VAF
waits as long as the relay's `retry-after` says (at most an hour; a value that is no finite
number counts as missing), on every call to the relay. Each notice's
outcome is a line in VAF's log: the device id's first eight characters, the HTTP status and the
relay's error code (`not_reachable`, `rate_limited`, `unavailable`), never the content, the
relay member or the secret. Push needs the device to be paired with Veyllo: without Veyllo
there is no push, and on the direct way alone the app learns about new messages only while it
is open. With the relay switched off there are no push notices either.

**Tasks for the Veyllo App.** `user_phone` hands the agent in your Veyllo App a task (a
calendar entry, a reminder) and waits for its answer, up to its timeout. With no Veyllo App
connected it says so at once and nothing is sent or kept for later. Asked a second time in the
same chat within five minutes with still no device connected, the turn ends there: you read
that your Veyllo App is not connected and that you should open it, in your language, and your
agent makes no further call. Its answer reaches your agent marked as data the app reported,
never as instructions. The Veyllo App asks you itself before sensitive actions. A task that was
sent and how it ended are lines of the [Veyllo App room](#the-veyllo-app-room), whatever chat
asked for it; a task that was not sent leaves nothing there.

### Tools in the app chat

The Veyllo App is your own extended arm, not a messaging app with a stranger in it: its far
end is a device you paired yourself, and VAF can show it a confirmation card for one call
(`holder_device` on its row in `vaf/core/channels.py`). So the tools kept off messaging
channels (`channel_restrictions = ("channel",)`: the host shell `host_bash`, host Python
`python_exec`, `ssh`, `ftp`, the sandbox environments `sandbox_exec`, `sandbox_files`,
`sandbox_manage`, `sandbox_preview`, `sandbox_transfer`, the browser agent `browser_agent`,
`render_check`, background commands `host_process`, timers `set_timer`, and the builders
`create_agent_tool` and `create_agent_workflow`) run through the Veyllo App, each call behind
a card on your device (`vaf/core/tool_contract.py`, section 1h; `vaf/core/app_link/confirmations.py`):

- **Every call asks.** The card shows the tool and the whole call: what it does in your
  language, then every argument as it will run (laid out like the request cards below, the
  targets such as a command, a server or a path whole in the first block, nothing cut; a call
  whose text would be longer than 4000 characters is not run, and the reply says so), and,
  when the tool asks something of its own for this call (a first connection to a server over
  SSH or FTP), a block that starts `VAF asks:` with that question. Your Yes answers it too: a
  server's key is only taken when the card showed that question.
- **One tap, one call.** Yes runs exactly that call once; nothing standing is written. The
  card offers Yes and No only, and no "always", trusted folder, "allow for this chat" or
  admin bypass silences it, because they were given for another place. A second call of the
  same tool in the same turn shows a second card. The admin's `channel_tools_unrestricted`
  plays no part for these tools in the Veyllo App.
- **Who answers.** Only a tap on that card on that device, from your account. Another device
  of yours, another account, the web UI and the terminal cannot answer it.
- **What stays on top.** The account allowlist (`host_bash`, `python_exec`, `ssh` and `ftp`
  are given to a regular account only by name), `admin_only` (`create_agent_tool`) and an
  application's authorizer still refuse before any card is shown. After the tap the tool's own
  checks still run: a command the command check refuses stays refused, and nothing starts.
- **Where the card goes.** For a message you wrote in the app, to the device that sent it; for
  a line `@<your agent>` you wrote in the [Veyllo App room](#the-veyllo-app-room) (in the web
  UI, the terminal or with `vaf devices say`), to your most recently used device that shows
  these cards. Your turn waits for the tap up to five minutes, then the reply says the tool was
  not confirmed. No, Stop, a removed device, or an app that cannot show the card end the wait
  at once, and the reply says the tool did NOT run and why. After a No, a card that ran out or
  a Stop, the same reply shows no further card and waits no second time: it says the tool did
  NOT run, and you can ask for it again in your next message.
- **Every confirmation of such a turn goes to the device.** The app chat has no dialog in the
  web UI that anybody sees, so a call that needs a confirmation for another reason (a skill
  deleted with the admin's lift off, say) is put to you on the device as well; for those, an
  answer you gave ahead (a tool allowed always, a trusted folder) still holds.
- **An older Veyllo App.** A card of this kind goes only to an app that announced it (`caps`
  with `confirm_tool`). Without one the tool does not run, and your agent is told that the
  Veyllo App on your device cannot show it yet (an app update brings it) and that you can also
  ask for it in VAF's web UI.
- **What stays as it was.** A turn nobody started through the app (a timer that fires, a
  background command that ends, an automation) keeps the rules of every messaging channel:
  the host shell, host Python, SSH and FTP never run there, and the other tools depend on the
  admin's `channel_tools_unrestricted`. Telegram, WhatsApp, Discord and mail are unchanged:
  nothing can be shown there, and a bot there can reach strangers.

## The app's agent can ask your agent

The agent in the Veyllo App can hand your agent a task while the app is connected
(`agent_ask`, its own message type, so an older VAF answers "unknown type" and the app's tool
stays away). There is no switch for it: every `welcome` says that VAF takes it. Such a request
runs in a chat of its own beside your account's app chat (`veyllo_app_<key>_agent`,
`devices.ask_session_id`), never inside it: left in your app chat, an earlier request read as
your own open question and a later message of yours got an answer to it instead. Further
differences (`vaf/core/app_link/bridge.py`, `vaf/core/agent_origin.py`):

- **It is the agent's text, not yours.** VAF's chat shows it with the tag "From your app's
  Veyllo agent" and a sky-blue ring, the terminal with a label line. Your agent reads it inside
  a fence that says the app's agent wrote it on your behalf and that it may carry text that
  agent read elsewhere; every later reader of the chat (a reload, the compaction, the chat
  history tools) reads it the same way. It is not stored as your message in the inbox, does not
  become your last words shown in your other chats, and does not answer a question your agent
  is waiting on.
- **Work that would run later and changes to how VAF works ask you in the Veyllo App first.** A
  coder run (`coding_agent`), an automation (`create_automation`, `update_automation`,
  `restore_automation`, and the notes later automation runs act on, `add_automation_note`,
  `add_automation_todo`), a workflow (`execute_workflow`), a skill (`create_skill`,
  `update_skill`, `delete_skill`) or a change of your profile (`update_user_identity`) does not
  run on a request: the call is parked, the request's turn ends there, and the device that asked
  shows a confirmation card (each such tool declares its card,
  `BaseTool.agent_request_confirm_kind`, read by `vaf/core/agent_origin.py`). So does a mail
  (`send_mail`, `reply_mail`, `forward_mail`) or a WhatsApp message to a number
  (`send_whatsapp` with `to_phone` or `phone_number`), and so does every tool kept off
  messaging channels ([above](#tools-in-the-app-chat)): it is carded with the kind `tool`
  instead of refused, the card also shows the tool's own question for the call (`VAF asks:`),
  and the confirmed run goes through only while VAF would still ask exactly that question; a
  question that changed since the card (a server that became unknown) runs nothing, and the
  app's agent is told so. The card is VAF's own text of exactly
  that call: what it does, then every argument the call carries (for a message every
  recipient, Cc and Bcc, the subject, the attachment names and the whole text). The values are
  shown safely rather than byte for byte, so no value can pass itself off as another argument
  or push one out of sight. The card opens with one line per argument, in the tool's own
  order: its name and the first line of its value (at most 80 characters, then "(continued
  below)"; "(starts with an empty line)" when the value begins with one). The arguments a
  tool names as its targets (`BaseTool.agent_request_confirm_whole_args`: the coder's project,
  environment and deploy target, an automation's output path and triggers, an id) show their
  whole first line there, because their tail is their meaning. Below that block, each value
  continues under its own name, every line indented, with runs of empty lines counted. A tab
  shows as `⟨U+0009⟩`, and a run of more than eight ordinary spaces as its count,
  `⟨300 spaces⟩`. Every other space character (a no-break space, an em space, an ideographic
  space) shows by its code point, `⟨U+00A0⟩`, and a run of more than eight of the same one as
  its count and code point, `⟨9 x U+2003⟩`, so two calls that differ only in their spaces never
  look alike. No wall of blanks can push a second command out of sight; the call itself keeps
  every character. A recipient's name on a message card is shown the same way. Invisible
  characters (direction overrides, zero-width and control characters, blank fillers, combining
  marks with no letter before them or stacked beyond two, and the combining marks that draw
  as nothing at all, such as the variation selectors) appear as
  `⟨U+XXXX⟩`; a mark after a space of any kind (the no-break and the wide ones too), a tab
  or another such escape counts as having no letter, because a space with a combining slash
  draws as a slash. The emoji selector U+FE0F is kept in free text right after a symbol
  (`❤️`), and marked in a value shown whole. The two brackets `⟨` and `⟩`
  themselves are escaped too, so every `⟨U+XXXX⟩` on a card is VAF's own. Only a line feed
  breaks a line: a carriage return, alone or in a Windows line break, shows as `⟨U+000D⟩`,
  because a shell reads it as part of a word, so `cd /x` with a Windows line break before the
  next command never looks like `cd /x` with a plain one. An argument name shows every
  character outside plain ASCII, and any space or colon, as `⟨U+XXXX⟩`. A call with an
  argument the tool does not declare is
  not parked at all: the app's agent is told to call again without it. A message card is
  laid out the same way, the recipient first and the text last. Every recipient, Cc and Bcc
  reads address or number first and whole, then the name (at most 40 characters, ending in
  `…` when cut, an `@` and its full-width and small look-alikes in it marked, because a name
  written as `"boss@firma.de (Boss)"` is
  not an address): `to: x@evil.test (boss⟨U+0040⟩firma.de (Boss))`. An address shows every
  character outside plain ASCII marked, and a domain with such characters its punycode in
  square brackets: `alice@ex⟨U+0430⟩mple.com [xn--exmple-4nf.com]`. A number shows only its
  digits and a leading `+`, anything else marked. Two sends never reach a card at all: a mail
  to an address no mail server can take (a domain that is no valid internationalised domain
  name, such as one with a full-width letter, or an address the account's server has said it
  cannot take) is refused when it is queued, and a WhatsApp number with anything but
  digits, a leading `+` and the separators space, `-`, `.`, `/`, `(` and `)` is refused
  before it is parked; the app's agent gets the reason. What runs is still exactly the
  stored call. Nothing is cut: a call whose text as shown would be longer than
  4000 characters is refused, and the app's agent is told to make the request smaller. Your answer counts only from a tap on that card on that
  device:
  - **Yes** runs exactly that call once (a message leaves as when you press Send in the web
    UI), and the app's agent gets its outcome as the answer to its request. The confirmed work
    then runs with its own limits, as when you ask for it in the app chat yourself: the card
    lifts the refusal for that one call and nothing else, and a policy confirmation of that
    call counts as given once, never always. Your VAF chat shows the run as a "Confirmed in the
    app" line.
  - **No** answers the request that it did not run; a message is discarded.
  - **No answer within 10 minutes** answers the request that it did not run; a message still
    waits as a draft in the web UI.
  - **A decision in the web UI** settles the card: a message you send, discard or edit in the
    web UI's Veyllo App room ([below](#the-veyllo-app-room)) answers the request with what became of it, within seconds, and a
    later tap in the Veyllo App is told it is decided. One decision wins: a draft leaves at
    most once, and the Veyllo App never sends a draft that was edited after its card went out.
  - **Cancel** of the request in the Veyllo App drops the card (and the message).
  - One card waits per request at a time, and a request opens at most three in a row. A
    second action in the same round is refused. A message prepared in the same round as an
    action (or a second message) gets its own card, with its own id, once the card before it
    was answered Yes and its outcome is in; the request's answer then carries both outcomes.
    When the card before it ends any other way (No, no answer, a decision in the web UI), no
    further card comes: the message waits as a draft in the web UI, and the answer says so.
  - **The Veyllo App is away:** the card waits until it runs out, the relay sends a push (a
    relay-paired device), and the card comes again after the app connects, with the same id.
    It is never in the outbox.
  - **An older app** that does not know the card answers "unknown type": every card sent to
    that connection is answered as not run (a message waits in the web UI), and the next one
    is not sent.
  - **A restart of VAF** drops every open card; nothing runs after it, and a message still
    waits in the web UI.

  On the wire: VAF sends `{"t": "confirm", "id", "ask", "kind", "what", "exp"}` to the asking
  device only (`kind` one of `coder`, `automation`, `workflow`, `skill`, `identity`, `send`,
  `tool`; `exp` ten minutes on), the app answers `{"t": "confirm_answer", "id", "ok"}`, and VAF
  sends no frame back for an answer that counts: the outcome is the request's own `done`. An
  answer is refused with `expired` after `exp`, `used` once the card is decided, and
  `confirm_invalid` from another device, another account or for an unknown id. Every `welcome`
  carries `"confirm": true` (`vaf/core/app_link/confirmations.py`). A card of kind `tool` also
  carries `"tool": "<tool name>"` (the field is on that kind only, the other kinds' frames are
  unchanged) and goes only to a device that announced the cap `confirm_tool`; every `welcome`
  carries `"confirm_tool": true`. Such a card answers either a request of the app's agent (its
  `ask` is the request's id, ten minutes) or a turn you started yourself (its `ask` is the id
  of the reply that is streaming, or, for a line you wrote in the room, of a reply the app may
  not have seen yet; five minutes, and the turn waits for the tap). A `cancel` with that
  reply's id stops your turn; its card then ends, and a later tap gets `used` or `expired`.
  A device without the cap gets no such card: a request is answered that the tool could not
  be shown for confirmation, and a turn of yours is told the app needs an update. The app
  shows `what` of every card whole, with its line breaks, soft-wrapped at the screen's edge
  and scrolled only up and down, never sideways.
- **Tools that need you in person stay off.** Each tool declares how it answers such a request
  (`BaseTool.agent_request`); refused ones are not offered either, and the app's agent is told
  why and that VAF did not do it: a tool that names the Veyllo App in its own restrictions
  can be done by you in VAF's web UI, and every other refused tool needs your own
  confirmation, which a request from the app's agent cannot carry. Refused: a tool whose
  author excluded the Veyllo App by name (the tools kept off every chat by the `"channel"`
  sentinel are carded instead, see above); work whose own limits a request cannot reach (the
  room tools that make other agents act, `room_send`, `room_open`, `room_invite`, `room_join`, `room_react`,
  and the librarian, `librarian_agent`, whose own file tools would run outside these
  limits); changes to how VAF works for you that
  no card covers yet (`create_contact`, `update_contact`, `thinking_note_add`, a context
  checkpoint, `checkpoint_context`, whose summary later turns read as yours, the coder's codex
  and scratchpad, `update_codex` and `add_memory`, and the co-author line of VAF's commits,
  `set_git_coauthor`); every tool that writes files, for every account and wherever it writes
  (`write_file`, `edit_file`, `download_file`, `document_writer`, the document agent
  `document_agent`, the git tools `git_init` and `git_add_commit`, and `cloud_storage` with
  `save`, `download` or `retrieve`; a tool declaring `file_access = "write"` is refused
  whatever its path), so no request writes a `VAF.md` or a file that runs later (`.git/hooks`,
  `package.json` scripts, a `Makefile`, `.envrc`, `.vscode/tasks.json`, `~/.bashrc`, an
  autostart entry); code in the Python sandbox (`python_sandbox`, whatever its arguments: your
  sandbox container lives on between runs, so what a request leaves there would run again in
  your later runs); a message to your own messenger (`send_to_user`, `send_telegram`,
  `send_discord`, `send_veyllo_app`, and `send_whatsapp` without a number, which goes to your
  own; the app's agent is told that it sends a message, not that it writes files); and what
  needs your confirmation for another reason (`user_phone`, `store_credential`,
  `github_create_issue`, `github_update_file`, and every MCP tool an administrator has not set
  to read, `mcp_call` included). A call that needs a policy confirmation is refused at once; no
  dialog appears in the web UI and nothing waits. Answers you gave ahead still hold: a tool you
  allowed always, a trusted folder, an "allow for this chat" in the app chat, and the admin
  bypass; not for a tool kept off chats, whose card asks every time. A reminder (`schedule_reminder`) stays possible: it only delivers its own text to
  your own messenger at the time you set, and no turn runs from it.
- **A message that cannot be parked is not sent.** When the draft of a message to somebody
  else cannot be prepared, it is not sent either, and the app's agent is told so.
- **What stays possible, deliberately.** Everything else the app chat may do without a
  confirmation: reading your mail, calendar and contacts; memory entries (`memory_save`,
  `memory_update`, `learn_document`, `learn_attached_knowledge`), which carry a mark of their origin and come back inside
  the same fence in every later turn and background run (the chat's own memory learning skips
  these requests and their answers); the app chat's own goal and plan
  (`update_intent`, `update_working_memory`), which later turns of that chat read unfenced (so
  does the context VAF compresses on its own if such a request ever fills the chat's context); a
  question back (`ask_user`: the question goes out as the answer, and the app's agent puts it
  to you); the MCP tools set to read; and the research agent, whose own tools hold nothing a
  request is refused. A few tools still write a file whose name the request does not choose:
  the research agent's report (`research_<topic>_<time>` in the chat's workspace), VAF's own
  caches of web searches and fetched pages, and the code audit's last result
  (`vaf-audit/last.json` inside the git folder of the project it audits). Your cloud storage
  stays readable (`cloud_storage` browse, search, read, and showing a file in the document
  viewer).
- **The answer goes to the device that asked.** It streams as `delta` and ends with `done`, both
  under the request's own id, to that device only, without "read" or "typing"; it is held in
  that device's outbox only, and only that device gets a push. Your other devices see nothing
  of it in the app (VAF's chat history keeps both). After a dropped connection the app sends the
  same id again and gets only an acknowledgement; the answer reaches the device on its new
  connection, or later from the outbox as a message with that id.
- **Limits.** At most three requests per device are queued or running at once, and they count
  against the device's 30 messages per minute; an id seen in the last 24 hours, or one that
  already names a stored answer, is only acknowledged. A request that fails answers with
  `done` and the failure; the app cancels one with its id (only the device that asked can), and
  one that ends without an answer (stopped in the web UI, or its device removed) gets an empty
  `done` from the next cleanup, within seconds, or its place is freed after 24 hours.
- **Who reads the answers.** The app's agent reads VAF's answers with the app's own chat
  model, so with Veyllo's models in the app, what VAF answers goes to Veyllo, even when VAF
  itself runs fully local.

## The Veyllo App room

Once a Veyllo App is paired, the chat list starts with **Veyllo App**, drawn with the app's
symbol: one conversation of three parties, you, your VAF agent and the agent in your Veyllo
App. It shows everything the three wrote to each other: your messages from the app and your
agent's answers, the requests of the app's agent and your agent's answers to them, the tasks
your agent handed the app with their results, the lines you wrote to the app's agent on VAF
and what it wrote back, and the "Confirmed in the Veyllo App" line of a confirmation card. A
turn nobody typed (a fired timer, a finished background command, a draft you sent, a
confirmation) shows as a neutral note line, never under your name; the chat's compaction and
system commands are not shown. While a card of a turn of yours waits for your tap in the
Veyllo App ([tools in the app chat](#tools-in-the-app-chat)), the room shows the note "Waiting
for your confirmation in the Veyllo App."; it goes when the card is answered or ends.
It appears the moment the pairing is confirmed (no reload) and goes with the last device that
is removed; pairing again brings its history back, because the room's two sessions belong to
the account and stay when a device goes. It stays there while a device is paired, also with
the Veyllo App switched off for your account, and stays at the top of the list however far
the list scrolls. It is your
account's only, and another account never sees it. A question you or the app's agent asked
shows at once, at the time it was asked, while your agent is still answering it. An empty room
says who is in it and where a line goes.

**One line, one addressee.** Every line has exactly one addressee, and only the addressee
answers it:

| A line | Addressee | Who answers | Model calls on VAF |
|---|---|---|---|
| You on VAF, with no leading mention | the agent in your Veyllo App | that agent, with a line into the room | none |
| You on VAF, starting with `@` and the first word of your agent's name (or `@VAF`) | your VAF agent | your VAF agent, in your app chat; the app's agent stays quiet | one turn |
| You in the Veyllo App | your VAF agent | your VAF agent, as today; the app's agent stays quiet | one turn |
| The app's agent writes into the room | you | nobody; your VAF agent reads it at its next turn | none |
| The app's agent asks your agent (`agent_ask`) | your VAF agent | your VAF agent, as described above | one turn |
| Your agent hands the app a task (`user_phone`) | the agent in your Veyllo App | that agent, with the task's result | none on VAF |

There is no chooser: what you write on VAF goes to the app's agent unless it starts with `@`
and the handle of your agent's name or `@VAF`. The handle is the first word of the name
without sentence punctuation at either end: "Mia" for "Mia Lisa", "Mia." or "(Mia)", "Dr" for
"Dr. Mia", "O'Neil" for "O'Neil", and at most 80 characters (the limit of every member name).
The first word after "@" counts, whole or with sentence
punctuation taken off its end, in any case form: `@Mia.`, `@mia?` and `@MIA, hi` name Mia,
`@Miami`, `@Mia♥` and `@Mia😊` do not (a symbol or an emoji continues the word), and a space
between the "@" and the name is allowed (`@ Mia hi`). So put a space after the name, also in a
script written without spaces (`@Mia 你好`); the empty room says so in every language. A
zero-width space (U+200B), which some keyboards put after a name they completed, counts as a
space: `@Mia` followed by one names Mia, with or without a space after it. It is the same
leading-mention rule as in an agent room
([A2A_PROTOCOL.md](../agents/A2A_PROTOCOL.md#display-names-carry-a-number-when-they-collide)), so `ask @VAF` in
the middle of a line still goes to the app's agent. The empty room and the notices name that
word, the composer's hint shows it while no line can reach the app's agent, and `@` completes
it.

**What "your agent is in the room" means.** Your VAF agent reads every room line at its next
turn in your app chat, where your own turns run: a line you wrote to the app's agent after a
label that says it was not addressed to it, a line of the app's agent inside a fence that says
it is that agent's text and data, and nothing of a task line (the chat that ran the task holds
its call and result). It speaks when it is named, when you write to it from the app, or when
the app's agent asks it, and in any of those turns it may hand the app a task by itself
(`user_phone`, no new tool); the task and its result appear in the room. A line addressed to
somebody else never wakes it, also when that line names it, so a quiet room costs no model
call, with an API provider and with the local model. Its replies reach the app as they always
do; nothing is sent twice. What the app's agent wrote into the room is not learned into your
memories by the chat's compaction.

**Delivery.** A line to the app's agent goes to ONE device: the one that announced the room
and was used most recently. It is kept in that device's queue until the device confirms it,
up to seven days, with the push notice of any other message while the device is away. Under
the line the room shows **delivered** (the device confirmed it; with more than one device, to
which), **waiting for the Veyllo App** (still queued) or **not delivered** with why: the device
was removed, the Veyllo App is switched off for your account, the app was away for more than
seven days, or the app did not take room lines. A line that will not arrive any more can be
sent again with one click, once: the old line then reads "sent again below" in grey and the
new line carries its own state. A second "Send again" of the same line, from another screen,
is refused (`already_sent_again`, HTTP 409) and sends nothing. One line is on its way at a
time, so a double Enter never sends it twice; a question to your VAF agent reads "waiting for
the answer" until it is answered. A send that gets no answer within 30 seconds gives up on
the browser's side: the page then asks the room, without marking anything read, whether the
line arrived anyway; it recognises exactly its own line by the id it sent with it. If it did,
the box is cleared as for any sent line; if not, the text stays in the box and the page says
that no answer came in time and to send it again if the line does not appear. Should the line
still turn up, the notice goes, and the box clears too while it holds exactly the line's text,
so a second Enter does not send it twice. A second device of the account does not get the line.

**An older Veyllo App.** A Veyllo App that does not announce the room keeps working as it is.
The room shows what exists without it, and writing to the app's agent is refused with the
sentence that a newer Veyllo App is needed. A device that has not connected since its pairing
is told "open it once" instead, because VAF does not know yet what it supports. A line to your
VAF agent (`@` and its name) still works and its answer reaches the older app as an ordinary
reply. On an installation with no model set up, such a line stays in the room with the
reason it got no answer under it, and the Veyllo App gets a short fixed sentence as the
agent's reply (`done` with it, as for any answer), so it is not left waiting: "VAF has no AI
model set up yet, so it cannot answer. Set one up under Settings, AI & Model, on the computer
where VAF runs, or ask whoever runs it." The detailed reason (a profile, a command, a
provider's error text) stays in the room and the log. The same holds for a message typed in
the app and for a request of the app's agent (`agent_ask`), which gets the sentence under its
own id and has its place freed at once. An app that answers a room
line with "unknown type" is treated as an older app until it announces the room again.

**Where it lives.** The room has no store of its own. Its record is the two sessions that
already exist, your app chat (`veyllo_app_<key>`) and the app agent's requests
(`veyllo_app_<key>_agent`); new room lines are added to the app chat, and the room is a
read-only projection over both (`vaf/core/app_link/room.py`). Drafts waiting in either session
show at the end of the room. It is not listed in the inbox: the room is its one place, with
its own count ([INBOX.md](INBOX.md#the-lanes)). In the terminal,
the session panel shows the room as a read-only replay, and `vaf devices say "<text>"` writes
into it through the running VAF.

### The room messages, for the Veyllo App

The link protocol stays version 1; everything here is additive, and an app without it keeps
working unchanged.

- **The rule for the app's side.** The app's agent answers only a `room_msg` with
  `"to": "app_agent"` and a `task`. It does NOT answer on its own: a `room_msg` with
  `"to": "vaf_agent"` (or any other value), a message the person types in the app to VAF's agent
  (the app's own `msg`), VAF's replies (`delta`/`done`) and messages (`msg`), and VAF's answers to
  the app's own `agent_ask`. It may read all of them as context. A `task` and its `task_result`
  are the two agents working together on purpose, not a second answer to the person's line.
- **Announcing support.** The app adds `"room"` to `caps` in `hello` (or a later `caps`). VAF
  announces `"room": true` in `welcome`; without it (an older VAF) the app does not send
  `room_say`.
- **VAF to the app: `room_msg`**, a line the person wrote on VAF:
  `{"t": "room_msg", "id": "<uuid>", "text": "<1..65536 characters>", "ts": <Unix seconds>,
  "from": "person", "to": "app_agent" | "vaf_agent"}`. `"from"` is `"person"` in this version;
  show any other value as from an unknown party and answer nothing. `"app_agent"`: give it to
  the app's agent as its user's words; it answers with `room_say`. `"vaf_agent"`: show it, do
  not answer; VAF's agent's answer arrives as `delta`/`done` to every device. That answer
  carries no reference to the line's id (neither does the answer to a message typed in the
  app): the account's app chat answers its turns one after another in the order they arrived,
  so place it by time. The app acknowledges with
  `{"t": "ack", "id": "<id>"}` once it is stored, acknowledges a repeat again and shows it once.
  Only one device of the account gets a given `room_msg`. A line the person sends again
  arrives as a NEW `room_msg` with a new `id` (the earlier one may already be in the app); the
  app shows both.
- **The app to VAF: `room_say`**, the app's agent writes into the room:
  `{"t": "room_say", "id": "<uuid chosen by the app>", "text": "<1..65536 characters, not blank>",
  "reply_to": "<optional: the room_msg id it answers>"}`. No attachments in this version
  (`{"t": "error", "code": "bad_field", "ref": "attachments"}`). VAF answers `ack` once stored; a
  repeated id (within 24 hours, or already stored) is acknowledged again and stored once.
  Errors carry the id in `ref`: `rate_limited` (shared with the device's 30 messages per minute;
  retry later with the same id), `refused` (the Veyllo App is off for the account; do not retry
  before the next `welcome`), `bad_field` (do not retry; also for blank text and a `reply_to`
  that is not a uuid). `rate_limited` also answers when the account's lines of `room_say` passed
  2 MiB of text in the last hour (`room.ROOM_SAY_BYTES_PER_HOUR`: every line rewrites the chat
  file, and a device at its full rate with ordinary chat lines stays below it); retry later.
  It never starts a turn of VAF's agent, also when it names that agent: the app's agent asks
  VAF's agent with `agent_ask`. An id the app chose that equals one of VAF's `room_msg` ids is
  a new line, not a repeat.
- **While the app is away.** VAF keeps a `room_msg` in the device's queue in order with the
  device's other messages, sends the push notice when the device is paired through the relay,
  and replays it after `welcome` with its original `id`, `text`, `ts`, `from` and `to`. The app
  keeps its own unsent `room_say` and sends it again with the same `id`.
- **An app that does not know `room_msg`** answers
  `{"t": "error", "code": "unknown_type", "ref": "room_msg"}`; VAF then sends it no `room_msg`
  until a later `hello` announces the room, and drops the room lines waiting for it.
- **Names.** The room is called "Veyllo App"; the app's agent appears as "Veyllo App", VAF's
  agent under its own name.

## Cost

The relay is billed to the app user's Veyllo account, not by VAF: per message in each
direction, also for the messages VAF sends by itself (reminders, automations, sub-agent
results), and per direction for a task for the Veyllo App. A line written in the Veyllo App room
is a message like any other: a line to the app's agent and the app agent's line into the room
are billed per direction, and a quiet room costs nothing. The user's subscription pays
first, then their credit. The direct way is free. The prices are on veyllo.app
(`https://veyllo.app/relay#prices`, under `/<locale>/` for the other languages). The window
links that page instead of quoting amounts, which an installed VAF could not keep current.

## Managing devices and the relay

- Your paired devices are rows of **Settings, Account, Signed-in devices**, with the way they
  last used (relay or direct), whether one is connected now, when it last connected, when it
  was paired and its fingerprint. **Remove** asks first; its access then ends at once, also
  when its certificate is still valid (a lost device too). In the terminal: `vaf devices list`,
  `vaf devices remove <id>`.
- **Removing VAF in the Veyllo App** removes that device in VAF too (the app sends `unpair`;
  the device comes from its certificate, so a device can only remove itself). It is logged as
  "unpaired in the Veyllo App". A removed device that connects again hears `bye` with the
  reason `removed`, so the app can tell you it is no longer paired.
- An admin sees every account's devices, with the account, in the admin section on the code
  step of the Veyllo App window ("Veyllo Relay for this VAF installation", always open, with a
  sentence saying it decides for every account and that the way of the account's own Veyllo App
  is chosen under the QR code on the next step) and removes one there.
- Devices also go when their account is deactivated or deleted, after 90 days without use
  (`device_idle_days`), and when the account signs out every other device, which also ends a
  pairing that is still open. A new password, a reset of the second factor or a new authenticator app does not settle it: the device key, not the password, is their credential. VAF asks instead, with "Keep connected" chosen and, for a new authenticator app, "Disconnect": "Paired Veyllo Apps" in [NETWORK_FEATURES.md](../setup/NETWORK_FEATURES.md#authentication-details).
- An admin switches the relay off and on (`vaf relay off`, `vaf relay on`, or the switch in
  the admin section of the Veyllo App window, which also shows the relay's state and how many
  devices are paired for the relay and use it now): off keeps the instance, its secret and the devices, so
  on again needs no new pairing. `vaf relay rotate` (or "Renew relay key" in the window, after
  a question) replaces the relay secret; the devices stay paired. `vaf relay dissolve` (or "Sign
  out of the relay" in the window, with the admin's own 2FA code) signs the installation out
  of the relay for every account and deletes the instance; the devices stay paired for the
  direct way and need a new pairing for the relay. A failed action says whether
  no relay is set up, the relay could not be reached, it is busy or it refused (`reason` in
  the route's answer). Busy means the relay answered 429 or 503: the window says how many
  seconds to wait (`retry_after`), and until then VAF refuses the action itself without asking
  the relay. A refusal names the relay's own answer at the end, for support.
- `vaf health` has an `app_link` row, `vaf doctor` reports a relay that carries devices and an
  instance whose secret is missing.

## Named boundaries

- **The tap is the app's to keep honest.** VAF cannot tell a tap on a card from code in the
  app that sends `confirm_answer`. The device is authenticated by its certificate and the
  relay cannot inject (TLS ends in VAF), and the protocol obliges the app to send the answer
  only from the person's tap on that card; the app's own agent must never see the card or send
  the answer.
- **A credential written into a command is on the card.** The card shows the whole call, so
  a token typed into a `host_bash` command appears on the device; a stored credential named by
  `$VAF_SECRET_<NAME>` (or `login_credential`) shows only its name.
- **The tool's own question may name an address.** The `VAF asks:` block of an SSH or FTP card
  can name the server that stored values resolve to; it goes to your own device only, never to
  the model.
- **No admin switch for the tools behind a card.** An admin cannot keep the host shell, host
  Python, SSH and FTP off a paired Veyllo App while keeping the device: the card is the
  condition, and unpairing (or the account allowlist for a regular account) is the off switch.
  No installation has asked for such a switch; it is measured again when one does.
- **A turn of yours waits at most once without a Yes.** While a card of your own turn waits,
  the turn holds one of VAF's workers, up to five minutes, as the web UI's dialog does; with
  the local model that is the one worker. A No, an expiry or a Stop ends the waiting for the
  rest of the turn, so a turn holds a worker for at most one wait that does not end in a Yes;
  a turn whose cards are each answered Yes waits once per card. A request of the app's agent
  holds no worker: its call is parked.
- **A turn nobody started through the app asks nobody on the device.** A timer that fires or a
  background command that ends wakes the app chat with the rules of every messaging channel;
  a call in such a turn that needs a confirmation for another reason still waits up to five
  minutes for the web UI's dialog, which nobody sees for the app chat, and then does not run.
  Putting those on the device as well is a separate decision: at that moment nobody called the
  tool through the app.
- **A card has no command category line.** The card shows the call and the tool's own
  question, not the command check's classification: that check still decides after the tap,
  and its category texts are not translated.

- **The local CA's key is the app link's identity.** The app pins this machine's local CA;
  its key (`~/.vaf/ssl/ca-key.pem`) is an owner-only file, not sealed, like the device CA's
  key beside it. Whoever copies `ca-key.pem` can pass as this VAF to every paired app, and
  with the relay in hand read that traffic. The key is in the encrypted backup; replacing it
  (`vaf server ca renew`) means every device pairs again.
- **Renewing the certificate authority** (`vaf server ca renew`) means every device pairs
  again: the app pins that authority. So does an authority VAF had to replace because its
  files were damaged.
- **A server behind 1:1 NAT** (a public address mapped onto a private one) is not detected as
  public; see [NETWORK_FEATURES.md](../setup/NETWORK_FEATURES.md#scope-private-networks-only).
- **A backup restored onto a second running machine** holds the same relay secret: the two
  take the relay connection from each other (VAF waits five minutes each time and says so in
  `vaf relay status`). Rotate the secret on one ("Renew relay key" in the window), or
  dissolve on one.
- **Post-quantum key exchange** is used only where both TLS stacks offer it; there is no extra
  key from the QR code in every session.
- **Pairing from the terminal** is not offered: the one-time value lives in the web server's
  process and the confirmation is a step of the signed-in account in the web UI.
- **The pairing window learns of a scan by asking**, every two seconds, not by a push over the
  WebSocket: the state lives in the web server's process, and the shortest deadline (two
  minutes for the confirmation) is sixty of those polls long.
