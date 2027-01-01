# WhatsApp Integration

VAF provides a full-featured WhatsApp integration via a Node.js bridge (Baileys) with support for text messages, voice messages, document delivery, and bidirectional voice communication. The integration runs as a linked device (similar to WhatsApp Web) and uses the same TTS/STT services as Telegram.

## Roles: the linked account is the agent

The WhatsApp account you link (QR scan) is **your agent's own number**. The agent writes to your contacts and to other people from it and reads their replies. Nobody chats with the agent from that phone: a message typed in the linked account's own chat ("message yourself") is dropped by the bridge. Use a spare phone or the company number for the link, never the phone you chat from.

Who may write IN is decided per message, in this order:

| Sender | Match | What happens |
|---|---|---|
| the linked account itself | - | dropped (`SELF_CHAT dropped` in `whatsapp_inbound_<date>.log`) |
| your **registered main-user number** (`whatsapp_config.whitelist` entry for your VAF account) | `explicit_pair` | full chat, like Telegram: all tools, session `whatsapp_<user>_<digits>` |
| a contact you set to **allowed** (**Let the agent reply**) | `contact_allowed` | Front Office (restricted tools, dedicated prompt), on every channel where you have their address and whatever the Inbound switch says; learns into the chat's own memory namespace |
| anybody you have **not decided about**, while Inbound is on for WhatsApp | `front_office_open` | Front Office; they are added to your contact book with no decision on them, and the prompt says there is no standing permission; learns into the chat's own memory namespace |
| a contact you set to **blocked** | `contact_denied` | not answered, on any channel and with Inbound on; the message is stored for you like any other |
| anyone else | `not_paired` | not answered: the message is stored for you (the dashboard shows the chat as read-only, the inbox tools read it), no agent run, one `REJECT` line in `whatsapp_inbound_<date>.log` per sender and throttle window (written with debug logging off too; not a security event, a stranger writing to the agent's number is everyday traffic). You can answer such a chat yourself from the dashboard, with or without a draft from the Composer (see Dashboard) |

Registering your own number is optional. Without it the agent is **outbound only**: `send_whatsapp(to_phone=...)` and contact conversations work, but `send_to_user` and `main_messenger = whatsapp` have no endpoint: notes, reminders and results for you then appear in the web UI. Only a number you registered is such an endpoint. If you used the linked phone's own chat ("message yourself") for notes, register the number you chat from once, under Settings, Connections, WhatsApp; the linked number itself is the agent's and is refused there. Each VAF user links their own account; there is no shared credential set (two Baileys sockets on one credential set evict each other).

## Overview

The WhatsApp bridge lets the agent communicate over WhatsApp, supporting:

- **Text Messages**: Standard text-based conversations
- **Voice Messages**: Incoming voice transcribed via the configured STT lane, outgoing voice synthesized via the configured TTS lane (local containers by default, or cloud providers via `speech_stt_provider`/`speech_tts_provider` - see [SPEECH_FEATURES.md](../web-ui/SPEECH_FEATURES.md)); auto-reply or via `send_whatsapp(voice_lang="...")`
- **Documents**: Agent can send PDF, DOCX, and other files via `send_whatsapp(file_path="...")`; the path is confined to the caller's own data like every other path tool (`file_access = "write"`, see [USER_ISOLATION.md](../security/USER_ISOLATION.md))
- **Per-User Isolation**: Each VAF user links their own WhatsApp account (their agent's number); credentials stored under `~/.vaf/users/<username>/whatsapp/`
- **Ingress control**: Only the registered main-user number, contacts you set to **allowed**, and, while Inbound is on for WhatsApp, everybody you have not decided about are answered (see Roles above). A 72 hour reply window used to answer anybody the agent had written to, on closed channels included; it is gone. The policy decides who the agent answers, not what you may read: every inbound message from a person is stored, a rejected sender's too, so the dashboard shows your chats the way a WhatsApp client does. Not stored: the linked account's own chat (dropped as self-chat before the store) and anything that is not a person (status, newsletters, broadcasts, groups), which never reaches the ingress decision
- **Agent Tools**: `inbox` (channel `whatsapp`), `find_whatsapp_messages`, `read_whatsapp_chat`, `send_whatsapp` for listing, searching, reading, and sending
- **WhatsApp Inbox (message store)**: Like mail/Telegram, every message that passes through the bridge is stored in a local SQLite DB (`channel_messages.db`, next to the person's `chat_marks`: seen, done, asked-by-the-agent, see the channel model in CONNECTIONS.md). The dashboard's chat list is built from the **bridge** list + **activity** (including rejected senders) + the registered owner numbers and the contacts you allowed (their chats appear before any message exists) + the **store** (chats that have at least one stored message); the Chat list bullet in the dashboard section has the details. So all chats with messages stay visible and searchable even after a reconnect or when WhatsApp sends only a subset of chats. The `inbox` tool and the inbox window list the store only: a chat is a row there once it holds a message (see [INBOX.md](INBOX.md)).
- **Chat history download**: When WhatsApp sends **messaging-history.set** (on connect, with `syncFullHistory: true`), the Node forwards those messages to Python and they are written to the message store. So after linking or reconnecting, the inbox can be filled with history that WhatsApp provides (DMs only for now; groups are skipped). The **periodic sync every 10 minutes** (`chat_sync_interval_sec`, default 600) refreshes the **chat list** (getChats); it does not re-request full message history (that only happens on connect via messaging-history.set).
- **Optional Send-Only Mode**: When `inbound_to_agent` is `false`, incoming messages do not trigger the agent; the bot can still send content to you

---

## Architecture

The integration consists of two processes communicating over stdio (JSON lines):

```
WhatsApp User
     │
     ▼ (message / voice / document)
┌─────────────────────────────┐
│  WhatsApp Servers           │
└─────────────────────────────┘
     │
     ▼
┌─────────────────────────────┐
│  Node: wa-bridge.js         │
│  (Baileys, one subprocess   │
│   per user)                 │
│  ├─ messages.upsert         │  ◄── Incoming (text, audio, etc.)
│  ├─ downloadContentFromMsg  │  ◄── Voice → temp file
│  ├─ send / send_voice /     │  ◄── Outgoing commands from stdin
│  │   send_document          │
│  └─ emit(send_result)       │  ◄── Delivery confirmation
└─────────────────────────────┘
     │ stdout (JSON lines)     │ stdin (JSON lines)
     ▼                         ▲
┌─────────────────────────────┐
│  Python: whatsapp_bridge.py │
│  ├─ _read_user_process()    │  ◄── Parses Node stdout, enqueues tasks
│  ├─ _transcribe_voice_file()│  ◄── Whisper STT (incoming voice)
│  ├─ _synthesize_voice_...() │  ◄── TTS (auto voice reply)
│  ├─ _enqueue_reply()        │  ◄── Reply callback from agent
│  └─ _sender_loop()          │  ◄── Writes send/send_voice/send_document to Node
└─────────────────────────────┘
     │
     ▼
┌─────────────────────────────┐
│  Task Queue → VAF Agent     │
│  (per-session: whatsapp_    │
│   username_digits)          │
└─────────────────────────────┘
     │
     ▼
WhatsApp User (text, voice, or document reply)
```

Key components:

- **Node (vaf/whatsapp_node/wa-bridge.js)**: Started by Python with `node wa-bridge.js --auth-dir <path>`, in exactly one place (`whatsapp_bridge.spawn_node_bridge`, used by the running bridge and the QR link alike), with umask 077 so every key file it writes is owner-only. Reads JSON commands from stdin (`send`, `send_voice`, `send_document`, `getChats`), writes events to stdout (`message`, `send_result`, `qr`, `connected`, etc.).
- **Python (vaf/api/whatsapp_bridge.py)**: Spawns and manages the Node process with **stdout/stderr opened as UTF-8** so JSON lines (including transcribed text with non-ASCII) decode correctly on all platforms. Maintains `_outgoing_queue`, implements STT/TTS for voice, and enqueues incoming messages to the VAF task queue with session ID `whatsapp_{username}_{digits}`.
- **Background send IPC**: Proactive sends from background/subprocess runs (for example automations) do not share the main process memory. For those cases, `send_whatsapp` writes a request into a small file-based IPC queue under the platform data directory. The main WhatsApp bridge process reads that request, forwards it to the correct Node session, and writes back the delivery result. This lets background runs use the same live WhatsApp connection without needing their own bridge process.

---

## Configuration

### Setup

1. Install Node.js 20 or newer, with npm. VAF takes the one on your PATH, and the portable one its installer brings when there is none or when that one is older than 20.
2. Nothing to install by hand: VAF installs the bridge's Node dependencies (`vaf/whatsapp_node/node_modules`) from the lockfile itself and keeps them in step with it; see [Bridge dependencies](#bridge-dependencies) below.
3. In the Web UI, go to **Settings → Connections** and click **Connect** on WhatsApp.
4. Scan the displayed QR code with WhatsApp on the **agent's** phone (a spare phone or the company number; Linked Devices). That account becomes the agent's number; the wizard shows it. VAF draws the QR code itself: `GET /api/whatsapp/qr` answers it as a PNG (`qr_png`, drawn once per code when the bridge emits it, with `Cache-Control: no-store`), never as the code's value, and the value is never logged, because it is the link's pairing reference and keys. The setup therefore needs no internet access beyond WhatsApp's own servers, and no outside service sees the code. The same step carries a warning the reader should take at face value: WhatsApp's terms of service do not allow automated use of a regular account, and a number linked to VAF can be restricted or banned by WhatsApp, so link only a number you can afford to lose. The setup window is translated, the server's answers included (`settings.whatsappWizard` and `settings.whatsappAnswers` in `web/messages/*.json`, see [Answers and codes](#answers-and-codes)). When a call is refused, the window shows why and offers what helps for that answer.
5. Optionally register **your own number** (the one you chat from) in the wizard's second step or later in the dashboard. Nothing is added automatically; the agent's own number is refused there.
6. Turn the connection **on**: your own WhatsApp starts, and nobody else's is touched (`PUT /api/whatsapp/switch`, see [Who starts and stops what](#who-starts-and-stops-what)). After a VAF restart every account that is linked and has its own switch on starts again.

### Bridge dependencies

`ensure_bridge_deps` in `vaf/api/whatsapp_bridge.py` installs them with `npm ci --omit=dev`: exactly the lockfile's versions, each package checked against its checksum there, and never `npm install`, which would resolve anew. It runs at every bridge start (VAF start, `/start`, a crashed bridge brought back by the reconnect worker), at the QR login and in `vaf update`. An account's own process started into a bridge that already runs (see [Who starts and stops what](#who-starts-and-stops-what)) uses the installed tree and runs no install.

- **What is compared:** every package on disk against `package-lock.json` (`node_runtime.lock_drift`): a different version, a required package that is missing, a package the lock does not name. Optional and os/cpu/libc-gated platform builds may be absent, and dev entries do not count. A patched package deep in the tree therefore reaches an installed bridge as well as a Baileys bump does. A tree that matches costs no npm call.
- **How it installs:** npm runs in a fresh `vaf/whatsapp_node/.deps-staging-*/` folder (owner-only on POSIX; on Windows it inherits the permissions of `vaf/whatsapp_node`; a project `.npmrc` copied in keeps its mode), and its result replaces `node_modules` only once it is complete, because a failed `npm ci` empties the folder it runs in. The old tree is moved to `.deps-previous/` for the moment of the swap, and a swap that was interrupted is put back on the next call.
- **When the installed tree stays:** a tree that still has Baileys stays in use, and the bridge keeps running with it, when the reinstall fails, when npm is missing or the folder is not writable, while a bridge Node of this VAF runs from it (the QR login during a running bridge; the next bridge start installs it), and after a reinstall for the same lockfile already failed in this process (the next VAF start or `vaf update` tries again). The returned message says which packages differ, and `whatsapp_qr_<date>.log` gets it once per lockfile (with debug logging on; `vaf update` writes its message there always).
- **Another major version is never kept:** a tree whose Baileys has another major version than the lockfile's counts as no tree. The script speaks the API of one major, and two majors store a login in different forms. In each of the cases above no bridge starts then, and the message begins "WhatsApp stays off: Baileys ... is installed, and this VAF needs Baileys ..."; every start tries the install again. `wa-bridge.js` checks the installed version itself before it touches the login folder, for a tree somebody installed by hand.
- **Without a usable tree:** no bridge starts, and the wizard shows the reason: no npm, one that runs on a Node.js older than 20, a folder that is not writable, or npm's own error. The start buttons tell an admin the same reason. Without a network, connect it and start WhatsApp again. A manual `npm ci --omit=dev` in `vaf/whatsapp_node/` remains the fallback when VAF cannot write the folder.
- **Concurrency:** the install serialises callers within one process only; `vaf update`, the one caller in another process, stops VAF before its dependency steps.

### Update to Baileys 7

An account linked under Baileys 6 stays linked: after the update and a VAF restart WhatsApp reconnects with the same login, no new QR code. If WhatsApp asks for a new code all the same, use **Re-link (new QR code)** in the WhatsApp settings and link the number again; contacts and chats stay in VAF.

The first connection changes the login for good, so VAF keeps the state from before until then:

- **The copy:** before Node starts for the first time on such a login, VAF copies the folder to `~/.vaf/users/<name>/whatsapp.before-7`, owner-only like the login itself (`whatsapp_auth.keep_login_copy`). A copy of this login that is there is never overwritten; one of another login (another `me.id`: the number was linked anew under an older VAF) is replaced. No VAF backup contains it. When it cannot be made (disk full, permissions), WhatsApp does not start and says so.
- **When it goes:** once WhatsApp is connected (`note_connected`, which also records the connected login in the folder's `vaf-connected-7.json`, format tag `waconnected-1-5b33ae`; a file without that tag does not count), with **Re-link**, or with the account. The next VAF start removes a copy whose login has connected or is gone.
- **Going back to an older VAF:** look whether `whatsapp.before-7` is still there.
  - *It is there:* WhatsApp has not connected with the new version yet, and the link can be kept. Do not press **Re-link** or **Reset and get a new QR code** first: that deletes the login and the copy. Stop VAF, install the older version, delete the folder `whatsapp`, rename `whatsapp.before-7` to `whatsapp`, and start VAF. No new QR code is needed, unless WhatsApp itself has ended the link (the log says status code 401): then link the number again. Rename it rather than copying it: a copy left behind would be kept at the next update although it is out of date by then.
  - *It is gone:* WhatsApp has connected with the new version, and an older one cannot read the login any more. Install the older version, use **Re-link** there and link the number again.

### Config File

WhatsApp configuration is stored in `~/.vaf/config.json` (or your platform config path) under `whatsapp_config`:

```json
{
  "whatsapp_config": {
    "enabled": true,
    "inbound_to_agent": true,
    "reply_window_hours": 72,
    "whitelist": [
      {
        "phone_number": "+49123456789",
        "user_scope_id": "<uuid-from-auth-or-local-admin-scope>",
        "vaf_username": "admin"
      }
    ]
  }
}
```

The `whitelist` entry is the **registered main-user number** of that VAF account (the number the user chats from), never the linked account. **Best practice:** Use the same `user_scope_id` as the Web UI for that user. For the local admin, use the value of `local_admin_scope_id` in config (set automatically by bootstrap when the first admin is created, or set manually). The bridge resolves missing `user_scope_id` in whitelist entries via `get_local_admin_scope_id()`, so the local admin's WhatsApp sessions use the same scope as CLI and localhost - one identity across Web, CLI, and WhatsApp. An entry belongs to the account its `user_scope_id` names and to nobody else; the name decides only for an entry without a scope (`messaging_connections.entry_belongs_to`). So the number of a deleted account stays stored and acts for nobody, also when a new account gets the old name. The exception is an entry without a scope, which only a configuration edited by hand holds: it belongs to whoever has that name now. A `whitelist` that is not a list, or an entry that is not an object, counts as empty (`messaging_connections.whatsapp_owner_entries`, the one reader): nobody is the owner until a number is registered, and the settings open. `POST /api/whatsapp/whitelist/add` takes the scope from the account itself: the caller's own, or, when an admin types another account's user name, that account's (looked up in the account directory; an unknown name is refused). Older versions filed a number an admin registered for another account under the admin's own scope with that account's name. Each time the bridge starts, such an entry is moved to the account it was registered for ("access removed" for the admin's account and "access given" for that account in the security log); when that account already holds the same number, the misfiled entry is removed instead and only "access removed" is recorded. A restart cannot attribute every row, and these stay as they are for an admin to review and remove: an entry filed under the name "admin" while the admin has another name (the admin's old alias and also a possible account name), an entry whose name matches no active account or matches two accounts only by letter case (such as "Straße" and "strasse"), an entry whose name is, by letter case, the account it is filed under, and an entry under an account that is not an admin.

Authentication (Baileys session) is stored per user under `~/.vaf/users/<username>/whatsapp/` (or the platform-specific data directory). Do not commit these directories to version control.

### Configuration Options

| Key | Type | Description |
|-----|------|-------------|
| `enabled` | bool | The local admin's own WhatsApp switch. Every other account has its own under `connection_enabled_by_scope`; none of them gates another's process |
| `inbound_to_agent` | bool | When `true`, accepted incoming messages are enqueued and the agent replies. When `false`, WhatsApp is send-only: the agent can still send, but no incoming message triggers it |
| `whitelist` | array | Registered main-user numbers (E.164) with `phone_number`, `user_scope_id`, `vaf_username`, full chat as the owner, filed under the account's own scope. Registering a number updates that scope's entry; an older install can hold several entries for one scope, and every one of them is that account's. The linked account's own number is refused here |
| `reply_window_hours` | number | DISPLAY ONLY: how long a conversation the agent itself started counts as live in the WhatsApp window. Default `72`; `0` hides the line. It admits nobody, and the reply lane does not read it: who is answered is the person's own state in the contact book plus the channel switch. Until this round the same number was a door, and one message from the agent handed its recipient three days of access on a channel the owner had closed. The value is measured from the newest outbound message the AGENT sent in the per-user message store (a message the person sent from the dashboard opens nothing), and a reply inside it extends it |
| `chat_sync_interval_sec` | number | Interval in seconds for periodic full chat list sync (default: 600 = 10 min). The bridge requests `getChats` from the Node so the bot and dashboard have the latest chat list (names, last_ts). Set to `0` to disable. |
| `lid_to_e164` | object | The shared LID map, `{"<lid>@lid": "+<number>"}`, read by every account's bridge. Written by an admin's **Assign number** and by an admin's own bridge when WhatsApp supplies a LID's number; never by a settings save. See [Who may bind a LID chat](#who-may-bind-a-lid-chat) |
| `lid_to_e164_by_scope` | object | `{"<user_scope_id>": {"<lid>@lid": "+<number>"}}`: the **Assign number** of every account that is not an admin, read only by that account's own lane (at most 1000 per account). Route-written, never by a settings save |
| `lid_learned_by_scope` | object | The same shape: what WhatsApp told the bridge of an account that is not an admin, read only by that account's own lane (at most 1000 per account, the oldest goes first). Written by the bridge (`contacts_store.learn_whatsapp_lid`), never by a settings save |

### Who may write in

- **Registered main-user number** (config whitelist): Each entry maps a phone number (E.164, e.g. `+491761234567`) to a VAF user. A message from it is the owner talking to the agent: full chat, all tools. Only this number is the target of `send_whatsapp()` without `to_phone`, of `send_to_user` and of `main_messenger = whatsapp`.
- **Contacts (Front Office)**: A contact you set to **allowed** under **Let the agent reply** can write to your assistant (handled in your context, restricted tools), whatever the Inbound switch says. For WhatsApp, the contact **must** have that WhatsApp number stored in their **Channels** (type "phone" or "WhatsApp").
- **The reply window is display only.** When the agent writes to a number (`send_whatsapp(to_phone=...)`, or a reply in a Front Office chat), the window's timestamp says how long that conversation counts as live: the WhatsApp window shows it, and nothing else reads it. It admits nobody. It used to: for `reply_window_hours` (default 72) anybody the agent had ever written to could write back and be answered, in every mode, so one `send_whatsapp` on a channel the owner had closed handed that person three days of access (live incident). Whether a reply is answered is the same question the first message asked: the owner's own number, the person's state in the contact book, or an open channel. The rule itself has one implementation left, `vaf/core/inbox.reply_window_until` over the store's overview: the agent's own message opens the window, a reply inside it extends it, a later message does not, and a message YOU send from the dashboard's compose box opens nothing at all (it is stored as an outbound row under `OWNER_SENDER`, which the rule leaves out). The bridge's own copy (`conversation_open_until`) is gone with the door it served. NAMED BOUNDARY: `reply_window_hours` is kept because the window still shows the value; deleting the setting outright touches 93 sites in 26 files and is its own round.

The bridge resolves the sender once: the config whitelist decides the owner's own number, and the contact book is read for THAT person's record (`contacts_store.find_contact_by_channel`, then `sender_access` for their state), from the user's OWN book only (their scope file, then their legacy per-username file). The phone-set detour is gone with the reply window: a set built from the old flag could say "allowed" while the record said "denied", and the set was consulted first, so the denial was never read. The local admin's book is never consulted for another user: it used to be, which let a person the admin had cleared write to any user's agent number. A reply-lane call that arrives without a scope is the local admin's when its name is empty, "admin" or the admin's own name, and is then checked and sent under the admin's own scope and name (`config.messenger_lane_identity`); one that names anybody else is refused. The reply lane asks the SAME function: the headless runner's reply and the owner delivery go out only to a registered number, a contact the owner allowed, or anybody while Inbound is open (`_is_reply_allowed`, which calls `evaluate_ingress`); an unresolved `@lid` matches none of them. Asking it twice in two shapes is how the two sides drift, and the drift is silent: the agent could answer somebody who is no longer allowed to write.

**What the agent sends to a number on YOUR chat turn waits for you.** `send_whatsapp(to_phone=...)`
is the only messenger call that can reach somebody other than you, and it is the one that skips the
reply-window check to do it. Ordered in the web chat, the call is parked instead of sent and the
turn ends there: the card in the conversation sends, edits or discards it (an edit replaces the
call's `message` argument and the preview together, `channel_message_store.revise_held_send`),
`vaf outbox` does the same from a terminal, and the switch is
`outward_send_hold` (see [`vaf/core/outbound_hold.py`](../../vaf/core/outbound_hold.py)). A
number the agent writes to may hold only ASCII digits, one leading `+` and the separators
space, `-`, `.`, `/`, `(` and `)` (`shown_text.phone_digits`): measured, the bridge kept every
character whose `isdigit()` is true, so an Arabic-Indic or full-width digit landed in the JID,
and `+491761234567 ext 99` dialled `49176123456799`. `send_whatsapp` refuses anything else with
its E.164 hint in every lane, and the hold refuses it before it is parked
(`outbound_hold.park_refusal`), so no card shows one number for a send to another. Every
outbound lane (the tool, the dashboard routes, the bridge's name pass and the registered
main-user number) turns a number into its JID through ONE function,
`contacts_store.whatsapp_send_jid`: `phone_digits`, then the contact book's canonicaliser
(`phone_digits_canonical`, so `0176 1234567` and `0049 176 1234567` are dialled as
`491761234567`; a national number is read as German, the one national convention the book
knows), then 7 to 15 digits, then a LID from the account's own map (`contacts_store.whatsapp_lid_map`) by the EXACT number (the
copies it replaced matched by suffix, so `+34917612345` reached the LID of `+4917612345`). The
sender loop's voice and text LID preference reads the same map through the same exact match. A number with several LIDs is
sent to the NEWEST one (`contacts_store.newest_lid_for_digits`): a binding that is written, or
learned again from a message, moves to the end of its map (`bind_whatsapp_lid`). What an account's
own bridge learned counts as newer than the shared map, and its own assignment as newer than both.
The cards show the number as the lane dials it, anything else marked (`⟨U+0667⟩`), and a
number the lane reads in another form gets that form in brackets
(`01761234567 [+491761234567]`). A
request of the Veyllo App's own agent is held the same way, whatever the switch says, and the
phone that asked also shows it as a confirmation card (Yes sends it, No discards it, no answer in
ten minutes leaves it waiting in the web UI; one decision wins on both surfaces,
[VEYLLO_APP.md](VEYLLO_APP.md#the-apps-agent-can-ask-your-agent)). The park
stores the CALL, never an outbound message row, because a message row is a message that left, for a message
nobody has agreed to send, and the approval runs the tool again with the approving person's
identity so the recipient check and the bridge path stay the tool's own. Before it, the account
is asked for the tool as it is before every call (`account_refusal`): when an administrator has
taken it away, or the permission cannot be read, nothing is sent and the draft waits. A document waits with its
call: it is judged and opened under the rules for the tool's `file_path` when the draft is written,
and an encrypted copy is kept beside the account's message store (`held_files/`), so what leaves is
the file as it was then, whatever became of the original. Editing changes the words, never the
file. The copy goes when the draft is sent, discarded, replaced or ambiguous, and stays after a
refusal, so a second Send has it. A document over 100 MiB, one the account may not read, one that
cannot be kept and one that would take the account's waiting files over 500 MiB together
(`channel_message_store.HELD_FILES_LIMIT`) make no draft: nothing is sent, and the agent is told
why. A draft whose copy is missing or damaged is not sent and says that it has to be asked for
again. A Send that fails before the tool runs leaves the draft waiting as it was, with its file.
Deleting the chat discards the drafts that still wait in it, with their files; archiving keeps them.
What the send answered decides
what becomes of the draft, read from the tool's own declaration (`SendWhatsAppTool.delivery_markers`,
the send entry's words in `whatsapp_send.SENT_TEXTS` / `SEND_UNCONFIRMED`): sent uses it up; a
refusal leaves it waiting with the reason, sendable again; no delivery confirmation in time - or an
approval that was stopped or ran past its budget, since it runs bounded - makes it **ambiguous**:
the message may have left, so it is never sent again with one click, only dropped after a look at
the chat. A second Send of a draft that already left answers what the first one got and sends
nothing. A send without `to_phone` goes to
the registered owner number and is never parked, and neither are the Front Office answers, the
automations, the workflow steps or a timer the person scheduled: anything that runs while
nobody is watching sends as before.

**Chat list sync:** So the bot and dashboard always see the latest chats (e.g. for the `inbox` tool, Connections UI), the bridge runs a **periodic sync** every 10 minutes by default: it sends `getChats` to the Node, which returns the full chat list (Baileys `chatStore`); the Python side merges that with **chat_activity** and with **chats from the message store** (all chat_ids that have at least one message in `channel_messages.db`), so the inbox is persistent like mail/Telegram. You can change the interval with `whatsapp_config.chat_sync_interval_sec` (seconds; `0` = disabled). **All chats** from the linked device (including @lid chats) appear in the list; the agent can use the `inbox` tool to list them and `read_whatsapp_chat(chat_id=...)` to read messages. The chat list is whatever WhatsApp sends in the initial **messaging-history.set** (on connect) plus any **chats.upsert** / **chats.update** / **messages.upsert** (new chats when someone writes). After a bridge reconnect the Node may have only a subset of chats; the dashboard also shows chats with **activity** (including rejected senders), so numbers that have written at least once stay visible as Read-only. If you only see a few chats (e.g. only newsletters or recent ones), WhatsApp may be sending the full list in batches – wait 1–2 minutes after connecting and click **Refresh** again; the Node merges every batch into the list. **"Load all WhatsApp chats"** (Refresh when connected) re-requests the current list from the Node; it does not trigger a new history sync from the phone (Baileys has no API for “sync all chat list again”). Message history the agent can read is what the bridge has received or sent, plus what **Load older messages** in the dashboard pulls in per chat (on-demand history sync, see the command table below); there is no whole-account re-sync after the initial one.

- **@lid (Linked ID)**: WhatsApp uses **LID** (Link ID) as a privacy-preserving identifier: it often replaces the phone number (JID `number@s.whatsapp.net`) with something like `XXXXXXXXXX@lid`, especially in groups and Communities, so participants don’t see each other’s numbers. The LID is **account-specific**, stable across chats, and sent over WhatsApp Web/Multi-Device. **On the phone app**, if you have the person in your **phone contacts**, WhatsApp can resolve the LID and show the saved name and number – but that resolution happens on the phone. **Our bridge uses the Linked Device API** (Baileys): it only knows a LID’s number if WhatsApp **sends that mapping to the linked device**, which it does in several events and with most messages (see [Where a LID's number comes from](#where-a-lids-number-comes-from)); the dashboard shows it as `resolved_e164_from_node`. WhatsApp does **not** always sync “saved contact → LID resolution” to linked devices, so even with the contact saved on your phone, the bridge may never receive the number for that LID. When we do receive it, the chat is shown as resolved (no manual step). When we don’t, the only way to allow replies is to assign the chat to its number (**Assign number** in the dashboard, see [Who may bind a LID chat](#who-may-bind-a-lid-chat)). **Inbound rule:** A message is accepted only when the sender JID or the resolved `fromE164` matches the whitelist or a Front Office contact. **Unresolved @lid** (no `fromE164` from Node and no entry in the account's LID map) are **rejected** so that strangers cannot reach the assistant.

#### Who may bind a LID chat

A binding says "this LID chat is this number", and the number then decides everything: the
registered main-user number gets the owner lane with every tool, an allowed contact the Front
Office. So who may write one is a security question, and the answer depends on where it acts:

- **An admin's binding is shared.** `POST /api/whatsapp/lid-assign` from an admin writes
  `whatsapp_config.lid_to_e164`, which every account's bridge reads, as do the store, the
  contact lookup, the inbox and every send to that number (`whatsapp_send_jid`).
- **Everybody else's binding is their own.** From any other account the same route writes
  `whatsapp_config.lid_to_e164_by_scope[<their scope>]`, which only their own lane reads
  (`contacts_store.whatsapp_lid_map(<scope>)`: the shared map, then the pairs that account's
  bridge learned, then its own assignments, the later one winning). It never touches the shared map or another account's. At most 1000 per account (409
  beyond that; changing one of them is always allowed).
- **Why not "only to your own whitelist number or contact".** Both are the caller's own
  word: any account may register any number as its own main-user number or contact. Measured
  on the single shared map: a non-admin bound a LID to the admin's own number, the admin's
  bridge then answered that sender as the admin (owner lane) and saved it as the admin's
  endpoint, and every send to the admin's number went to that sender.
- **What is checked for everyone.** The LID is ASCII digits and `@lid` (at most 24 digits),
  the number 7 to 15 digits as every send reads it (`shown_text.phone_digits`, then
  `whatsapp_store_key`, so `+49 170 ... ext 9` is refused), and the LID's digits must not be
  the number's own (that is not a LID). The stored value is `+<canonical digits>`.
- **Nothing is guessed.** The dashboard used to bind a LID chat on its own when an account had
  one allowed contact without messages and one LID chat with messages, on a GET and into the
  shared map. That guess is gone: the dashboard reads bindings, it never writes one.
- **What the bridge learns follows the same line.** When WhatsApp sends a LID's number
  (`fromE164` with a genuine LID), an admin's bridge writes it to the shared map and everybody
  else's to `whatsapp_config.lid_learned_by_scope[<their scope>]`, which only their own lane
  reads. WhatsApp also passes on what the account's phone has in its address book, so such a
  pair is that account's word like an assignment: in the shared map it would decide where the
  other accounts' sends go and whose chat a message is shown in. At most 1000 per account; the
  oldest learned pair goes first, an assignment never.
- **When such an account becomes an admin,** each pair its WhatsApp names or it assigns from then on
  goes to the shared map (`contacts_store.share_whatsapp_lid`). Its own maps from before still
  outrank the shared one on its own lane, so the same write settles this LID there too. A pair its
  WhatsApp names changes only its learned map, and an assignment it made itself stays in force on its
  own lane; an assignment it makes now changes both maps. Earlier LIDs of the same number stay in
  them, because messages are stored under them and belong in that person's chat; the new pair is then
  added behind them, so a send goes to it. The earlier pairs are not moved to the shared map: they are one account's word
  from a time it spoke for itself only. A LID an older version dropped from the chat comes back when
  WhatsApp names it again or with **Assign number**.
- **Bindings made before this rule, and pairs a bridge learned before it,** stay in the shared
  map and keep applying to every
  account: nothing recorded who wrote an entry, so a migration could only guess. The security
  log has a `channel_paired` event for each one made through the route (`path` is the LID,
  `username` who made it); an admin removes an unwanted one by hand (see the troubleshooting
  below). A non-admin's binding carries ` (this account only)` in that event.

#### One process per account

Every lane that writes to a Node process (the sender loop, `send_whatsapp`, the chat list,
history, avatars, names, the LID mappings, the connection check) asks
`whatsapp_bridge._process_for` with the account's scope: the account's own process, or the
process started for the SAME scope under another name (the same account under another spelling),
however many accounts run, and otherwise none. Measured on the twelve hand copies it replaced, which
took the only process whoever it belonged to: an account without a linked WhatsApp sent from the
admin's agent number, listed the admin's chats and loaded their history. Such an account now
gets "No WhatsApp process runs for this account" and an empty chat list. No lane asks without a
scope: the dashboard, the debug view, the avatar, the older-messages, the contact and the
chat-sync routes pass the signed-in account's scope, the bridge's own chat-sync loop and the
reconnect check pass each process's registered scope, and a request without one gets no
process. A name is no proof of an account: measured while the read lanes still asked by name, a
deleted account's process, still registered under its name, answered a new account of that
name, and with the account directory unreachable an account "Straße" reached the local admin
"strasse"'s process. A send that knows its scope
(the reply lane, `send_whatsapp`, the dashboard's send; the queue item and the file-IPC request
both carry it) is held to that scope even under the process's own name, and a notification
that arrives without a name is delivered under its scope's account
(`messaging_connections.send_to_main_messenger` resolves the name; the registered-number
lookup with a scope matches that scope only). The saved chat of an account counts only while it
is one of that account's registered numbers, or a LID its map binds to one. Anything else (a
contact, another account's number, a number nobody registered, a group) is removed on the next
read, before anything is sent, and logged once as `owner_endpoint_reset` in the security log
(`messaging_connections.get_whatsapp_chat_jid`). The send then uses the account's other saved
chat if one is left, else its own registered number; without one, WhatsApp delivery has no
destination and the message goes to the web UI. A chat saved under another account's name is
not read at all, so it is neither used nor reset and logs nothing. A send that carries no
account (the Discord bridge's `send_to_user`, reminders saved by older versions) is the local
admin's: it goes out only through the admin's own process, to the chat saved or registered
under the admin's account or to the web UI, even where an ordinary account was registered under
the name "admin", and a send without an account that names anybody else is refused
(`config.messenger_lane_identity`; `whatsapp_send.send_with_confirmation` answers "a request
without an account acts only for the local admin").

The bridge starts a login folder for an account when the folder's name is the account's stored
name, or when it is that name's folder on this file system (Windows and macOS may keep an older
spelling on disk); the process runs under the stored name. A second folder whose name differs
only by letter case, on Linux a deleted account's for example, is a login of its own and is not
started (`whatsapp_auth.linked_accounts`).

Everything else that asks for an account's login finds the same folder, by the account's scope and
whatever its switch says (`whatsapp_auth.login_name`): `linked`, `linked_phone` and `configured` in
`/status` and `/dashboard`, the inbox's status, the channels an agent may send on, `/qr/start` and
`/qr/reset`. This matters where the local admin's name is spelled differently in the configuration
and in the account's row, which the sign-in carries. A name that is another account's finds
nothing, and `/qr/start` and `/qr/reset` refuse it (`login_name_unusable`).

Where an earlier version linked that account under both spellings, two login folders lie side by
side. The one under the configured name is the login; the other is neither used nor removed. A
Re-link or Disconnect removes only the login in use, and the other folder is the account's login
from then on: the window then names that folder's number, or says that WhatsApp logged it out.
Disconnect once more to remove that one too, then link again.

The sync of the contacts, of the chat list and of older messages and the dashboard's send answer
503 when no process of the signed-in account runs, with the reason a send would get ("No WhatsApp
process runs for this account. Start or link WhatsApp in Settings, Connections."). The answer
does not depend on whether another account's WhatsApp runs.

#### Who starts and stops what

`POST /api/whatsapp/start`, `/stop` and `/restart` (`vaf/api/whatsapp_routes.py`) act on the
whole bridge for an admin (`caller_is_admin` in `vaf/auth/caller.py`, the tokenless desktop included) and on
the caller's own process for anybody else:

- **An admin**: Stop ends every account's process, Restart restarts all of them, and Start
  brings the bridge up when it is down. While it runs, an admin's Start also starts every
  switched-on, linked account that has no process yet (`start_missing_accounts`). Start and
  Restart report an account whose own process could not be started, with the reason
  (`start_report`): in the answer's `message`, one line per account, when others run, as a 500 when
  nobody does. `refused_accounts` carries the same accounts with a coded reason each, from which the
  window words its lines (see [Answers and codes](#answers-and-codes)); Restart also lists the
  names as `refused`. Each account keeps its
  own reason until its next start, found by the account under either spelling of its name
  (`start_refusal(username, user_scope_id)`).
- **Anybody else**: Start, Stop and Restart act on their own account's process only, as their
  sign-in names it (`request_account` in `vaf/auth/caller.py`; no body or query parameter is read).
  `start_account` starts it into the running bridge, or brings the bridge up with this process
  alone; it refuses (400) an account that is not linked, whose own switch is off, or whose
  sign-in scope is not the account's own.
- **Each account's switch is its own.** `PUT /api/whatsapp/switch` (`{"enabled": true|false}`,
  a strict boolean, 422 otherwise) is the Connections toggle, the stopped banner's Start and
  Refresh's start, for every account, admins included: it writes the caller's own switch first
  (`Config.set_own_channel_switch`: the local admin's is `whatsapp_config.enabled`, everybody
  else's an entry under `connection_enabled_by_scope`), then starts or stops the caller's own
  process and nobody else's. A start it cannot make keeps the switch on and answers why (400 or
  500 with `detail`, as Start). No switch gates another account: the local admin's switch off
  stops only the local admin's process, an ordinary account runs while it is off, and a second
  admin's switch-off stops only theirs. Measured before: the toggle saved the switch and then
  called Stop, which for any admin ends every account's process, and the global switch was the
  master gate of every start. Named boundaries: while the bridge is down, an admin's own
  switch-on starts only the admin's own account; the others wait for an admin's Start (the
  whole bridge), a VAF restart or their own start. And an admin keeps one account's WhatsApp
  off only by deactivating the account (Settings, Users): an admin's Stop holds only until
  that account starts its own, since no route writes another account's switch.
- **The spawn gate asks the switch.** Every spawn, into the running bridge or by the bridge
  thread, asks the account's own switch under `_spawn_lock` (`_account_may_start`). The switch
  route writes before it stops, and the stop takes the same lock, so a start that raced a
  switch-off leaves no process behind; a start the switch refused at that point answers 400,
  not 500.
- **Nobody to run.** An admin's Start or Restart with no account linked and switched on
  answers 400 "No account has WhatsApp linked and switched on. Link WhatsApp and switch it on
  first." and starts nothing (it used to
  answer "WhatsApp bridge started." with nothing running).
- **A newly linked account** therefore starts as soon as it is switched on in Connections,
  with no restart and nobody else's connection touched.
- **`running`** in `GET /api/whatsapp/status` and `GET /api/whatsapp/dashboard` is the caller's
  own process (`has_process_for_user`, held to the caller's scope), so the dot, the banner and
  the Connections badge show that account's WhatsApp, not whether the bridge runs for somebody.
  The banner over the chats shows while the account's connection is not running or its switch
  is off, and says which case it is: switched off for this account, or switched on but not
  running, in which case it names both ways out (start it, or link again if the
  session expired), because nothing in the status tells an expired session from a stopped
  process.
- **The scope decides, not the name alone.** A non-admin's stop and restart name the caller's
  scope as well, so an ordinary account whose name equals another account's (one named like
  the local admin) stops nothing of that account's, and its restart stops nothing at all
  unless it could start again (`restart_account` checks first).
- **A process VAF tried to end acts for nobody.** Every process VAF ends (an account's stop or
  restart, the bridge's shutdown, a registration replaced by a new spawn) is retired first
  (`_retire`, a mark on the process object), and nothing it writes afterwards is acted on: its
  readers drop the next line they see. One that survives the kill as well stays registered
  and the stop answers 500, so no second Node starts on its login; that holds for a failed
  account stop exactly as for the bridge's shutdown. Such a survivor gets no lane write, a
  send for its account answers "The previous WhatsApp connection of this account has not
  ended yet. Try again shortly.", and a start of that account answers 500 with the same text until
  it has ended; so does a start under a name whose live process was started for another
  scope (an account that reuses a deleted account's name). An expiry line (`qr`) stops only
  the process that wrote it, and only while that process is still the account's registration,
  so a line an old process's reader was already dispatching cannot end the replacement a
  restart brought up. An admin's Restart WhatsApp names the accounts its new run skipped for
  that reason (`not_started` in the answer; the window shows "WhatsApp restarted, but not
  for ...", with the next step: Restart WhatsApp again in a minute, since a survivor that has
  ended blocks nothing, or restart VAF if it never ends, which drops its registration). It
  takes them from the spawn decisions themselves, waiting for the new run's spawn phase at
  most `RESTART_REPORT_WAIT` (15 s) and naming nobody after that. A send while no bridge runs
  answers at once that the bridge is not running. A whole restart waits for the shutdown
  (both waits of every process still registered or still being terminated, plus a margin)
  and answers failure (500, "The old WhatsApp process did not stop in time; try again.")
  when it overruns, instead of a success that started nothing.
- **A run has one end.** Each bridge start makes a new stop for that run, and its sender loop,
  chat-sync loop and readers watch only their own, so no thread of an earlier run wakes into a
  later one. However the bridge thread ends (a stop, nobody to run, or a failure), the same
  end runs under `_spawn_lock`: spawns close, every waiting start is answered, the run's stop
  is set, the reply callback goes, every registered process is retired and terminated, and the
  state file says not running. A send its sender loop takes after the run's stop (one queued
  ahead of the shutdown's end marker) is not written; it answers "WhatsApp is stopping; try
  again in a few seconds.", because the next run's process must not get a second writer.
  Named boundary: an agent reply queued at that instant (`_enqueue_reply`, which carries no
  request id) has nobody waiting for an answer, so it is dropped and logged. If
  the bridge thread cannot even be started, the start is rolled back the same way. A failed
  bridge thread therefore stops its run's processes and
  loops and is reported as not running; the reconnect worker brings it back (see the next
  bullet). A Stop that arrives while a start
  that brought the bridge up still waits for its spawn cancels that spawn, and such a start
  answers only once its own spawn happened or failed; one that timed out while a start into
  the running bridge brought its account up meanwhile answers success.
- **The reconnect worker reconnects accounts, not the bridge.** Every two minutes, one pass of
  `whatsapp_bridge.Reconnector` (started with the web server, whoever is linked): each account
  that is linked, has its own switch on and has a process registered for its own scope is
  restarted when that process has ended or has not been connected for 90 s, at most three
  times, 180 s apart; every refusal is logged with its reason, and after the third try one error
  line says to restart it by hand. An account seen connected starts a fresh count. The restart
  is of exactly the process the pass judged, checked, stopped and spawned in one hold of the
  spawn lock and only into the running bridge (`_reconnect_account`), so a Stop by the account
  or an admin that lands while the pass waits for the connection check is never undone. A
  restart whose spawn failed leaves no registration; it is tried again, up to the same bound,
  while the account is still a member of the run (`_RunOutcome.members`), and the account's
  own Stop ends that. It leaves alone every other account without a registration (stopped by
  its owner or an admin, or ended by an expired session) and a process that survived its kill
  while it runs; once that one has ended, the account is started again while it is still a
  member of the run (the survivor of an admin's restart is; a process its owner's Stop could
  not end is not). While the bridge is down, it is started again only when its last run failed
  (the bridge thread raised), no Stop of the whole bridge came since that run started (an
  admin's `POST /api/whatsapp/stop` counts one whether or not a run is up, and the count is
  read in one step with the new run's start, so a Stop during the recovery cancels it), and
  fewer than three such starts were made in a row without an account seen connected; it starts
  only the failed run's current members that are still linked and switched on, read in that
  same step, so an account stopped on request before the failure or during the recovery stays
  stopped. The recovery is of the current run only: once another run replaced the failed one,
  it is not started. Named boundary: the failed run's other members are then not brought back
  automatically (an account's own cold start that ended with nobody to run replaces it too);
  they come back through their own start, an admin's Start or a VAF restart. A start that a
  Stop overtook, or one that found no member left to run, is no try, also when its preflight
  failed meanwhile; a recovery whose bridge thread could not
  be launched keeps its intent, and the next pass tries again. The spawn phase of every run
  starts only the run's current members, so an account's own Stop that lands while an admin's
  whole Start is under way holds too. A Stop or a run with nobody to run stays down.
  Named boundary: an account switched on by a settings save alone (not the toggle) has no
  registration, so the worker does not start it; the next VAF start, its own Refresh or an
  admin's Start does. Named boundary: a bridge whose last process was stopped by its owner
  stays up with its sender and chat-sync loops idle, because ending the run on the last stop
  would turn the next account's start into a cold start of the whole run. Measured before: the
  worker restarted the whole bridge while no process was connected, so an account's own Stop
  on a bridge running nobody else was undone for it at the next pass, a failed restart was
  retried without a log line, nothing ran while the local admin's switch was off, and a
  crashed bridge stayed down.
- **An account that ends takes its WhatsApp with it.** Deactivating or deleting an account
  (Settings, Users) stops its process, cancels its pending start and ends its link flow (the
  revocation listeners of `whatsapp_bridge` and `whatsapp_routes`); a demotion or a narrowed tool
  list stops nothing, and reactivating starts nothing by itself. Deleting also removes the
  account's login (`users/<name>/whatsapp`) and picture cache and drops what the bridge cached
  under its name (`forget_account_login`), once no Node runs on the folder. The bridge registers
  this as its step at the end of an account (`vaf.add_account_end_step`), so every way of deleting
  an account runs it. While a Node still runs there (a process that survived its kill) the folder
  is kept, the answer of the deletion names it in `left`, and the next start of VAF tries again.
  The account's registered numbers and its own LID bindings leave `whatsapp_config`, and its
  WhatsApp chats go to its own chat archive; see "The end of an account" in
  [USER_ISOLATION.md](../security/USER_ISOLATION.md). Measured before: a revoked account's process kept running, and a
  new account under a deleted account's name ran the deleted account's login as its own agent
  number, with that account's `linked_phone`.
- **One Node per login.** `spawn_node_bridge`, the one place Node starts, refuses a second live
  Node on a folder one already runs on, reached through another path or a link included
  (`LoginInUse`). So the QR link never starts next to the account's running connection:
  `POST /api/whatsapp/qr/start` answers 409 (`login_in_use`), and the setup window says that
  WhatsApp runs on this login and offers "Try again". An account's start answers 500 "The previous
  WhatsApp connection of this account has not ended yet" while a link Node runs on its login. Named boundary: a start that races past
  that check is refused by the spawn itself and answers "Failed to start WhatsApp".
- **Re-link stops your own connection first.** `POST /api/whatsapp/qr/reset` ends the caller's
  link flow, stops the caller's own process (held to the caller's scope; 500 when it does not
  end) and removes the login only when no process runs on it any more (409 otherwise); it stops
  nobody else's process. The link flow is keyed by the account's scope, never its name: a flow
  replaced by a new `/qr/start` or ended by a revocation spawns nothing and writes nothing
  afterwards, and `connected` is reported only after the link Node's exit is confirmed, so
  the account's own start that follows does not find it still on the login; a link Node that
  survives its terminate and kill is reported instead (`link_process_survived`), and its handle is
  kept, so the next start or reset ends it again. The setup window shows that one in amber with
  "Close" alone: the login is good, and a reset would remove it. A refused reset is shown where it
  was asked for: the setup window does not start a new flow, Re-link leaves the WhatsApp window
  open, and Disconnect leaves the card as it was. Each account's start and reset run as one
  transition under a lock of their own (end the old flow, look at the login, install the new flow or
  stop and remove): two starts at once can no longer leave a Node running whose flow the
  other replaced, and a start cannot spawn a link Node while a reset removes the login. A
  start or reset that finds the account's transition still running after 2 s (a link Node
  that resists its end) answers 409 "WhatsApp setup is still busy for this account. Try again
  in a few seconds." instead of waiting. Every spawn, the account's process and the link
  alike, is refused for an account that was deactivated or deleted meanwhile, so a start
  already under way when the revocation landed starts nothing: the account's process asks
  `_account_may_start` (not revoked, still standing) under `_spawn_lock`; the link reads
  `account_stands` (a store read) before its `_qr_lock`, which `/qr` takes on the event loop,
  and asks only the in-memory `is_revoked` mark under it.
- **Cached answers belong to their scope.** The chat list, the LID mappings and the contact
  names the bridge keeps for a lane that gets no fresh answer (the bridge down, or no process
  of the account's own answering) are keyed by the process name and record the scope of the
  process that wrote them; a cached answer goes only to that scope. Measured before: with a
  deleted "bob"'s chat list still cached, a new account "bob" read it. A deletion drops the
  deleted scope's entries before anything else.
- **Deletion removes only one folder.** Accounts from before the rule on the shape of a name can
  be called `admin/`, `./alice` or `..`, and `users/<name>/whatsapp` of such a name
  opens another account's login or a folder outside `users/`. Deletion and `/qr/reset`
  remove nothing for such a name (`whatsapp_auth.is_one_folder_name`), and deletion keeps a
  folder that the kernel resolves to any other account's (`os.path.samefile`, asked of every
  account), and the whole login when the account directory gives no answer to ask it by.
  Measured before: deleting an account named `admin/` removed the owner's login. A new
  account's name has to be one plain folder name on Linux, Windows and macOS
  (`account_names.check_account_name`, which asks `path_jail.portable_entry_name`). Refused, for example: a `/` or `\`, `.` or `..`, a
  leading or trailing dot, a trailing space, `con` or `com1` (Windows device names), `a:b`
  or `a*b` (characters Windows refuses), `a~1` (the shape of a Windows short name), invisible
  characters such as a zero-width space, and more than 50 characters. A decomposed accent is stored composed.
  WhatsApp linked under such a name stays in its folder after the account is deleted, and its
  Re-link answers "This account's name cannot be used as a folder name, so its WhatsApp login
  cannot be removed here. The folder this name opens may belong to another account; ask
  whoever runs this server to check it before removing anything." A login is also
  kept when the account directory answers nothing at deletion: an unreachable account store,
  or a desktop install whose owner has no account row of its own, where deleting the last
  ordinary account leaves the directory empty. The admin sees nothing on screen in either
  case (the answer of `DELETE /api/users/{id}` names the second one in `left`); the server log has a WARNING ("the login of the deleted account ... is kept, the
  account directory could not be read"). You can leave such a login: it is moved aside when
  the name is used again, and a name whose folder belongs to another account is refused for a
  new account.
  Before you remove a kept login by hand, check whose it is: (1) resolve the folder's real
  path, for example `realpath ~/.vaf/users/<name>/whatsapp`; (2) compare it with the real path
  of every other account's login folder (`realpath ~/.vaf/users/*/whatsapp`, the owner's
  included); (3) remove it only if it is no other account's folder; (4) otherwise, or if you
  cannot tell, leave it where it is. A name shaped like a path opens another account's
  folder: for `admin/` the folder is the owner's login, for `./alice` it is alice's, and that
  folder is theirs, not the deleted account's, so leave it alone.
- **Named boundary: the Telegram and Discord bridges were not measured.** Each keeps one
  module-level stop (an Event or a flag) and one sender loop, the pattern that let a WhatsApp
  sender loop outlive its run. Neither has a request folder with several consumers, so the
  double send measured here has no counterpart there; whether a loop of theirs can outlive a
  failed start was not measured.

Measured before: an ordinary account's Stop ended every account's process and its Restart
restarted all of them, while its Start answered "already running" and started nothing for it,
so a newly linked account's process came up only with a restart of everybody's. Every spawn and
every stop runs under one lock (`_spawn_lock`), the bridge's shutdown included, so one account
never gets two Node processes on one login, and no process outlives the bridge unless it
survives the kill too (it then stays registered, so nothing starts next to it; once VAF has
tried to end it nothing it writes is acted on and its account cannot start until it ends). Pinned by
`tests/test_whatsapp_account_process.py` (with a seeded fuzz of the lifecycle) and the
`PROCESS_RULES` table in `tests/test_channel_route_write_rights.py`.

Measured before the run had one end, with fake processes: two threads draining three request
files per round handed out 410 of 600 files twice. A bridge thread that failed left its sender
loop polling the request folder and the state file at `running: true`, and the next start added
a second sender loop next to it. Alice's own restart, while her old process still held a `qr`
line in its pipe, had that line stop her new process. With the start's `running: true` written
after the bridge thread started, 39 of 200 starts with nobody to run left the state file saying
running. Pinned by the same file and `tests/test_whatsapp_send_request_claim.py`, both with a
seeded fuzz (the spawn gate with injected bridge-thread failures, and the request-file claim).
The claim was a rename at first, and on the Windows CI job requests vanished without being sent
and without a file left behind (11 of 600 in the two-consumer test): a rename is no mutex there,
because MoveFileEx opens the source by name and renames by handle. The claim fuzz and the
two-consumer test therefore also run under emulated Windows file semantics
(`tests/windows_file_semantics.py`), where the rename claim lost 329 of 600 requests. The same
seam runs the switch-off fuzz of `tests/test_whatsapp_own_switch.py`: on Windows a config save
that replaced `config.json` while another thread read it failed with "Access is denied", so
`Config` writes through the store writer's bounded retry.

- **Self-chat (the linked account's own chat)**: A message in the linked account's "message yourself" chat is somebody typing on the agent's phone, not the owner talking to the agent. The bridge drops it before the store, the activity and the queue; a downloaded voice file is deleted. In logs you will see `SELF_CHAT dropped`. The Node decides `selfChat` by comparing the sender with the linked account (for `@lid` senders only after resolving the LID to a number).

- **Human takeover on the agent's phone**: When a person answers a contact from the agent's phone itself (e.g. someone opens the chat with Bob on the company phone and types), the bridge records "owner has control" for that chat and this account (`owner_control_by_scope[<scope>]`, at most 50 chats per account, under the chat's store key, so the pause also holds when the reply went to the number and the contact writes from a LID; a reply to a LID nobody had resolved yet counts as well once the number is known, because the check takes the latest mark under any key of the chat). The agent **pauses replying** in that chat for **10 minutes** after the last such message. Incoming messages from the contact are still stored (message store + activity) but not handed to the agent until 10 minutes have passed with no further human message. In logs you will see `owner_sent chat=… → owner has control` and `owner_control: skip reply (owner has control, 10 min not elapsed)`. **Echo handling:** Only real human messages (sent from the phone) set owner control. When the bridge sends a reply, WhatsApp echoes it back with `fromMe: true`; the Node tracks recent sends per chat (text and voice) and does **not** emit `owner_sent` for those echoes, so the agent can keep replying to the next contact message. The message itself is stored as your own row (`OWNER_SENDER`, with the event's `body`, `message_id`, `content_type` and `msg_ts`; a captionless picture or document arrives as its `<media:type>` placeholder, as the history does), under the same chat key every other row of that chat has (`_store_key`, see [One chat, two addresses](#one-chat-two-addresses); a note to this number's own LID chat is dropped), so the inbox shows the reply and reads the chat as answered by you, never as "agent answered". A status post, a channel post or a broadcast-list send from the phone is dropped before the event. A reaction or a delete from the phone is not a reply and stores nothing. The bridge knows its own echoes by id as well as by body (Baileys hands the id back with the send, remembered whenever the send lands, and `send_result` carries it as `message_id`, a field Python does not read yet: the send-path row keeps its own key), so a chunked reply, a document with or without a caption or a voice note followed by text no longer slips through as yours. The history import labels an outbound row the bridge did not send the same way (the bridge's own sends carry Baileys' id shape, `3EB0` followed by hex, which tells them from the phone's sends, not from another desktop client linked to the same account), keeps what a row the store already holds says, and adds no second row for a bridge send the send path stored the moment it left (same chat, same text or the same media family, within ten minutes; a phone-shaped id is never deduped, so a reply from the phone that repeats the agent's words is kept). Inbound rows carry the message's own time (the payload's `ts`), so a backlog delivered after an outage keeps its order against a reply you sent from the phone meanwhile.

- **Migration from the old model**: Installs that linked the owner's own phone have that number in the whitelist (the old wizard added it). On the next `connected` event the bridge removes a whitelist entry equal to the linked number, logs `WHITELIST removed agent's own number` and leaves a notification asking you to register the number you chat from. Re-link with a spare phone or the company number if the linked account is really your personal one.

#### Answers and codes

A refusal an `/api/whatsapp` route gives is `{"detail", "code", "params"}`: `detail` is an English
sentence, `code` says what happened, `params` holds the values other words need (`VALUE_LIMIT`: a
text is cut at 300 characters). `GET /api/whatsapp/qr` carries `code` and `params` next to `error`
while its status is `error`, and next to `message` while it is `waiting`. An interface decides by
the `code` and shows its own words; the English sentence is for a log, a script and a code it does
not know yet, and its wording may change. A request FastAPI itself rejects (a missing field, a
wrong type) keeps the framework's list in `detail` and has no code, and neither has one the
sign-in or the origin check turns away in front of the routes (401, 403). A sign-in without an
account is refused by the routes themselves (`sign_in_again`, 400); `/qr` answers it like
every other state, with status 200, `status` `error` and that code.

`vaf/api/whatsapp_answers.py` is the one list (`ANSWERS`), and a refusal is raised with
`refused(status, answer)`. An answer is a string with a code, so it is passed on as it is: an
f-string or `+` makes a plain text of it, which arrives as `failed`. The web interface has one key
per code under `settings.whatsappAnswers` in `web/messages/*.json` and shows them through
`codedText` (`web/lib/apiRefusal.ts`); `tests/test_whatsapp_answers.py` holds the list and the seven
languages equal.

| Where | Codes (values) |
|---|---|
| Linking | `preparing`, `waiting`, `logged_out`, `login_rejected`, `connection_closed` (`status`), `login_in_use`, `link_process_survived`, `account_ended`, `flow_busy`, `login_not_removed`, `login_name_unusable`, `login_copy_failed` (`reason`), `login_folder_failed` (`reason`), `qr_not_drawn`, `link_process_ended` (`status`), `bridge_error` (`reason`), `internal_error` (`reason`) |
| Installing the bridge's packages | `node_missing` (`needed`), `node_too_old` (`needed`, `version`), `npm_missing` (`needed`), `bridge_files_missing`, `packages_failed` (`reason`), `packages_checksum`, `packages_read_only`, `packages_wait_for_end`, `library_mismatch` (`installed`, `needed`) |
| Starting and stopping | `not_startable`, `bridge_stopping`, `start_failed`, `start_failed_ask_admin`, `start_cancelled`, `stop_failed`, `previous_not_ended`, `restart_overran`, `nobody_to_run`, `no_process`, `accounts_not_started` (`accounts`) |
| The window's own calls | `own_number_only`, `unknown_account` (`name`), `agents_own_number`, `lid_not_valid`, `phone_not_valid`, `lid_is_the_number`, `too_many_assigned` (`limit`), `names_not_fetched` (`reason`), `older_not_fetched` (`reason`), `send_failed` (`reason`), `send_unconfirmed`, `send_not_taken`, `message_too_long` (`limit`) |
| Everything else | `composer_off`, `bad_request`, `sign_in_again`, `no_access`, `not_found`, `failed` (`reason`) |

- `accounts_not_started` is an admin's start that left accounts out and started nobody.
  `params.accounts` names each one with its own reason: `[{"name", "detail", "code", "params"}]`.
  When others run, the answer of `/start` and `/restart` is a success with the same list as
  `refused_accounts` (empty when nobody was left out). `message`, `refused` and `not_started` stay.
- `link_process_survived` means the account IS linked. Do not offer to remove the login there.
- `send_unconfirmed` means the message may have arrived; do not offer to simply send it again.
- `reason` is technical and English (the system's words, npm's, the WhatsApp library's).
- The setup window's buttons for each code are in `web/lib/whatsappSetup.ts`: "Reset and get a new
  QR code" alone where the login is gone already, "Try again" first where the login may still be
  good, with the reset as a second button that says it removes the login.

### Best practices

- **Whitelist format:** Use E.164 for all phone numbers (e.g. `+491761234567`). The bridge normalizes JIDs; leading zeros or missing country codes can cause mismatches.
- **user_scope_id and username:** Use the same `user_scope_id` and username as the Web UI for that user. For the local admin, use `local_admin_scope_id` and the configured local admin username so Web, CLI, WhatsApp, and other tools (e.g. `list_contacts`, `get_contact`, `send_whatsapp`) resolve the same identity. Consistent identity avoids "no contacts" or "no Telegram/WhatsApp contact" when the agent runs from the Web UI or from a bridge.
- **Automations and WhatsApp:** Scheduled automations (e.g. Daily calendar check or reminder tasks) run with the **task owner's** `user_scope_id`. When such an automation calls `send_whatsapp` (or other messaging tools), the backend injects that scope so the correct WhatsApp session and identity are used. Use the same `user_scope_id` in whitelist/contacts as in the Web UI so reminders and automation-driven messages go to the right user.
- **Background delivery path:** If `send_whatsapp` is called from a subprocess that does not hold the live bridge state in memory, the request is forwarded to the main bridge over the IPC queue instead of failing immediately. The WhatsApp bridge still has to be running and connected.
- **Credentials:** Do not commit `~/.vaf/users/<username>/whatsapp/` (or the platform data dir equivalent) to version control; it contains the Baileys session.
- **Send-only mode:** Set `inbound_to_agent: false` when you only want the bot to send you content (e.g. reports, voice notes); incoming messages will not trigger the agent.
- **Front Office:** For contacts who can reach your assistant via WhatsApp, add their number in the contact’s **Channels** (type "phone" or "WhatsApp"). Without a WhatsApp channel, messages from that number are rejected.

### Troubleshooting: A number is shown as "Owner" but it is not mine

In the dashboard (Settings → Connections → WhatsApp), a chat carries the **Owner** badge only when the number is a registered main-user number (`whatsapp_config.whitelist`). Remove it in the dashboard's "Your number (main user)" card (or `POST /api/whatsapp/whitelist/remove` with `{"phone_number": "+49…"}`); messages from it then fall back to the contact and reply-window rules. An admin's remove takes every entry with that number; anybody else's takes only their own entry. For a number the caller did not register the answer is the same (`removed`, HTTP 200) whether another account registered it or nobody did, and `whitelist_count` counts only the entries the caller may see, so nobody learns here which numbers are registered. It used to authorise by the first entry with the number and then remove all of them, so an account that had registered the admin's number removed the admin's entry too.

### Troubleshooting: Proactive Send Fails From Automation Or Background Task

**Symptom:** A scheduled automation or other background run tries to call `send_whatsapp`, but the send does not go through.

**How it works now:** Background runs no longer need direct access to the in-memory bridge objects. They hand the send request to the main WhatsApp bridge process through the IPC queue in the platform data directory, and the main bridge returns the delivery result.

**What to check:**

1. **Bridge status:** The main WhatsApp bridge must still be running and connected in Settings → Connections → WhatsApp.
2. **User session:** The target user must have a linked WhatsApp session and, if applicable, the correct whitelist entry or contact mapping.
3. **Result message:** If `send_whatsapp` returns an error, treat it as a real delivery problem. The tool now waits for bridge confirmation instead of assuming success from the caller's process alone.

### Troubleshooting: Reply went to "unknown number" instead of the contact

**Symptom:** The agent sent a voice reply but it appeared in WhatsApp as coming from an unknown number, not the known contact.

**Root cause – fake LID in `lid_to_e164`:** WhatsApp sometimes sends messages with a JID like `491701234567@lid` where the numeric part equals the actual phone digits. This is *not* a real privacy LID (a genuine LID looks like `123456789012345@lid` with completely different digits). If such a fake entry ends up in `whatsapp_config.lid_to_e164`, the sender loop resolves the outbound JID to that fake `@lid` and sends there - WhatsApp has no account under that address, so the message appears from "unknown number".

**Fix (applied automatically in bridge code):**
- The bridge now **rejects** any new `lid_to_e164` entry where the LID digits equal the phone digits (i.e. only genuine LIDs are persisted).
- Both `VOICE_LID_RESOLVE` and `TEXT_LID_RESOLVE` in the sender loop (`whatsapp_bridge._preferred_lid_jid`) take a LID only when its entry is EXACTLY the recipient's number (canonical digits), and skip any entry where `lid_digits == phone_digits`. They used to match by suffix in both directions, so a LID mapped to `+1` caught every send to a number ending in 1.
- If you have stale fake entries in config, remove them manually: open `whatsapp_config.lid_to_e164` in your VAF config and delete entries where the key (before `@lid`) has the same digits as the value (E.164 phone number). Example - **remove**: `"491701234567@lid": "+491701234567"`. **Keep**: `"123456789012345@lid": "+491702345678"` (digits differ → genuine LID).

### Troubleshooting: Strange number or LID – agent replied to someone I didn't add

If the agent wrote to a "number" that is a long digit string and not a real phone number (e.g. `+12345678901234` or similar), it is likely a **WhatsApp LID** (the numeric part of a `…@lid` chat). Unresolved @lid chats are **rejected** unless the sender is matched by resolved E.164 or whitelist/contact, so unknown senders cannot reach the assistant.

**Logs to check:** The files are dated, one per day (`whatsapp_qr_2026-11-05.log`), and live in the VAF log directory: `Platform.data_dir()/logs`, which is `~/.local/share/vaf/logs` on Linux, `~/Library/Application Support/vaf/logs` on macOS and `%LOCALAPPDATA%\vaf\logs` on Windows (`VAF_LOG_DIR` overrides it; the full order is in [Where logs go](../DEBUGGING.md#where-logs-go)). `<date>` below stands for the day's date. See:

- **whatsapp_inbound_<date>.log**: each inbound message: `ACCEPT`, `REJECT from=<jid> reason=<reason> access=<allowed|denied|undecided>` (the reason is `not_paired` or `contact_denied`, with `unresolved @lid` appended when the sender is a LID no number is known for), `SELF_CHAT`, etc. The `REJECT` line is written even with debug logging off, one per sender and throttle window; the rest of the lane needs it on.
- **whatsapp_qr_<date>.log**: QR flow and bridge events. The full reason of a failed package install (`[deps] FAILED ...`) and the warning of `vaf update` are written even with debug logging off; the rest of the lane needs it on.

Search for `from=…@lid` or `unresolved @lid` to confirm rejections. New messages from unknown LIDs are rejected unless you add a manual mapping (see below).

### Troubleshooting: Bot doesn't reply to a contact (e.g. Bob) – REJECT unresolved @lid

If a **known** Front Office contact (e.g. Bob) uses a chat that WhatsApp sends as **@lid** (e.g. `123456789012345@lid`) and the Node never sends `fromE164`, the bridge **rejects** their messages (`REJECT from=123456789012345@lid reason=not_paired ... unresolved @lid` in `whatsapp_inbound_<date>.log`). To allow that contact again, assign the chat to their number: in the dashboard the LID chat carries **Assign number** (an admin's assignment applies to every account, anybody else's to their own chats, see [Who may bind a LID chat](#who-may-bind-a-lid-chat)). An admin can also add the mapping to the shared map by hand:

1. In **whatsapp_inbound_<date>.log** note the rejected JID (e.g. `123456789012345@lid`).
2. In your VAF config (`~/.vaf/config.json` or `%APPDATA%\\vaf\\config.json`), under `whatsapp_config`, add or extend `lid_to_e164` with that JID as key and the contact’s **real E.164 number** (as in Front Office) as value. Example: `"lid_to_e164": { "123456789012345@lid": "+491702345678" }` (use Bob’s actual number from Contacts).
3. Save config and restart the WhatsApp bridge (or wait for the next message). Messages from that LID will then be accepted and the bot will reply. A hand edit of the shared map applies to every account, like an admin's assignment.

The mapping only tells the bridge which number that @lid represents; who is answered is then the ordinary question. That number must be on the whitelist (the owner's own), or belong to a contact set to **allowed**, or WhatsApp Inbound must be on, in which case a sender nobody has decided about is answered and enrolled as a contact like any other.

**Why the bridge can have no number for a LID:** We use whatever the Linked Device API (Baileys) gives us. If WhatsApp never sends that LID→number mapping to the linked device, we have no way to “ask WhatsApp for the number” – there is no such API. That can happen even if the contact is **saved on your phone**: the phone app may show name/number (WhatsApp resolves there), but the multi-device protocol does not always sync that resolution to linked devices. So the dashboard shows an info that the chat has no number from WhatsApp; to allow the agent to reply, assign the chat to its number (or, as an admin, add it to `whatsapp_config.lid_to_e164`). When Baileys does receive the mapping later (e.g. after more traffic), we show the chat as resolved and no config change is needed.

#### Where a LID's number comes from

`wa-bridge.js` keeps one map, LID to number, that only `learnLid` writes. It learns from:

1. **Each incoming message:** the envelope names the sender's other address (`key.remoteJidAlt`), the number in a LID chat and the LID in a number chat. A message this account sent teaches nothing, because there the field can hold the account's own number.
2. **`lid-mapping.update`:** a pair WhatsApp sends of its own accord (a contact the phone syncs, a number shared for a LID), one per event.
3. **The history sync:** the contacts in it, and its pairs. Baileys writes those into its own store and leaves them out of the event, so the store is asked for every LID of the sync that has no number yet, before its messages are filed.
4. **Contacts** (`id`, `phoneNumber`, `lid`), and `contacts-cache.json` from the last run.

The newest answer wins: 1 and 2 replace a pair and make it the newest one, 3 and 4 only fill gaps. When the map has nothing, Baileys' own store is asked (`lidMapping.getPNForLID`), and after that Python looks in the account's LID map (**Assign number**).

**The own number is never a contact's.** A pair that binds somebody else's LID to the linked account's number is refused, from the events, the cache file and Baileys' store alike: with it, every message of that contact would count as a note to self and be dropped. A pair whose LID has the same digits as the number says nothing and is refused too.

`getLidMappings` returns the map plus what Baileys' store knows for the chats in the list, so the dashboard and the inbound path see the same numbers.

### Troubleshooting: Agent sent duplicate messages or reported "I sent Alice a message" in voice

**Symptom:** When a contact (e.g. Alice) sends a voice message, the agent sends 2–3 extra voice messages proactively *to* Alice (via `send_whatsapp(to_phone=...)` tool calls) and then also sends the normal headless reply. The agent's final text reply includes phrases like "I have sent Alice a message via WhatsApp."

**Root cause:** The agent sees the contact's phone number in the front-office contact block and uses the `send_whatsapp` tool to "send the reply" - instead of just writing the reply as plain text (which the headless runner delivers automatically).

**Fix (applied in code):**
1. **Prompt guard:** The front-office input now explicitly states: *"CRITICAL: Do NOT call send_whatsapp - your reply text is automatically delivered to the contact. Just write your reply as plain text."*
2. **Tool guard:** `send_whatsapp` reads `_agent._front_office_mode` in `run()`. While the agent handles a contact's message the tool sends only to the owner's registered number: a `to_phone` naming anyone else returns `[TOOL BLOCKED]` instead of sending, and a send without `to_phone` is the owner back-channel (`main_messenger = whatsapp`, FRONT_OFFICE.md) and goes through. An earlier version blocked the send without `to_phone` instead, which silenced that back-channel once the agent got its own number.
3. **Sanitize filter:** `[TOOL BLOCKED]` is in `_INTERNAL_PHRASES` (`vaf/core/outbound_sanitizer.py` - the shared net the send tools and the headless runner both consume) so it is never delivered to the contact even if the agent quotes the blocked message.

### Troubleshooting: Error message was read aloud as voice ("Sorry, something went wrong: …")

**Symptom:** The agent crashes mid-response; the error handler sends an error text, but it is TTS-synthesized in the contact's language and sent as a voice note.

**Root cause:** The crash happened *before* the normal reply consumed the pending voice reply (the per-chat language flag set when a voice message is received, held in `vaf.core.channel_reply`). So the error-handler's text also gets TTS'd.

**Fix:** The error handler in `headless_runner.py` (`_send_turn_error_reply`) drops the pending voice reply for the affected chat (`_drop_pending_voice_reply`, Telegram's flag too) before it sends, so an error message always goes out as plain text. A contact never receives the error text at all. A failed Front Office turn is answered with a fixed sentence in the contact's language, as text. That holds whether the turn raised, handed the provider's failure back as its text (`[Error] ...`, `[API Error from ...]`, which the bridge used to read aloud after a voice note too) or was stopped by loop protection. The owner's own chat gets a provider's failure as it is and, for a turn that raised, the neutral line the web chat shows; the exception's text goes to VAF's log (`crash_<date>.log`) and to no messenger. The agent does not read a failure back on the contact's next message. See [FRONT_OFFICE.md](../agents/FRONT_OFFICE.md#when-front-office-activates).

### Troubleshooting: Voice reply contained raw JSON (tool_calls)

If a voice or text reply to a contact contained literal JSON (e.g. `{"tool_calls": [{"function": {"name": "memory_save", ...}}]}`) instead of normal speech, the model output had leaked tool-call payloads into the reply. The headless runner now **strips** any such JSON from the text before sending to WhatsApp (and Telegram/Discord), so TTS and chat only receive clean text. Subagent summaries sent to Telegram, Discord, or WhatsApp are sanitized the same way (tool_calls JSON stripped) before delivery. If you still see this, ensure you are on the latest code and that the reply path goes through `headless_runner` (not a custom sender).

### Troubleshooting: Reply to contact A had context meant for contact B

Each WhatsApp chat has a **session** `whatsapp_{username}_{digits}` (e.g. `whatsapp_admin_491701234567` for Alice). Context and history are per session. If the agent replied to Alice with content that clearly referred to another contact (e.g. Bob), possible causes: (1) the same LID was used for two different people (e.g. one contact’s chat not yet resolved to E.164), so both shared one session; (2) two messages processed close together and a reply was associated with the wrong chat. Check **whatsapp_inbound_<date>.log** and **whatsapp_reply_<date>.log** for the order of `ENQUEUED session=…`, `HEADLESS task_source=whatsapp jid=…`, and `REPLY … jid=…` to see which session and JID each reply used. Ensure each contact has a distinct phone/JID in Front Office so they get distinct sessions.

---

## Voice Message Support

WhatsApp uses the same speech lanes as Telegram, through the shared speech client
(`vaf/core/speech_client.py`): the speech providers set in Settings first, and on the Full
profile the local containers behind them (`speech_stt_docker_url`, default port 5003;
`speech_tts_docker_url`, default port 5002). A Lean installation has no containers, so
there a provider error means no transcript or no voice note. Voice flows are bidirectional.

### Incoming Voice Messages

When a user sends a voice message:

1. **Node (Baileys)**: Detects `audioMessage`, downloads content from `msg.message.audioMessage` via `downloadContentFromMessage` (PTT → .ogg, else .opus), writes to a temp file (e.g. `os.tmpdir()/vaf_wa_voice_*.ogg`), logs the download (`voice downloaded: <path> (<bytes> bytes)`), and emits a JSON line: `{ "type": "message", "body": "<voice>", "voice_path": "/path/to/file.ogg", "from": "<jid>", ... }`.
2. **Python**: `_read_user_process()` receives the line; when `voice_path` is set and `body === "<voice>"`, it calls `_transcribe_voice_file(voice_path)`.
3. **Transcription**: The file goes through the shared speech client (`vaf/core/speech_client.py`): the provider set in Settings first, the Whisper container only on the Full profile (`/asr`, or `/transcribe` on 404), with the MIME type from its extension (audio/ogg or audio/opus). It returns the text and the detected language.
4. **Enqueue**: The transcribed text (or `<media:audio>` on failure) is enqueued as the user message. The detected language is stored in the pending voice reply table (`channel_reply.expect_voice_reply`, key `"<username>|<jid>"`) so the agent reply can be sent as voice (TTS) in the same language.

### Transcription Flow (Python)

Implemented in `vaf/api/whatsapp_bridge.py` as `_transcribe_voice_file(voice_path)`:

```python
# Excerpt: the known-bad check, the logging and the file cleanup are left out.
def _transcribe_voice_file(voice_path: str) -> tuple[Optional[str], Optional[str]]:
    ext = Path(voice_path).suffix.lower()
    mime = "audio/opus" if ext == ".opus" else "audio/ogg"
    from vaf.core import speech_client
    text, language = speech_client.transcribe(voice_path, mime=mime, filename=f"voice{ext or '.ogg'}")
    if not text:
        return None, None
    return text, language or "en"
```

### Outgoing Voice (Auto-Reply)

When the agent sends a reply and the user had previously sent a voice message, the bridge takes the pending voice reply for that chat (`channel_reply.take_voice_reply`). If a language is present:

1. **TTS**: `_synthesize_voice_for_reply(text, lang)` calls `speech_client.synthesize(text, lang, want_format="ogg")`: the text-to-speech provider set in Settings first, the TTS container (`/synthesize`) only on the Full profile. The OGG (or WAV) bytes go to a temp file; the file size is logged on success, the reason on failure.
2. **Queue**: The reply is put on `_outgoing_queue` as `(username, chat_jid, text, voice_path, None, None)` (no req_id for this path).
3. **Sender**: `_sender_loop()` sends a JSON command to Node: `{ "cmd": "send_voice", "to": "<jid>", "path": "<absolute path>" }`.
4. **Node**: Reads the file, calls `sendMessage(to, { audio: buf, mimetype: "audio/ogg; codecs=opus", ptt: true })` (`ptt` marks a voice note and is set for an `.ogg` only; Baileys reads it from the message content, never from the send options), and emits `send_result` with success/failure.

### Outgoing Voice (Tool)

When the agent calls `send_whatsapp(message="...", voice_lang="de")` (in `vaf/tools/send_whatsapp.py`):

1. **TTS**: The tool calls its own `_synthesize_voice(text, lang)`, which goes through the same `speech_client.synthesize` lane.
2. **Confirmation**: The tool calls `whatsapp_send.send_with_confirmation(..., voice_path=path, timeout=45)` so that the bridge can wait for Node’s `send_result` (req_id) and return a clear success or error message to the agent.

### Language Detection

The speech-to-text lane (the provider, or Whisper on the Full profile) returns the detected language. VAF uses it to:

- Route the auto-reply to the correct TTS voice
- Maintain conversation language consistency
- Support multilingual voice conversations

---

## Message Handling

### Incoming Messages

1. **Node** emits a JSON line: `{ "type": "message", "from": "<jid>", "body": "...", "voice_path": "<path or omit>", "fromE164": "+49...", "selfChat": false, ... }`.
2. **Python** (`_dispatch_bridge_event`): Drops `selfChat` messages first (the linked account is the agent), then anything that is not a person (`status@broadcast`, `@newsletter`, `@broadcast`, groups; the Node already filters these, Python once more) before the ingress decision, so such posts never become `REJECT` lines. Then resolves the sender against the registered main-user number (`explicit_pair`) and their own record in the contact book (`contact_allowed` / `contact_denied`), and asks `channel_ingress_policy.evaluate_ingress`, which admits everybody else exactly while Inbound is on (`front_office_open`). An unresolved `@lid` is refused before the policy is asked: no number, so nothing can match and nothing is enrolled. A rejected sender gets one `REJECT` line in `whatsapp_inbound_<date>.log` (written with debug logging off too, one per sender and throttle window) and no security event; the message is stored for the owner like an accepted one (same chat key, name and message id), and nothing runs on it.
3. **Voice**: If `voice_path` is set and `body === "<voice>"`, Python transcribes the file and replaces `body` with the transcript (or `<media:audio>` on failure); stores language in the pending voice reply table (`vaf.core.channel_reply`) for TTS reply.

#### LID (Linked ID)

WhatsApp uses **LID** (Linked ID) for some chat identifiers; JIDs may end with `@lid` instead of `@s.whatsapp.net`. LID identifies regular 1:1 contacts as well as the linked account's own chat. To avoid accepting messages from senders that match nothing:

- **Node (wa-bridge.js)**: For any `@lid` JID, the bridge does *not* assume self-chat. It resolves the LID to E.164 (own LID, learned pairs, Baileys' `lidMapping`) and only sets `selfChat: true` when the resolved number is the linked account's own number. For `@s.whatsapp.net` chats, self-chat is the numeric part of the JID equalling the linked account's JID.
- **Python**: Drops on the Node-emitted `selfChat` flag only (never on `@lid` alone). For everyone else the resolved `fromE164` (or a binding in the account's LID map, `whatsapp_lid_map`) is what gets matched against the registered number and the contact book; an unresolved `@lid` matches nothing and is refused as `not_paired` before the policy is asked (it is not a denial: nobody decided anything about a sender the bridge cannot name).
- **Which JID is a number:** only `@s.whatsapp.net`, `@c.us` and `@hosted`, with 7 to 15 ASCII digits (`contacts_store.whatsapp_jid_digits`). It is a list of what is allowed: the digits of a LID, of a hosted LID (`@hosted.lid`, treated as `<digits>@lid`), of a bot (`@bot`), a group or any address WhatsApp adds later are never read as a phone number. Messages from `@bot` are dropped like broadcasts.

#### One chat, two addresses

WhatsApp can address the same person by number today and by LID tomorrow. One function, `_store_key` in `whatsapp_bridge.py`, decides the key a chat has in the message store and in `owner_control_by_scope`: the number the Node resolved for this event, else the account's LID map, else the JID's own digits, and only when all of them are silent the LID. The inbound rows, the replies typed on the phone, the agent's own sends and the downloaded history all ask it. Rows written under a bare LID before its number was known stay where they are; `channel_message_store.get_chat_messages` reads the rows of the number and of all its LIDs (`contacts_store.whatsapp_chat_keys`) whichever of them is asked for, and shows a message stored under both keys once. The inbox can still list such an old LID row as a chat of its own.
4. **Activity**: Appends to `chat_activity` (for dashboard) and to the per-user message store (`direction="in"`).
5. **Enqueue**: Task is added with `session_id = whatsapp_{username}_{digits}`, `input_text = body`, and metadata: `from_contact` (set for every sender except the registered main-user number), `ingress_reason` (`explicit_pair` / `contact_allowed` / `front_office_open`), `whatsapp_chat_jid`, `voice_lang`, `user_scope_id`, `username`. When `inbound_to_agent` is `false`, this enqueue is skipped, and the Front Office enrolment is skipped with it (`messaging_connections.front_office_open`): a channel that hands nothing to the agent answers nobody, so nobody is admitted there and no `contact_access_changed` event is written. The message is still stored and still logged as accepted, and the older linking lane still records the sender in the contact book with `source` `whatsapp`.

### Outgoing Queue and Node Commands

Outgoing items are tuples: `(username, chat_jid, text, voice_path, req_id, document_path)`. The sender loop in `whatsapp_bridge.py`:

- If `voice_path` is set: sends `{ "cmd": "send_voice", "to": chat_jid, "path": "<abs path>", "req_id": "<uuid>" }` to Node stdin.
- Else if `document_path` is set: sends `{ "cmd": "send_document", "to": chat_jid, "path": "<path>", "caption": "<text>", "req_id": "..." }`. A text of more than 1024 characters is not cut: it goes out first as text (`send`, in chunks), and the document follows without a caption. `req_id` and with it the confirmation belong to the document, as they belong to the last chunk of a long text. The path is VAF's private copy, `whatsapp_bridge_ipc/files/<random>/<original name>` in the data directory, made by `send_with_confirmation` on both lanes and removed when the send has its result. After "No delivery confirmation", or a send that ended without a result, it stays, because the bridge may still read it, and is removed after an hour (at the next document or the next start of the bridge). All copies together may take 500 MiB (`whatsapp_send.COPIES_LIMIT`), one total for the installation because the folder has no owner; a document that would go over it is not sent, and the answer says to try again in an hour. A document may have up to 100 MiB (`Channel.file_limit` in `vaf/core/channels.py`); a larger one is refused. Through the main messenger (`send_to_user`, an automation's result) the text goes out without it: the person reads on WhatsApp which file did not come and why, `send_to_user` says so in its answer, an automation in its notification, and the backend log has a line while debug logging is on (`debug_logs_enabled`). After "No delivery confirmation" only the caller is told, because the document may have arrived.
- Else: chunks text and sends one or more `{ "cmd": "send", "to": chat_jid, "text": "<chunk>" }`; only the last chunk includes `req_id` for delivery confirmation.

Node responds with `{ "type": "send_result", "req_id": "...", "success": true|false, "error": "..." }`; `error` names no folder. A document WhatsApp did not answer for within the Node's 30 seconds carries `"unconfirmed": true` as well and is answered as "No delivery confirmation", because it may still arrive. Python delivers this to the waiting caller (e.g. the `send_whatsapp` tool) via a per-request queue.

Every sender goes through one entry, `vaf.core.whatsapp_send.send_with_confirmation`, which lives in the engine, not in the bridge. In the bridge's process the bridge's own sender (registered when `vaf.api.whatsapp_bridge` is imported) looks for the account's live Node, and only with one asks the reply rule and queues the message for it; without one the send takes the file lane like any other process. A process without the bridge (`vaf workflow`, `vaf automation start`, the terminal app) reads `whatsapp_bridge_ipc/bridge_state.json` and, while it says running, writes its send as a request file into `whatsapp_bridge_ipc/requests/` and waits for the result file. The state names the running processes (`usernames`) and the accounts they were started for (`scopes`, absent from an older bridge); with several running, a send is refused at once when neither its name nor its account is among them, and otherwise the bridge picks the process by the account. The request carries `allow_contact_send`, and the sender loop asks the reply rule (`_is_reply_allowed`) for every request file whose value is not exactly `true`, where the Node's LID map and the running accounts are known; a refusal is answered with the same sentence the in-process lane gives, and nothing reaches the Node. A request file without the key, written by an older version that asked the rule itself, is not checked again. On the file lane the answers therefore come in another order than in the bridge's process: with no bridge running the sender hears "WhatsApp bridge is not running" before any rule is asked, and a refusal comes from the running bridge once its sender loop picked the request up, which it does when its own queue has been idle for a second. An update window is closed by the state file: the bridge writes `"reply_rule": true` (`whatsapp_send.STATE_REPLY_RULE`) into `bridge_state.json` with every state it writes, while versions before it wrote only `running`, `usernames` and `updated_at`, and their sender loop sends a request file without asking the rule. While the key is missing (anything but JSON `true` counts as missing), a send whose `allow_contact_send` is not true is refused before any request file is written, with the sentence `whatsapp_send.SERVER_WITHOUT_REPLY_RULE`, which asks to restart VAF's server. Such a send is `send_whatsapp` without `to_phone`, or anything delivered to the main messenger, so a `vaf workflow` or `vaf automation start` of the new version next to a server that still runs the old one sends nothing unchecked. This matters beyond the account's own endpoints: without `to_phone` the recipient is `get_whatsapp_chat_jid`, and until v0.1.0a28 the bridge stored every accepted sender as the saved chat, so on an install from before then the store can still hold a contact's JID. `get_whatsapp_chat_jid` returns a saved chat only while it is one of the account's registered numbers and resets anything else before a send; the reply rule asks the same question once more where the message leaves. A send with `to_phone`, and the dashboard's own send, are not refused: the rule is skipped for them by design on every lane, and an older server sends them as before. On the file lane the answers come in this order: the bridge is not running, then the account's process is not running, then this refusal, then the request file and the sender loop's rule. A state file left at `running: true` by an older server that ended without writing its last state keeps the old shape until WhatsApp is started again; a send without `to_phone` then gets the restart sentence, and nothing is sent. A sender that stops waiting (15 seconds for a text, 45 for a file or a voice message) takes its request back through the same claim the bridge uses (`whatsapp_send.withdraw_request`): while no bridge had claimed it, it is removed and the sender hears "VAF's WhatsApp connection did not take it in time, so it was not sent"; once a bridge has it, the sender hears "No delivery confirmation", because it may be on its way. In the bridge's own process a message still waiting on the queue is withdrawn the same way. `send_whatsapp` posts "Message sent via WhatsApp" only for a sent message, "WhatsApp did not confirm this message" for one with no answer, and nothing for one that did not go out (the agent reads why). A recipient saved as `<n>@hosted.lid` is handed to the Node as `<n>@lid` (`_sender_loop`), because Baileys would address its digits as a phone number. A request whose sender ended before it could do that is removed without being sent once it is older than 45 seconds (`request_expired`, by the time in the file's name; one from the future by more than that, after the clock was set back, or without a time counts as too old). So no old note goes out when WhatsApp starts again, and none to a number that is no longer the account's. Named boundary, a downgrade: a version before this one sends whatever lies in the folder. The state file names the process that wrote it (`pid`, `host`); when that process has ended on this machine, the state counts as not running, since VAF's tray ends its process without a last word. The sender loop claims each request file with an exclusive create of `<name>.json.claim` beside it before it reads it (not a rename, which is no mutex on Windows), and unlinks the request before it drops the marker, so one request is sent once however many loops run; a loop whose run has ended claims nothing, and one whose run ended just as it claimed drops the marker and leaves the request for the next run. A request that cannot be read after the claim (on Windows another process may hold it) stays for the next pass. Named boundaries: a consumer that dies between the claim and the unlink leaves the marker and the request is never sent, and its sender's wait answers "No delivery confirmation", which is true, since nobody knows whether it left; a request whose unlink Windows refused after it was read keeps its marker, so it is never sent twice. A result file is written only directly in `whatsapp_bridge_ipc/results/`: a request that names another path is sent all the same, but no result is written and its sender hears "No delivery confirmation".

A text for the person themselves (`send_to_user`, a reminder, an automation's result) takes the same entry and counts as sent only when the Node confirmed it (`messaging_connections._via_whatsapp`). Without a running process, while WhatsApp is not connected, or without an answer within 15 seconds it counts as not sent, and the caller posts a notification in the web UI instead. A text the bridge had already taken can still arrive after that time and is then read twice; `send_to_user` tells the agent that nobody confirmed it and not to send it again unasked. One nobody had taken is withdrawn and never arrives. The reply to an incoming message is queued, not confirmed; it is refused at once while no process of the account runs (`_enqueue_reply`).

### Outbound Item and Node Command Reference

| Python outbound tuple | Node command | Description |
|------------------------|--------------|-------------|
| (username, chat_jid, text, None, req_id, None) | `send` | Text message; req_id on last chunk only |
| (username, chat_jid, text, voice_path, req_id, None) | `send_voice` | Voice message; Node reads file, sends an `.ogg` as a voice note (`ptt: true`), anything else as an audio file |
| (username, chat_jid, caption, None, req_id, document_path) | `send_document` | Document with optional caption |
| (getChats from API) | `getChats` | Node responds with `type: "chats", chats: [...]` |
| (get_avatar from the dashboard) | `getAvatar` (`jid`, `req_id`) | Baileys `profilePictureUrl(jid, "preview")`, downloaded by the Node; answers `type: "avatar"` with `found` and, when found, `mime` + `b64`. A hidden picture (privacy setting, 401/404) is `found: false`, not an error. Python caches the bytes and the "none" answer for 24 h under `users/<username>/whatsapp_avatars/` and runs one query at a time. `GET /api/whatsapp/avatar` serves a picture only as a raster type from `vaf/core/safe_media.py` (canonical type, `nosniff`); anything else, SVG or a joined type, is a 404 |
| (get_contact_names from the dashboard) | `getContacts` | Node responds with `type: "contacts", contacts: [{jid, e164, name, source}]`: every named number in its contact store (`source` = addressbook / business / push). Python names the chats it lists from the message store with it and feeds the contact book (`sync_channel_contacts`), so names reach both even while the Node's own chat list is empty (it is, after a restart without a sync) |
| (resync_contacts from the dashboard) | `resyncContacts` (`req_id`) | Forgets the local version of the app-state contact collection (`critical_unblock_low`) and calls Baileys `resyncAppState` on it (through the socket's own key store, which is a cache over the files). Measured live: that collection's records carry only timestamps, no names, so this step alone yields nothing; the names arrive inside history batches. Python therefore follows up with one on-demand history request (`fetchHistory`, count 1) per stored chat, one per second, at most 120: WhatsApp answers each with that conversation, name included, and the Node folds `messaging-history.set` `contacts` and `chats` into its stores. Answers `type: "resync_contacts_result"` |
| (fetch_older_messages from the dashboard) | `fetchHistory` (`jid`, `count`, `oldestId`, `oldestFromMe`, `oldestTs`, `req_id`) | Baileys `fetchMessageHistory(count, oldestKey, oldestTsMs)`: asks the phone for `count` messages older than the oldest one in the store, under the number or a LID of the chat; it is asked for under the address it was sent under where VAF knows it (an inbound message, or one filed under a LID), else under the one a send goes to now. Node answers `type: "fetch_history_result"` (did the request leave); the messages arrive later as a `messaging-history.set` of type ON_DEMAND and reach the store through the ordinary `history_messages` path. Python waits until the chat's row count grows (or 20 s) |

### Agent Tools

| Tool | Purpose | When to use |
|------|---------|-------------|
| `inbox` | Every conversation across every channel (`channel="whatsapp"` narrows it): chat_id, name, last activity, unread, who waits | User asks to list or show WhatsApp conversations or who is waiting |
| `find_whatsapp_messages` | Search messages by query (body, chat name, sender); optional `chat_id` | User asks "find messages from X" or "what did X say in WhatsApp" |
| `read_whatsapp_chat` | Read messages from a chat (`chat_id`, `limit`) | Read full thread; use chat_id from inbox or find |
| `send_whatsapp` | Send text, voice (`voice_lang`), or document (`file_path`) | User asks to send something via WhatsApp; use contact’s preferred_language for voice_lang when sending to a contact |
| `whatsapp_call` | Placeholder (not implemented) | Do not use; voice/video calls are not supported. Use `send_whatsapp` for text or `send_whatsapp(voice_lang="...")` for voice messages. |

**Best practice:** For all WhatsApp communication (text, voice, documents), use `send_whatsapp`. The `whatsapp_call` tool is intentionally unimplemented and returns a message directing the agent to use `send_whatsapp` instead.

---

## Dashboard

The WhatsApp dashboard is available under **Settings → Connections → WhatsApp** (or the Dashboard tab). Implemented in `web/components/connections/WhatsAppDashboard.tsx`; data is provided by `GET /api/whatsapp/dashboard`.

The window is laid out like the mail client: the chat list on the left (name, newest message as preview from the message store, time, badge), the active conversation in the middle as bubbles with day separators and an in-chat search, and a gear in the header that opens the settings overlay. Every string comes from `settings.whatsappDashboard` in the message catalogues.

- **Names and pictures, as WhatsApp Web shows them**: the Node keeps a contact store from `contacts.upsert` (the phone's address-book names from the history sync and app-state `contactAction`, verified business names) and `contacts.update` / `msg.pushName` (the name a person set for themselves), keyed by JID with LID and phone JID pointing at one entry; the chat list resolves names through it, and every accepted inbound message is stored with that name (`chat_name`). The store (names, LID pairs and the chat list itself) is written to `contacts-cache.json` beside the credentials (2 s after the last change) and loaded on start, because WhatsApp sends the chat list with its names only with the first full sync after linking; a bridge that never saw that sync asks for it again with **Reload names from the phone** in the settings (`POST /api/whatsapp/contacts/resync`, the `resyncContacts` command). A chat with no name anywhere still shows the number, an unresolved LID "Unknown chat". Pictures come from `GET /api/whatsapp/avatar?chat_id=...` (see `getAvatar` in the command table); a person who hides their picture gets the initials.
- **Contact book**: every chat-list update (throttled to once a minute per user) and every accepted inbound message with a name is folded into the contact book: a named direct chat with a phone number is matched by number and linked, or created with its WhatsApp name; groups, newsletters and number-only chats are not; no decision about the person is ever written. Rules and the `links.whatsapp` field in [CONNECTIONS.md](CONNECTIONS.md#channel-links-whatsapp-today).
- **Jump from the contact book**: the Contacts window's **Open WhatsApp chat** action and the **Open in chat** link under a WhatsApp message in a contact's timeline close the Contacts window and open this dashboard on that chat (`initialChatId`, the contact's store key from `GET /api/contacts/{id}/overview` `endpoints.whatsapp[0]`, which equals the dashboard's `chat_id`). When the dashboard's chat list holds no chat under that id (a contact with a number but no stored messages), it selects its first chat and the conversation header says "No chat is stored here for this contact" (`jumpChatNotFound`); the note clears on the next chat selection. `SettingsModal` keeps the pending jump and clears it once both channel dashboards are closed. Telegram works the same way through its own dashboard.
- **Header**: the linked account (`linked_phone` from `GET /api/whatsapp/status`) with the connection dot, a filter over the chat list, Refresh (re-syncs the chat list when connected, starts this account's own process when it is switched on but not running; a refusal of either shows in the banner over the conversation, which is there with or without a selected chat, until the next Refresh), the gear, Close.
- **Chat badges**: **Owner** = registered main-user number (full chat), **Contact** = a person the agent answers here (one you allowed, or anybody while Inbound is on), **Assign number** = a `@lid` chat WhatsApp has not resolved to a number yet (the conversation header offers an input that calls `POST /api/whatsapp/lid-assign`; an admin's assignment applies to every account, anybody else's to their own chats only, see [Who may bind a LID chat](#who-may-bind-a-lid-chat)), **Read-only** = everything else, a person you blocked included (session `type` values `owner` / `contact` / `unknown` plus `needs_assign` in `GET /api/whatsapp/dashboard`). The badge is the lane's own answer: the route asks `vaf/core/inbox.chat_mode`, the same rule the bridge applies, instead of deriving a mode of its own. It used to hand-roll one, which is how a chat could carry a "Conversation, Front Office" badge while the bridge refused it.
- **Conversation**: the messages of the chat come from the per-user **message store** (`GET /api/whatsapp/chat-messages?chat_id=...`, oldest first; "in" = the other side, "out" = what left the agent's number), not from the agent session: a chat that arrived through the history sync has a full conversation in the store and no session until the agent itself answers there. The Memory Learning counter reads the session (`whatsapp_<user>_<digits>`) and travels only for the owner's own registered number while inbound messages reach the agent: a contact chat the agent answers learns too, into its own memory namespace, but its visible surface is the chat node on the Memory page rather than this counter; a read-only or manually written chat learns nowhere and shows none. **Load older messages** in the conversation header (`POST /api/whatsapp/chat-messages/older`, body `chat_id`, `count`) asks the phone for up to 50 messages older than the oldest stored one (`channel_message_store.oldest_message` is the cursor) and reloads the pane once they landed; WhatsApp hands over only what the phone still has, so "nothing older arrived" is a normal answer.
- **Unread, waits for you, done**: every row carries the inbox's state under its preview (the red unread pill, the amber **Waits for you** chip, **Agent answered**, **Done**), the list header's right side becomes an **N waiting for you** button that jumps to the next waiting chat, and opening a chat marks it read on every surface (see [INBOX.md](INBOX.md)).
- **Conversation header**: name, badge, number and a one-line explanation of what the agent does with this chat; **Add as contact** on any chat the book does not know yet creates the record and nothing more (`POST /api/contacts`): adding somebody is not the same as handing them a pass that outlives the Inbound switch. When the number is in the contact book, the header says so and shows the **Let the agent reply** switch, which is on exactly while the agent answers this person on WhatsApp: because you allowed them, or because nobody decided and Inbound is open here. Switching it on asks once whether the agent may talk to this person in Front Office mode; switching it off asks nothing and writes a refusal, which holds when Inbound opens again (`PATCH /api/contacts/{id}` with `assistant_access`; the dashboard payload carries `contact_id`, `contact_name`, `contact_access` and the folded `assistant_answers` / `assistant_reason` per chat). The reason rides along as the switch's title, because this header is a strip; the full sentence is in the contact book. **Load older messages** is a pill at the top of the message list, where scrolling up lands, not a header button. The search over chats and contacts sits at the top of the chat list; the search field in the conversation header searches inside the open chat. Where the agent answers, the footer names the mode (full agent, Front Office) and, for the owner's chat, the message count until the next Memory Learning; where the person writes themselves, the compose box takes the footer's place.
- **Compose box and Composer** (where the agent does NOT answer: a read-only chat, or every chat while `inbound_to_agent` is off; owner and contact chats are the agent's, and an unassigned `@lid` has no address): under the conversation a text field with **Send** (Enter sends, Shift+Enter breaks the line; the field grows with what you type to three lines and scrolls beyond that without a visible bar, the Composer's instruction field likewise) sends your own words from the agent's number, `POST /api/whatsapp/send` (`chat_id`, `text`); the bridge's sender loop stores the row and the pane reloads. The message is stored under `OWNER_SENDER`, so it is not the agent writing: the person's answer stays a read-only message for you, and writing by hand grants nobody anything. To the right of the conversation the **Composer** drafts into that text field, the same assistant as the mail window's on the shared lane (`vaf/core/composer.py` with the `CHAT` profile, `vaf/core/composer_lane.py`; design and containment in [EMAIL_CLIENT.md](EMAIL_CLIENT.md#mail-composer)): say what the reply should say or what to pay attention to, **Write a draft** reads the stored chat (newest inbound message first, your side labelled so the model matches how this number writes, memory keyed on your instruction, plus what the agent learned in this chat if it ever answered here), **Rewrite my text** works on what you typed and reads no chat messages (it still knows what the agent learned in this chat), follow-ups refine the last draft, **Stop**, **Undo**, and a result line that says how much of the chat was read and whether it had a sample of your tone (`POST /api/whatsapp/composer`, SSE frames identical to the mail route: `meta`, optional `notice`, cumulative text, `error` or `end`). One model call, no tools, nothing sent: you press Send. The panel is offered while `mail_composer_enabled` is on (`composer_enabled` in the dashboard payload); on a phone it stacks under the conversation. Switching chats keeps each chat's box and Composer exchange in the window's memory (a state swap, no request) and brings them back when you return; a draft or a send still running for the chat you left is bound to that chat, so its outcome lands in that chat's stash rather than in the one on screen; closing the window drops them all.
- **Settings (gear)**: *Agent number* with connection state, Restart WhatsApp (an admin restarts every account's process and is told which accounts it could not start because their previous process has not ended, a notice that goes away by itself once a dashboard load after the restart shows those accounts running again (a load that failed keeps it), the window re-checking every minute while it stands (`running_by_account` in the dashboard payload, an admin's only); anybody else restarts their own, see [Who starts and stops what](#who-starts-and-stops-what)) and Re-link; *Your number (main user)* to register or remove the number you chat from (`POST /api/whatsapp/whitelist/add` / `remove`; the linked account's own number is refused with HTTP 400). An admin also sees a user name field and can register the number for another account by its user name: the exact name is looked up, and a name that matches no active account, or matches two accounts only by letter case, is refused ("There is no active account with the user name ..."). Losing admin rights while such an entry is typed clears it, so it is never registered as your own number. Nobody else sees that field (`may_register_for_others` in the dashboard payload), and a request from another account that names somebody else, by name or by scope, is refused with HTTP 403; *Who else can write to your agent* listing the Front Office contacts with a link to the contacts dashboard; *Reply window* (`reply_window_hours`, saved through `PATCH /api/config`) with the `inbound_to_agent` switch; *Activity* (messages per 4-hour interval, 7 days) and, for an admin, the log path (`log_path` in the dashboard payload is null for everybody else: it is an absolute path on the host, of a log every account's link and process writes into). `linked`, `configured` and `linked_phone` are the caller's own login, never another account's named in a visible whitelist entry.
- **Connection status**: Indicator next to "Chats": green = WhatsApp connected, amber = this account's WhatsApp running but not connected, grey = this account's WhatsApp is not started. Status is determined by ping/pong with the account's own Node process.
- **Chat list**: Built from (1) Node’s chat list (Baileys), (2) `chat_activity` (incoming/outgoing activity), (3) the contacts you allowed that have a WhatsApp channel, so those chats appear even before Baileys has synced them, and (4) the per-user message store, the persistent inbox: every chat it holds is a row. **Deduplication:** Each contact is shown once; the same person as E.164 and as @lid is merged into one row when LID→E.164 is known (the account's LID map or the Node). Phone numbers are normalized to a single leading `+` to avoid duplicate entries (e.g. `++49...`). The **message count** shown per chat is the **store's count** (the number the inbox and the agent's `inbox` tool show), and each row carries the person's own state from the same overview the inbox reads: `unread`, `waits`, `waits_reason`, `answered_by_agent`, `done`, `last_preview`, `preview_from` (see [INBOX.md](INBOX.md)). The badge is `inbox.chat_mode` over the same rows (the lane's own answer), and `reply_window_until` is `inbox.reply_window_until` over them; the dashboard asks the bridge for the chat list and the names only, never for a rule. **Contact names** are resolved from the contact list; matching uses canonical phone form (0-prefix German numbers, e.g. `0152...`, are treated as `+49...`) so names appear even if the contact was stored as `0152...` and the session uses `+49152...`.
- **Refresh**: Re-fetches chat list and pings the bridge.
- **Reconnection**: VAF reconnects each account whose connection stays down, every two minutes and at most three times in a row; a connection you stopped stays stopped (see [Who starts and stops what](#who-starts-and-stops-what)). You can also use "Restart WhatsApp" (your own connection, or every account's for an admin) or switch WhatsApp off and on again in Settings → Connections.

Sessions (chats) in the dashboard are keyed by E.164-style `chat_id` (e.g. `+491761234567`). The main Web UI chat list excludes channel sessions (IDs starting with `whatsapp_`, `telegram_`, `discord_`) so that WhatsApp conversations appear only in the WhatsApp dashboard.

---

## Docker Requirements

For voice message support (STT and TTS) with the local speech lane, the same containers as
for Telegram are used (`vaf repair` starts them on the Full installation profile; the Lean
profile has none and uses the speech providers set in Settings):

```bash
vaf repair
```

Required on the Full profile for the local speech lane (a Lean installation runs neither):

- **vaf-stt** (port 5003) – Whisper STT for transcription of incoming voice messages
- **vaf-tts** (port 5002) – Piper TTS for voice synthesis (auto-reply and `send_whatsapp(voice_lang="...")`)

Config keys: `speech_stt_docker_url` (default `http://localhost:5003`), `speech_tts_docker_url` (default `http://localhost:5002`). See [SPEECH_FEATURES.md](../web-ui/SPEECH_FEATURES.md) for details.

### Verify Services

```bash
# Check STT
curl -X POST "http://localhost:5003/asr?encode=true&output=json" \
  -F "audio_file=@test.ogg"

# Check TTS with OGG output
curl -X POST http://localhost:5002/synthesize \
  -H "Content-Type: application/json" \
  -d '{"text": "Test", "language": "de", "format": "ogg"}' \
  -o test.ogg
```

---

## Troubleshooting

### Running, not connected to WhatsApp (amber status)

The dashboard shows **running · not connected to WhatsApp** when the account's Node process is alive but the Baileys socket has not reached `connection=open`. The Python bridge sends a **ping** to Node; Node replies with **pong** and `connected: true` only when `connectionState === "open"`. So amber means either the socket never opened or it closed.

**Common causes:**

| Cause | What you see in `whatsapp_qr_<date>.log` | Action |
|-------|----------------------------------------|--------|
| Still connecting | `connection=connecting` or no `connection=open` yet | Wait 10–30 s and click Refresh. |
| **Bad MAC / session keys** | `Failed to decrypt message with any known session` and `Session error: Error: Bad MAC` | **Reset & get new QR code**, scan again. Stored Signal/session keys are invalid or out of sync; only a fresh link fixes it. |
| Session invalid | `connection=close status=401` or `device_removed` | **Reset & get new QR code**, scan again. |
| Restart required | `connection=close status=515` or `516` | Baileys auto-reconnects; wait 20–30 s or use **Restart WhatsApp**. |
| Logged out | `connection=close` with loggedOut | Reset and scan a new QR code. |
| Network/firewall | Repeated `connection=close` or timeout | Test [web.whatsapp.com](https://web.whatsapp.com) on the same PC; disable VPN; avoid VPS if WhatsApp blocks the IP. |

**Best practice:** When the status stays amber, open `whatsapp_qr_<date>.log`. Search for `connection.update: connection=close` (for status codes) or for **`Bad MAC`** / **`Failed to decrypt`** – in that case the session keys are broken; reset and scan a new QR code. The **status code** (e.g. 401, 515, 516) tells you whether to Reset (401, device_removed, loggedOut) or wait/restart (515/516). VAF reconnects each account whose connection stays down (at most three times in a row, and `whatsapp_qr_<date>.log` says why a try failed); if reconnection still fails, use **Restart WhatsApp** in the dashboard or switch WhatsApp off and on again in Settings → Connections.

### Bridge Not Responding / No Reply

1. **Check your WhatsApp is switched on:** the toggle in Settings → Connections is your own switch (the local admin's is `whatsapp_config.enabled`, every other account's an entry under `connection_enabled_by_scope`).
2. **Ensure your process is running:** the WhatsApp window's dot is amber or green; after a VAF restart every account that is linked and switched on starts automatically.
3. **Verify sender is whitelisted:** Your phone number (E.164) must be in the config whitelist, or belong to a contact the agent may answer for (set to **allowed**, or, while Inbound is on for WhatsApp, a record nobody has decided about; a contact set to **blocked** is never answered, Inbound on or off), and that contact must have the WhatsApp number in Channels. Check `whatsapp_inbound_<date>.log` for `ACCEPT` vs a `REJECT` line, whose `reason=` says which rule refused them and whose `access=` says what your book holds about them.
4. **Human takeover:** If somebody recently answered in that contact chat from the agent's phone itself, the agent intentionally does not reply for 10 minutes. Check `whatsapp_inbound_<date>.log` or `whatsapp_qr_<date>.log` for `owner_control: skip reply (owner has control, 10 min not elapsed)`. After 10 minutes without you sending another message, the next contact message will be answered by the agent again.
5. **Diagnose in `whatsapp_qr_<date>.log`:** Python logs each received event as `[Python] got type='message'` (or `chats`, `connected`, etc.). If Node logs `emitting message to Python` but you never see `[Python] got type='message'`, the read loop may have failed (e.g. encoding). The bridge uses UTF-8 for Node stdout/stderr; restart the **full VAF application** and try again. Look for `[Python] JSON decode error` or `[Python] FATAL read loop` if the loop crashed.

### Diagnostic logs (`whatsapp_qr_<date>.log`)

Both Node stderr and Python bridge logs are written here. Use it to verify that messages reach Python and how they are handled.

| Source | Log line | Meaning |
|--------|----------|---------|
| Node | `emitting message to Python from=<jid>` | Node sent a message event to stdout. |
| Node | `message resolve error: ...` / `message emit failed: ...` | LID resolution or stdout write failed; message may still be sent. |
| Python | `[Python] got type='message'` (or `chats`, `connected`, `connection_closed`) | Python received and parsed this event type from Node stdout. |
| Python | `[inbound] MESSAGE from=<jid>` | Incoming message is being processed. |
| Python | `[inbound] REJECT` / `ACCEPT` / `ENQUEUED` | Sender not allowed / allowed / task enqueued. |
| Python | `[inbound] owner_sent chat=...` | Account owner sent a message in that contact chat; owner has control for 10 min. |
| Python | `[inbound] owner_control: skip reply ...` | Agent skip: owner has control, 10 min not elapsed. |
| Python | `[Python] JSON decode error: ...` | A non-JSON or empty line was read (e.g. stray output); that line is skipped. |
| Python | `[Python] FATAL read loop: ...` | The stdout read loop crashed; restart VAF. |
| Node | `syncChats fetchMessageHistory: Cannot read properties of undefined (reading 'remoteJid')` | Obsolete: syncChats no longer calls fetchMessageHistory (that API is per-chat message history, not full chat list). The full chat list comes only from WhatsApp’s initial `messaging-history.set` on connect. |

Best practice: if the bot does not reply, check that you see `[Python] got type='message'` and then `[inbound] ACCEPT` or `ENQUEUED` after Node’s `emitting message to Python`. If not, see "Bridge Not Responding / No Reply" and "Front Office Contact Does Not Get a Reply" above.

### QR Code / Linking

- **Node.js not found, or older than 20:** the screen says which of the two it is ("WhatsApp needs Node.js 20 or newer; this machine runs 18.20.8. ..."). Install a current Node.js, then start WhatsApp again. Until then no bridge starts.
- **Bridge dependency install failed:** the wizard names the reason without paths (npm's error code such as `ENOTFOUND`, `EAI_AGAIN` or `EACCES`, taken from the first code line of its output only, because a failed script's output follows it, a timeout, npm not found, or the system's words for a folder that could not be prepared); `whatsapp_qr_<date>.log` (`[deps] FAILED ...`, written also with `debug_logs_enabled` off) and the server log get the full text: the last 600 characters of npm's output when npm exited with an error, and the whole error for a timeout, an npm that could not be started or a staging folder that could not be prepared. Usual causes: npm missing (install Node.js 20+ with npm), no network, or `vaf/whatsapp_node/` not writable. When a working bridge was installed, a failed reinstall keeps its packages, the bridge keeps running, and the next VAF start or `vaf update` tries again (`vaf update` prints one warning with the reason and the path of that log, and none of npm's own output). Fallback: run `npm ci --omit=dev` in `vaf/whatsapp_node` with VAF stopped.
- **QR or terminal issues:** Stderr of the Node process (including `connection.update` events) is logged to `whatsapp_qr_<date>.log`. After scanning, WhatsApp may disconnect with 515/516; the bridge then reconnects with stored credentials. If "logging in" stays stuck, check network/firewall.
- **Session expired:** When an account's process needs a new QR but cannot show it, VAF stops that account's process and nobody else's, and changes no switch, the local admin's included: the window then says the connection is switched on but not running and names relinking as the way out. Without a process the reconnect worker leaves the account alone; a whole restart or a VAF start spawns it once, it asks for a QR and stops itself again. Use Reset and scan a new QR code.
- **"WhatsApp is running on this account's login":** the setup was started while this account's WhatsApp runs, or while an earlier link has not ended. Stop WhatsApp first, or use Re-link in the WhatsApp window, which stops it before it shows a new code.
- **The first account takes the login along:** a WhatsApp linked before any account exists lies under the name `admin`. The set-up in the browser stops the bridge, moves the login to the new account's folder and starts the bridge again; after `vaf setup` in a terminal, or when a process still used the login, it moves at the next start of VAF, before the bridge (`vaf/auth/owner_claim.py`). That needs the record of the owner's former name (`local_admin_former`). Without it a login under `admin` stays there unused, the log says so, and you link WhatsApp again. The messages stay in the history. A contact's chat with the agent carries the account name in its id and keeps that id: their next message goes on in the same chat, as long as its record names the owner and no chat under the present name exists (`session.chat_goes_on_in`).
- **A login moved aside:** when you create an ordinary account under a name that an earlier account used, and that account's WhatsApp login is still on disk, VAF moves the old login aside before the new account exists, so the new account starts unlinked. The login is renamed to `whatsapp.previous-<UTC time>`, and the whole folder of the earlier account is renamed as well, for example to `~/.vaf/users/carol.previous-20261120T101500Z/whatsapp.previous-20261120T101500Z` (a `-2`, `-3` is added when a name is taken; the folder is called `carol.ended-...` when it was set aside at the deletion of the account). A name that differs only in capitals, accents or similar letters counts as the same name, so the folder can be under another spelling (`Carol`). The admin who creates the account sees nothing on screen; the server log has a WARNING line "A WhatsApp login left under a user name was moved to users/...", and `~/.vaf/users/*/whatsapp.previous-*` lists every moved login. Restore one only if the new account is the same person: the old login gives the account that WhatsApp number and its chats. To restore, stop VAF, remove the new account's own login folder `~/.vaf/users/<new account's name>/whatsapp` if one exists, and move the moved folder there under that name (for an account "carol" whose old login was found under `Carol/`: move `~/.vaf/users/Carol.previous-.../whatsapp.previous-...` to `~/.vaf/users/carol/whatsapp`; a rename inside the moved folder restores nothing, the bridge opens `carol/whatsapp`). The first admin keeps its folder (the owner set up again after a lost database).
- **Repeated `GET /api/whatsapp/qr` in the server log:** This endpoint is polled by the WhatsApp setup wizard (every ~1.5s before a QR is shown, ~2.5s after) to detect when the QR appears and when your phone finishes linking. Polling runs **only while the setup wizard is open** and stops when you close it. Seeing it continuously means the wizard is open in a browser tab; close it to stop the polling.

### Voice: STT Fails (Incoming Voice Not Transcribed)

1. **STT service:** Ensure the STT container is running and `speech_stt_docker_url` is correct (default port 5003). Test with the curl command above.
2. **Node download:** Check Node stderr for `voice downloaded: <path> (<bytes> bytes)`. If missing, Baileys failed to download the audio from WhatsApp. The bridge uses `downloadContentFromMessage(msg.message.audioMessage, ...)` - ensure you are on a compatible Baileys version.
3. **File path:** Node writes the voice file to a temp directory and sends the absolute path to Python. Python must be able to read that path (same machine). Look for `WhatsApp STT: voice file not found` if the file disappeared before transcription.
4. **Transcription:** Look for `WhatsApp STT: transcribing <path> (<bytes> bytes) via <url>` to confirm the request was sent. On failure, `WhatsApp STT failed: <status> - <body>` shows the HTTP status and error from the STT service.
5. **Success:** `WhatsApp voice transcribed: lang=<lang>, text=<preview>` confirms a successful transcription.

### Voice: TTS / Outgoing Voice Not Received

1. **TTS service:** Ensure the TTS container is running and `speech_tts_docker_url` is correct (default port 5002). Test with the curl command above.
2. **Synthesis logs:** Look for `WhatsApp TTS: synthesizing lang=<lang> text_len=<n> url=<url>` to confirm the TTS request was sent. On failure: `WhatsApp TTS failed: <status> - <body>` (HTTP error), `WhatsApp TTS: empty response body` (no audio returned), or `WhatsApp TTS: unknown audio format (magic: ...)` (unexpected format).
3. **Success:** `WhatsApp TTS: wrote <bytes> bytes to <path>` confirms the OGG file was created.
4. **Node send:** The sender passes an absolute path to the OGG file to Node. Node must run on the same machine and be able to read that path. Check Node stderr for `Voice file not found: <path>` or `Voice send failed: <error>`.
5. **Mimetype:** Outgoing voice uses `audio/ogg; codecs=opus` for correct playback on recipients' devices. If the TTS service returns WAV instead of OGG, the file is saved with `.wav` extension and sent with `audio/mpeg` mimetype, as an audio file and not as a voice note.

### send_whatsapp Reports Success but No Message on Phone

1. **whatsapp_reply_<date>.log:** Look for `SENDER ok` (message was sent to Node) or `DROPPED process_not_running` / `ERROR` (send failed before reaching Node).
2. **Phone number format:** Whitelist and `to_phone` must use E.164 (e.g. `+491761234567`). Incorrect format can lead to wrong JID and the message not reaching the recipient.
3. **Bridge/Node:** Restart WhatsApp (in the dashboard, or switch it off and on again in Settings → Connections). Ensure WhatsApp shows as "Linked" after QR scan.

### Front Office Contact Does Not Get a Reply

The contact must have their **WhatsApp number** stored in the contact’s **Channels** (type "phone" or "WhatsApp", value E.164). If the contact is set to **allowed** but has no WhatsApp channel, incoming messages are rejected. Add the number in Settings → Connections → Contacts → edit contact → Channels. **Diagnose:** Check `whatsapp_qr_<date>.log` for `[inbound] MESSAGE`, `[inbound] REJECT` (with `reason=` and `access=`, the latter being `allowed`, `denied` or `undecided`), or `[inbound] ACCEPT`/`ENQUEUED`. Python also logs each received event as `[Python] got type='message'` and any `[Python] JSON decode error` or `[Python] FATAL read loop` in the same file. If you see "voice downloaded" but no `[inbound]` or `[Python] got type='message'` lines, restart the **full VAF application** (not only the bridge) so the bridge runs with UTF-8 encoding for Node pipes, then try again.

### Chat List Empty or Duplicate Number (e.g. ++49...)

- **Empty list:** WhatsApp (Baileys) syncs chats over time; the list may be empty until someone messages you or after a refresh and wait. Use the dashboard Refresh button; check `GET /api/whatsapp/dashboard/debug`: `running` (your own process runs), `raw_chats_count` (how many chats it reports), `username`, and for an admin `bridge_running` (whether the bridge runs for anybody). Restarting the bridge and waiting 30–60 seconds can help.
- **Duplicate with double plus:** Phone numbers are normalized to a single leading `+` when appending to chat_activity and when building the dashboard list. If you still see `++49...`, ensure you are on a version that includes this normalization; existing activity entries may be normalized when read.

### 401 / device_removed

Often related to the VAF machine or network:

- Disable VPN and try again.
- Some server/VPS IPs are blocked by WhatsApp; a home or office PC may work better.
- After repeated failures, wait 24 hours and try again, or use a different network/machine.
- After each failure, use "Reset & get new QR code" before scanning again.

---

## Security

### Whitelist-Only Replies

Only the numbers in the config whitelist, contacts you set to **allowed** who have a WhatsApp channel, and, while Inbound is on for WhatsApp, everybody you have not decided about receive replies. The linked account's own chat is dropped. All other senders are not answered and get no notification; their messages are stored for the owner to read. Chats identified by LID (`@lid`) are only treated as self-chat when the resolved E.164 matches the linked account owner’s number; other LID chats are subject to the same whitelist/contact checks as normal JIDs.

### Per-User Auth and Isolation

Each VAF user has a separate WhatsApp session. Credentials and Baileys state are stored under the user’s directory (e.g. `~/.vaf/users/<username>/whatsapp/`). One Node process per account, started for that account's scope, keeps sessions isolated, and a request reaches only the process started for its own scope (see [One process per account](#one-process-per-account)). The folder is keyed by the account NAME, so a name stands for one account for as long as anything is stored under it: a new account whose name differs from an existing one, "admin" or the owner's name only in letter case, Unicode form, dots, spaces or other signs, or is no folder name on every system, is refused (`account_names.check_account_name`), deleting an account removes its login, and a login left under a reused name is moved aside. Accounts created before that rule keep their names and still sign in. Named boundary: the folder is not re-keyed by scope, which would move every existing login on disk.

### Sensitive Data

- Do not commit `whatsapp_config` (or any config containing secrets) or the per-user WhatsApp auth directories to version control.
- The link QR code is drawn on this machine (`vaf.api.auth_routes.qr_png_base64`, the same renderer as the 2FA and Veyllo App codes) and reaches the browser only as a `no-store` PNG. While a code is on screen, whoever scans it first links their account as the agent's number, so the code must not reach anyone else; it holds no private key, and it is worthless once used or expired (20 to 60 seconds). `tests/test_qr_drawn_on_this_machine.py` refuses a third-party QR or chart renderer anywhere in `web/` and `vaf/`, and an absolute image URL in the web sources apart from the GitHub account avatars.
- The auth directory is the WhatsApp login: Baileys keeps one file per Signal-protocol key in it. VAF keeps it owner-only on POSIX (directory 0700, files 0600): Node starts with umask 077, and `whatsapp_auth.harden_auth_dir` corrects older files: before each start of Node, at the start of a QR link (before anything there can end the flow early), and at VAF startup for every linked account whether or not WhatsApp is switched on, because a switched-off account still holds a working login on disk. The files are not encrypted (see [ENCRYPTION_AT_REST.md](../security/ENCRYPTION_AT_REST.md), "Still plaintext, and measured"); on Windows the profile directory's ACL is what protects them.

---

## Related Documentation

- [SPEECH_FEATURES.md](../web-ui/SPEECH_FEATURES.md) – TTS/STT services and WhatsApp voice flow summary
- [CONNECTIONS.md](CONNECTIONS.md) – High-level setup and troubleshooting for all connections
- [DOCKER_SERVICES.md](../setup/DOCKER_SERVICES.md) – Container setup (STT, TTS, etc.)
- [FRONT_OFFICE.md](../agents/FRONT_OFFICE.md) – Front office and contacts (if present)
- [MEMORY_SYSTEM.md](../memory/MEMORY_SYSTEM.md) – Memory and user scopes (session context)
