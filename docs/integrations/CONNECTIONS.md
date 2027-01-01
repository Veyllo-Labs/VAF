# VAF Connections

Connect external apps and services to interact with your VAF agent.

## Available Integrations

### Communication

| Platform | Status | Description |
|----------|--------|-------------|
| **Discord** | Available | Chat with your agent via Discord DMs or channels |
| **Telegram** | Available | Use VAF from Telegram; VAF can reach you there (whitelist, per-user) |
| **Email** | Available | OAuth2 (Google, Microsoft, Apple) or IMAP/SMTP; read and send email via agent |
| Slack | Coming Soon | Integrate VAF into your Slack workspace |
| Signal | Coming Soon | Chat with your agent via Signal |
| **WhatsApp** | Available | Your agent's own WhatsApp number: it reaches contacts and, if you register yours, you (QR link, per-user isolation) |
| Microsoft Teams | Coming Soon | Bot Framework for Teams integration |
| Matrix (Element) | Coming Soon | Open-source chat protocol |
| IRC | Coming Soon | Classic IRC for communities |
| **Veyllo App** | Available | Chat with your agent in the Veyllo App, through the Veyllo relay or directly over your VPN; your agent can hand tasks to the Veyllo App; once paired, the [Veyllo App room](VEYLLO_APP.md#the-veyllo-app-room) at the top of the chat list shows you, your agent and the app's agent together ([VEYLLO_APP.md](VEYLLO_APP.md)) |
| **Contacts** | Available | Central contact list with personal file and assistant whitelist |

### Calendar

| Platform | Status | Description |
|----------|--------|-------------|
| Google Calendar | Available | Sync source of the VAF calendar: its events are pulled in, VAF's events written back (uses Gmail OAuth) |
| Microsoft Outlook | Available | Sync source of the VAF calendar: Outlook/Microsoft 365 calendar both ways (uses Outlook OAuth) |
| Apple Calendar | Coming Soon | Sync with iCloud Calendar on macOS |
| CalDAV (Local) | Coming Soon | Connect to any CalDAV server (Nextcloud, etc.) |

VAF has a calendar of its own (the calendar window in the sidebar footer; design in [CALENDAR_INTEGRATION.md](CALENDAR_INTEGRATION.md)), and the agent's calendar tools work on it without any connection. **Setup of a sync source:** Calendar uses the same OAuth connection as Email. Connect Gmail or Outlook in **Settings → Connections → Email**; the account is then synced both ways every few minutes, the gear on its card opens the Calendar Dashboard with the sync settings, and the agent lists, creates, updates and deletes events via the tools `list_calendar_events`, `create_calendar_event`, `update_calendar_event`, `delete_calendar_event`. In Google Cloud Console, enable the **Google Calendar API** for your project; the redirect URI is the same as for email (`/api/email/oauth/callback`). For Microsoft, the scope `Calendars.ReadWrite` is requested automatically. See [CALENDAR_INTEGRATION.md](CALENDAR_INTEGRATION.md) for details.

### Cloud Storage

| Platform | Status | Description |
|----------|--------|-------------|
| Google Drive | Available | Browse, read, download, and sync files; OAuth2; full Drive access |
| Microsoft OneDrive | Available | Browse and sync files via Microsoft Graph; OAuth2 |
| Apple iCloud | Coming Soon | Access iCloud Drive files on macOS. Only for the computer owner's account (the local admin, by name and scope): the iCloud Drive of a Mac belongs to the OS user that runs VAF, so any other account is refused. Only files inside the `VAF Sync` folder; a file id outside it, or a link that leads out of it, is refused. |
| Dropbox | Coming Soon | Sync and access Dropbox files |
| Nextcloud | Available | Connect a self-hosted Nextcloud via WebDAV with an app password (Settings, Cloud setup). Connecting works; **Sync now** and the Cloud Dashboard's browse and search refuse a Nextcloud account today (see [VAF Sync folder](#vaf-sync-folder)). VAF fetches the URL itself, so it is checked when it is saved and on every request (`vaf/network/egress.py`): a server on the LAN is fine while `egress_allow_private_hosts` is on, one on this machine or at the cloud metadata service is refused. A Nextcloud on the same computer is entered with its LAN address, not `localhost`. |

### MCP services

A remote MCP server the admin set up with a sign-in per account (Settings, Advanced, MCP; see
[MCP_INTEGRATION.md](../agents/MCP_INTEGRATION.md)) appears here, under **MCP services**, for every
account: its state for this account and a Sign in / Sign out button. Sign in opens the service's
page in a new tab; after "Allow" the service sends that tab back to VAF and the row reads Signed in.
From then on the agent uses the service with this account's own access, and only while it works
for this account. The section is hidden while no server signs accounts in.

### Credentials for commands

Passwords and tokens the agent may use in the commands it runs on this computer - an FTP
login, an API token, a database password - are stored under a NAME in **Settings →
Connections → Credentials for commands**, or with `vaf secrets set NAME` (the value is read
without echo). The agent sees only the names and writes `$VAF_SECRET_<NAME>` into a
`host_bash` command or `os.environ["VAF_SECRET_<NAME>"]` into `python_exec` code; the tool
hands the command exactly the variables it names and removes their values from the output
before the model reads it. A value is never shown again, only replaced or deleted. Per
person, in `user_secrets.enc` (envelope-encrypted). The removal recognises a value only whole:
code that takes a value apart (splits a host at its dots, prints the first letters of a login)
prints the parts unrecognised, so the agent is told never to take a value apart, and the `ftp`
tool takes a stored host, login or port itself (below).

The person can also simply hand a credential to the agent in the chat - in the browser, the
terminal or over Telegram ("FTP: user xy, password ..."). The agent stores each value at once
with `store_credential`, and from then on it is gone from everywhere VAF keeps that chat: the
agent's history, the saved chat, the stored intent, the context archives, the channel store,
the word suggestions (also those of a terminal that is open meanwhile), the terminal's input
history file, the record of the running turn the web chat
replays when you open the chat again, and the debug logs of the last two days,
each message kept in place with the
value replaced by `[VAF_SECRET_<NAME>]` so the chat stays valid. Over Telegram the bot also
tries to delete the person's message - an attempt: a bot may do that for 48 hours, and only for
a message that arrived since the bridge last started. What cannot be taken back: the model
provider received that turn, and WhatsApp and Discord keep the message on the platform. A
terminal that is open keeps the lines typed in it on screen and behind the arrow keys until you
close it. The Settings route never passes through the model at all.

Until it is stored, a value typed after a credential word ("Passwort ist ...", "password: ...")
or in a known token shape is not shown to an observer: your other tabs, the context panel, the
prompt view, your other chats and an application's event listeners get `[redacted]` in its
place, and so does the agent's reply while it is written and when it is complete. The chat
itself and the model keep what you wrote, so a reload shows your message and the agent's reply
as written until the agent stores the value. The masking lives in the running VAF: after a
restart, a value that was never stored is shown again until you type it again or the agent
stores it. Some values are recognised only once the agent stores them: one typed with no
credential word and no known shape ("FTP: bob / Zz8#qqLm2"), a short value of one kind of
character after "is"/"ist" ("Passwort ist letmein", "Passwort ist 12345678"), one written
before the word or far from it ("Zz8#qqLm2 ist mein Passwort"), and one in the middle of a
very long message, more than 64,000 characters from both its start and its end (the open
Editor document counts as part of the message). Rules and boundaries:
`vaf/core/user_secrets.py`, `vaf/core/forget_secrets.py`; isolation:
[USER_ISOLATION.md](../security/USER_ISOLATION.md).

### SSH to your servers

The agent can work on another machine - update a server, set one up, copy a file to it - with
the `ssh` tool (`vaf/tools/ssh.py`, built on `vaf/core/ssh.py` and the system's own OpenSSH
client). The person says "my server is tester@203.0.113.7, the password is ..."; the agent
stores the password with `store_credential` and passes only its NAME (`login_credential`).

- **Every account has its own identity.** A key of its own (ed25519, encrypted by OpenSSH with
  a passphrase that lives in the account's credential store, never in a file or a command
  line) and its own list of servers, under `~/.vaf/ssh/<account>/` (owner-only, and closed to the file tools). The
  machine owner's `~/.ssh`, its config and its ssh-agent are never used, and `ssh`, `scp` and
  `sftp` in `host_bash` are refused with a pointer to this tool.
- **The first connection is asked, a changed key is refused.** The first call to a server
  this account has not confirmed is always put to the person (also under "always"), with the
  server and, afterwards, its fingerprint; a workflow step cannot make it. A server that
  later shows a different key is refused until the person removes it.
- **Passwords never travel in the command.** The login password (or the key's passphrase) is
  handed to OpenSSH's prompt by a small askpass helper from the environment of that one call,
  and a call never carries both. `as_root` runs the command through `sudo`, with the sudo
  password read by sudo alone (`sudo_credential`, default `login_credential`). Stored values are
  removed from everything the tool returns.
- **Once the key is installed, no password is needed.** `install_key` adds the account's
  public key to the server's `authorized_keys` once; a hoster's panel usually has a field for
  it as well. **Settings, Connections, SSH** (and `vaf ssh key`) show the public key;
  `vaf ssh hosts` and `vaf ssh forget HOST` list and remove confirmed servers, as the
  settings section does (its remove button asks once more: the remembered host key goes with
  the server, and the next connection trusts whatever key the server then shows).
- **Confirmed in the chat, like `host_bash`.** A trusted folder does not silence it (a server
  is in no folder), and "always" stores only the tool. Not over Telegram, WhatsApp or
  Discord. A regular account gets it only when its tool allowlist names it.
- **Folders, too.** `upload` takes a file or a folder; a folder travels as a tar stream and
  is unpacked into `remote_path` there, without links (one could point outside the
  folder), without `.git` and `.vaf`, and without what the file tools do not open (`.env`,
  `node_modules`, VAF's own data; the answer counts them), up to 500 MB.
- **The coder deploys only where it is sent.** The main agent decides, from what the person
  asked, whether a build goes onto a server, and starts the coder with
  `coding_agent(deploy_to="user@host:/folder")`. Only then does the coder get `ssh`, for that
  one server: uploads and downloads under that folder, commands there, never `install_key`.
  The coder runs unattended, so the server must be one the person already confirmed; a new
  one is refused before the run starts, with the call that confirms it. Without `deploy_to`
  the coder has no `ssh` at all.
- **Named boundaries.** The first connection trusts the key the server shows (compare the
  fingerprint with your hoster's panel if you can). Not on Windows yet. No background runs yet;
  a long update gets up to 600 seconds per call. An account that also has `host_bash` can
  read files on this computer, the key folder included.

### FTP to your web space

Many web spaces offer FTP and nothing else. The `ftp` tool (`vaf/tools/ftp.py`, built on
`vaf/core/ftp.py` and Python's own ftplib) lists a folder there, uploads a file or a whole
folder (a built site), downloads a file and deletes one, reads part of a file and shows a
file's size and modification time. The person says "my web space is web123@ftp.example.org,
the password is ..."; the agent stores the password with `store_credential` and passes only
its NAME (`login_credential`).

- **The server from stored credentials.** When the host, login or port are stored as
  credentials too, the agent writes them by name: `ftp://$FTP_USER@$FTP_HOST:$FTP_PORT`
  (also `${FTP_HOST}` or `$VAF_SECRET_FTP_HOST`). VAF fills in the values and keeps them out
  of what the agent reads: the answers show the server as written, a server that does not
  make sense once filled in is answered with the names alone (never a piece of a value), and
  an error that would name the host, login or port masks every part that came from a stored
  value, also one shorter than the 4 characters the general scrub needs and also inside a
  longer word (a folder `/srv/ftp/bob123` for the login `bob`). The password and the parts
  are masked together, so a login that is also the start of the password cannot leave the
  rest of the password readable, and a password of any length is masked in an error, also
  one shorter than 4 characters stored in Settings. The first connection
  asks with the real host and port (the agent can store a value under any name itself, so the
  person sees where the password goes); the login and the password stay names. Where nobody
  can be asked, the agent reads only that the call needs the person, not that question. A
  name nobody stored is refused with that cause, and `deploy_to` takes the server only
  written out.
- **Read and stat without downloading.** `read` returns part of a file, at most 64 KB: a
  negative offset counts from the end (`offset=-20000`, the last 20 KB of a big log), and the
  server starts the transfer there (SIZE, then REST). `stat` shows a file's size and
  modification time (MLST, and SIZE and MDTM for what the server's MLST leaves out or when it
  has none; a path whose kind the server does not state is not called a file). A server
  without SIZE or REST gets a message saying which one is missing.

- **Encrypted unless written otherwise.** `ftps://user@host` (explicit TLS, the data channel
  encrypted too) is the default, also when the scheme is left out. `ftp://user@host` is
  plain FTP: only when it is written that way, and the first connection says that the
  password and the files then cross the network readable. A server confirmed one way is
  not thereby confirmed the other.
- **The first connection is asked, a changed certificate is refused.** Each account keeps
  its own list of confirmed servers (`~/.vaf/ftp/<account>/`, owner-only, closed to the file
  tools). A server a public certificate authority vouches for is remembered as such, so a
  renewed certificate does not break anything. A server whose certificate no authority
  vouches for (a hoster's shared certificate, a self-signed one) is remembered by its
  fingerprint, and a different certificate later is refused until the person removes the
  server. The call goes only to the server the person was asked about: a stored host that
  changes while the question is open (another chat stores a new `FTP_HOST`), or a server
  removed in between, refuses the call, and the next call asks again.
- **What a folder upload leaves out.** Links (one could point outside the folder), `.git`
  and `.vaf`, and what the file tools do not open (`.env`, `node_modules`, VAF's own data; the
  answer counts them); the whole folder is checked against 500 MB before the first byte.
- **Confirmed in the chat, like `ssh`.** A trusted folder does not silence it, not over
  Telegram, WhatsApp or Discord, and a regular account gets it only when its tool allowlist
  names it. `host_bash` refuses the FTP clients (`ftp`, `lftp`, the `ncftp` tools) and
  `curl`/`wget` with an `ftp://` or `ftps://` address and points at this tool: those carry the password on the command line, ask nobody
  about a new server and notice no changed certificate. Python's ftplib is refused the same
  way, in `python_exec` and as `python -c` or `python -m ftplib` in `host_bash` (also through
  exec or eval of a written-out string, under `pypy` or a runner such as `uv run`, also
  behind a wrapper or a shell the runner starts: `uv run env python -c ...`).
- **The coder deploys to a web space too.** `coding_agent(deploy_to="ftps://user@host/folder")`
  gives the coder the `ftp` tool for that one web space and folder (no `ssh` in such a run),
  under the same rules as the SSH deploy above: only when the person asked, only to a server
  they already confirmed. Over FTP the login folder itself (`/`) may be the target, because on
  many web spaces that folder is the site.
- **Removing a server.** Settings, Connections, FTP (and `vaf ftp servers`) lists the
  confirmed servers and how each one's certificate is trusted; the remove button (on its
  second click, since a remembered certificate goes with the server) or
  `vaf ftp forget ftps://HOST` removes one, and the next connection asks again.
- **Named boundaries.** The first connection trusts the server the person confirms (compare
  the fingerprint with the hoster's panel if you can). Implicit FTPS (port 990) is not
  offered; every hoster measured offers explicit TLS on port 21. An upload adds and
  overwrites; there is no mirroring that deletes on the server. File names travel as UTF-8
  (`Ordner ü/Grüße ä.txt` works); a server that keeps names in an older encoding is reported
  as such, not converted. What the server itself sends as data (a listing's owner column, a
  file's content) is scrubbed like every tool output: a stored value whole, from 4
  characters. There is no automatic fallback from FTPS to plain FTP: an attacker
  on the way could force it by hiding the server's TLS offer.

### Developer

| Platform | Status | Description |
|----------|--------|-------------|
| **GitHub** | Available | Link your GitHub account so the agent can read your repos, list issues/PRs, and optionally commit |

**Setup:** Go to **Settings → Connections → Developer → GitHub** and click **Connect**. 

The recommended way to connect is the **Device Login**:
1. Select **Device Login (Recommended)** in the wizard.
2. VAF will generate a unique 8-character code.
3. Click the code to automatically copy it and open GitHub's verification page.
4. Paste the code on GitHub and authorize the application.
5. VAF will automatically detect the authorization and link your account.

Alternatively, you can use a **Personal Access Token (PAT)** for granular control or the **Browser Login (Legacy)** for standard OAuth redirects.

After linking, the agent can use the tools `github_list_repos`, `github_get_file`, `github_list_issues`, and `github_list_pulls`. Tokens are stored securely in the OS keyring or encrypted local storage.

**OAuth app (admin, once per instance):** Create a GitHub OAuth App at [GitHub → Settings → Developer settings → OAuth Apps](https://github.com/settings/developers). 
- **Important:** Ensure **"Enable Device Flow"** is checked in the app settings on GitHub.
- Set the authorization callback URL to `http://127.0.0.1:<port>/api/github/oauth/callback` (only needed for Legacy Browser Login).
- Store the **Client ID** in VAF config (`github_oauth_client_id`). A Client Secret is only required if you intend to use the Legacy Browser Login.


**Permission model:** By default the link requests full repo access (read and write). The agent only uses write (e.g. commit/push) if the linked account has the corresponding scope; otherwise tools are read-only (list repos, read files, list issues/PRs). To disconnect, use **Disconnect** on the GitHub card in Settings → Connections; credentials are removed and the account is removed from config.

**Multi-user setups:** When using **network mode** (multiple users with different JWT scopes), a GitHub account connected by the admin is automatically available to all other users on the instance via a fallback lookup. The agent first checks per-user config, then falls back to the main config; token lookup tries the user-scoped key first, then the default key `github:default:{account_id}`. This allows **one GitHub connection per instance shared by all users** without per-user re-setup. See [GITHUB_INTEGRATION.md](#multi-user-and-scope-handling) for details.

## Discord Integration

### Features

- **Real-time chat**: Send messages to your VAF agent via Discord DMs
- **Proactive messaging**: The agent can send you messages via Discord (e.g. "send me the result via Discord") using the `send_discord` tool
- **Admin verification**: Only the verified admin controls the bot; with Inbound switched on for Discord, anyone else who writes the bot a direct message is answered as a contact of the admin's book (see [FRONT_OFFICE.md](../agents/FRONT_OFFICE.md))
- **Persistent bridge**: Messages are routed through the headless agent; replies are sent back to Discord automatically
- **Message history**: The per-chat conversation is the source of truth; `read_discord_chat` reads it directly (always complete, including the agent's own replies), and `find_discord_messages` / `inbox` query a searchable index that is re-synced from the conversation on use. `find_discord_messages` answers the machine's admin only, whose Discord account it is.
- **Edits & deletes**: When you edit or delete a Discord message, the history is updated to match - edits replace the original text, deletes leave a `[deleted]` placeholder. (Edits/deletes of messages no longer in the bot's cache cannot be matched and are skipped.)
- **Attachments**: Images sent in a DM are processed by the vision pipeline; documents (PDF, DOCX, …) are extracted and indexed for retrieval.
- **Secure**: Token stored locally, never sent to external servers

### Setup

1. Go to **Settings → Connections**
2. Click **Connect** on Discord
3. Follow the setup wizard:
   - Create a Discord bot on the [Developer Portal](https://discord.com/developers/applications)
   - Copy your bot token
   - Verify your identity by sending a code via DM

### Creating a Discord Bot

1. Visit [discord.com/developers/applications](https://discord.com/developers/applications)
2. Click **"New Application"** and name it (e.g., "VAF Agent")
3. Go to **"Bot"** in the sidebar (the application already has its bot)
4. Enable **Privileged Gateway Intents**:
   - Message Content Intent
   - Server Members Intent (optional)
5. Click **"Reset Token"** and copy the token

### Inviting the Bot to Your Server

1. Go to **OAuth2 → URL Generator**
2. Select scopes: `bot`
3. Select permissions:
   - Send Messages
   - Read Message History
   - View Channels
4. Copy the generated URL and open it to invite the bot

### Admin Verification

For security, only verified admins can control the bot:

1. After entering your bot token, you'll receive a 6-digit verification code
2. Send this code as a **Direct Message (DM)** to your bot on Discord
3. Once verified, your Discord user becomes the authorized admin
4. The bot answers the verified admin's direct messages as the full agent. With Inbound switched on for Discord (Settings → Connections → Inbound), other people's direct messages are answered in Front Office mode and their senders are added to the admin's contact book, where they can be switched off; guild channels are never answered
5. The lane is the machine's local admin's: the verification and the start/stop routes answer admins only, the Connections card is shown to admins only, and no other account's agent can send to or read this Discord (`messaging_connections.get_discord_user_id`)

### Dashboard

The Discord window (Settings → Connections → Discord) uses the shared channel layout (`web/components/connections/ChannelDashboardShell.tsx`, the same shell as WhatsApp and Telegram): the chats on the left with a badge (Admin for the paired admin's direct message, Contact for a person an open Inbound answers, Read-only otherwise), the conversation in the middle, and a gear that opens the settings (Developer Portal link, bridge state with the start/stop switch, the admin, the recent activity). Strings live in `settings.discordDashboard` and `settings.channelDashboard`. `GET /api/discord/dashboard` carries `sessions`: the chats the message store holds under the admin, newest first, with `type` (`admin`, `contact` or `readonly`, the inbox's mode) and the inbox's `unread`, `waits`, `waits_reason`, `answered_by_agent` and `done` (see [INBOX.md](INBOX.md)); the window lists those rows (the paired admin's row from the activity log stands in until the store holds a message) with the same chips and the same "N waiting for you" button as the other channel windows.

### Configuration

The Discord configuration is stored locally in your VAF config. The bot token is not part
of it: the wizard stores it in the encrypted key ring (`vaf/core/channel_secrets.py`), it is
never sent back to the browser, and **Disconnect** removes it together with the block.

```json
{
  "discord_config": {
    "admin_user_id": "123456789",
    "admin_username": "YourUsername",
    "verified": true,
    "enabled": true
  }
}
```

### Requirements

- Python package: `discord.py`
- Install via: `pip install discord.py`

### Troubleshooting

**"Invalid bot token"**
- Make sure you copied the complete token
- Try resetting the token in Discord Developer Portal

**"Bot not responding"**
- Ensure Message Content Intent is enabled in Discord Developer Portal
- Verify the Discord bridge is running (Settings → Connections → Discord toggle, as an admin)
- Send your message as a **Direct Message** to the bot (DMs are supported; server channels require additional setup)

**"Can't find the bot" / "Bot not found"**
- You **must invite the bot to a server first**. Discord does not let you DM a bot unless you share a server with it.
- Use OAuth2 → URL Generator (scope: bot, permissions: Send Messages, Read Message History, View Channels), open the URL, and add the bot to your server.
- Then: Right-click the bot in your server → Message → send the verification code.

**"Verification failed"**
- Click **Start verification** first, then go to Discord and send the code.
- Send the code via **Direct Message** (right-click bot → Message), not in a server channel.
- Make sure you're sending the exact code (no extra spaces).

## Telegram Integration

### Features

- **Same pipeline as Web UI**: Messages are enqueued on the same task queue; the same agent, tools, RAG, and user scope apply.
- **Whitelist**: Only whitelisted Telegram users can use the bot; each entry maps one Telegram user to one VAF user (user_scope_id, username).
- **Message history**: The per-chat conversation is the source of truth; `read_telegram_chat` reads it directly (always complete), and `find_telegram_messages` / `inbox` query a searchable index re-synced from it on use.
- **Edits**: Editing a Telegram message updates the stored history (matched by the originating message id). Limitations: rapidly-sent messages that were debounced into one turn only track the last id of the burst, and the Telegram Bot API does not deliver message deletions, so deletes are not reflected.
- **Local storage**: The whitelist is stored in your local VAF config; the bot token in the encrypted key ring on this machine (`vaf/core/channel_secrets.py`). The token never comes back to the browser. **Disconnect** by the admin removes the connection for the whole installation, whitelist and token included. Disconnect by any other account only switches that account's own lane off (its `connection_enabled_by_scope` entry); the shared token, the whitelist and the pairings stay.

### Setup

1. Go to **Settings → Connections**
2. Click **Connect** on Telegram
3. Follow the setup wizard:
   - Create a bot with [BotFather](https://t.me/BotFather) (`/newbot`)
   - Paste your bot token
   - Verify: send the 6-digit code to your bot in a Telegram DM
   - **Whitelist**: add the Telegram account you just verified with. Only add your own account, never someone else's.
4. Turn the connection **on**; the bridge runs in the same process as the Web server and starts automatically on VAF restart when enabled.
   The bot is one per installation, so only an admin sets it up and starts or stops it: the wizard's routes (`start-verification`, `verification-status`, `whitelist-add`) and `POST /api/telegram/start` and `/stop`, and the same routes for Discord, refuse anybody else. The card shows another user "An admin sets up the Telegram bot for this installation." instead of a Connect button while there is no bot, and whether their own account is paired once there is (`GET /api/telegram/status` carries `paired`). An account that is not paired gets **Pair my Telegram**: a one-time code for the running bot, sent as `/start <code>` or through the t.me link the card shows, which pairs the sender with that account and turns its switch on (see [TELEGRAM_INTEGRATION.md](TELEGRAM_INTEGRATION.md#user-whitelist)). Another user's switch, and their Disconnect button, changes only their own entry in `connection_enabled_by_scope`, and the bot answers them only while it is on; the bot keeps running for everybody else. The card reads "Connected" only while the bot runs (`bridge_running`), the account is paired on it, and the switch is on as the page shows it, a change not saved yet included.

### Message handling

- **Debouncing**: Incoming messages are buffered per chat. After each message, the bridge waits a short period (default 5 seconds, configurable). If another message arrives in that period, the timer resets and the new text is appended. When no further message arrives for the full period, the combined text is sent as a single prompt. This avoids multiple separate requests when the user sends several short messages in a row (e.g. "Hello" then "how are you").
- **Replies**: You receive only the agent’s final reply or an error message. No intermediate "processing" notification. Internal reasoning blocks (e.g. `<think>...</think>`) are removed from replies so you see plain answer text only.
- **Idle and model**: If the model is idle and a Telegram message is received, the model is loaded. It stays loaded for a configurable time after the last Telegram activity when there are no active Web connections (see `telegram_idle_timeout` in config).

### Whitelist and multi-user

- Each whitelist entry links one Telegram user to one VAF user (user_scope_id and username from the Web UI session when that user was added).
- The whitelist changes only through pairing, and the relay whitelist only through an invite code the person sends to the bot, an admin's add by Telegram id, or a remove; a settings save never changes either (`Config.ROUTE_OWNED_SUBKEYS`), so a Settings page left open while a contact was removed cannot bring it back.
- **Verified account owner**: The user who paired their Telegram with the bot (the whitelist step or a pairing code) does not need to be manually re-added for proactive sends. The chat VAF reaches them on is only ever one of their own paired Telegram ids: the one they last wrote from when they paired two, else their first. An entry belongs to an account by its scope alone, and an entry or a lane without one is the local admin's (as the bot's own lane switch reads it), so a background lane that knows the scope but not the name still finds it, and a name never hands one account's pairing to another. A contact you allowed, a relay contact, somebody the open Inbound answered or a group chat never sets it, and another account's pairing is never yours, the admin's included (`messaging_connections.save_telegram_chat_id` refuses anything else). Released versions stored the chat of every sender the bot admitted; a stored chat that is not one of your paired ids is reset before VAF next writes to you, recorded once as the security event "Delivery chat corrected" (`owner_endpoint_reset`, see [USER_ISOLATION.md](../security/USER_ISOLATION.md#telegram)).
- **Front Office on Telegram**: with Front Office switched on for Telegram (Settings → Connections → Front Office; `channel_ingress_policy.telegram.open_to_new_senders`) everybody the owner has not decided about is answered in Front Office mode and a new sender is added to the owner's contact book with no decision on them; a person the owner blocked is still turned away. Because the bot is shared by every account, the enrolment works only while exactly one owner is on the whitelist. With Front Office off, the default, only a contact the owner set to **allowed** is answered, and everybody else is turned away. The whitelist and the relay whitelist are the owner's own pairing and are not affected.
- The whitelist is the OWNER's pairing: a number on it gets the full agent. Everybody else is answered only through Front Office, which is the bullet above: a contact you allowed, or, while Telegram Inbound is on and exactly one owner is on the whitelist, somebody you have not decided about. Anyone else is not answered at all (no queue task, no agent run), which keeps the abuse and amplification risk down; the message itself is kept in the channel store so you can read it in the Telegram window and through the inbox tools.
- Every drop at ingress is recorded in the channel's own inbound log (`telegram_inbound_<date>.log`, `whatsapp_inbound_<date>.log`, `discord_inbound_<date>.log`: one `REJECT` line per sender and throttle window, written with debug logging off too). It is not a security event: a stranger writing to the bot is the channel's everyday traffic, and the security log is for what is unprotected or attacked (pairing changes are recorded there, see [SECURITY_DASHBOARD.md](../security/SECURITY_DASHBOARD.md)). "Silently" means the sender gets no reply, not that the attempt goes unrecorded.
- RAG, memories, and user identity are scoped per user, same as in the Web UI, and what the agent learns inside a contact's chat is scoped to that chat on top (see the 15-message rule below).

### Session storage and memory compaction (15-message rule)

- **History:** Telegram chat history is stored in the same place as Web UI sessions: `~/.vaf/sessions/`. Each Telegram user has one session file: `telegram_<user_id>.json`. The dashboard conversation view reads from this.
- **Dashboard:** The Telegram window uses the shared channel layout (`web/components/connections/ChannelDashboardShell.tsx`, the same shell as WhatsApp and Discord): chats on the left with a badge (Full access for a paired VAF user, Relay for a relay contact, Read-only otherwise), the conversation in the middle, and a gear that opens the settings (bot and bridge state, the paired users, the relay list with **Invite a relay contact** (a one-time t.me link with Copy, the `/start <code>` command and Cancel, which withdraws the code; the card waits for the bot, reloads when the code is gone, and says in one line when no contact was added) and remove, plus the add by Telegram id for admins only (the dashboard's `can_add_by_id`), where each relay row also names its account, the activity chart, which shows a non-admin only the rows written under their own account). Strings live in `settings.telegramDashboard` and `settings.channelDashboard`. The `sessions` of `GET /api/telegram/dashboard` are the paired and relay entries plus the chats the message store holds; the count, the newest message (`last_preview`, `preview_from`) and the person's own state (`unread`, `waits`, `waits_reason`, `answered_by_agent`, `done`) are the store's, read through the same overview the inbox reads (see [INBOX.md](INBOX.md)); the activity log only seeds a chat the store never saw and feeds the chart. The window shows that state on every row (the unread pill, the Waits for you chip, Agent answered, Done), offers the "N waiting for you" button in the list header, and marks a chat read when it is opened.
- **Conversation view:** Selecting a chat in the dashboard sidebar shows the conversation inline (user and bot bubbles, oldest first, auto-scrolled to the newest message; `<think>` blocks are stripped since they are never sent to the channel). The search over chats sits at the top of the chat list (it matches names, previews and ids). A search field on the conversation header works like Ctrl+F over the chat: matches are highlighted, Enter / Shift+Enter (or the arrow buttons) jump between them, Escape clears the search. A non-admin sees the conversation only of a chat whose session belongs to their own account (`session_access_allowed`); a relay entry is no proof of that. The Memory Learning progress line is shown in the conversation footer for a chat whose session compacts: the Telegram route omits the counter for a relay contact (answered by nobody, never compacted), and the WhatsApp window shows it only for the owner's own chat.
- **After-15-messages rule:** The same **session compaction** as in the Web UI applies: every N **main-user** turns (default 15, configurable via `memory_compaction_interval`), the model is prompted to write durable memories into RAG. The prompt includes only **user and assistant messages** (no system or tool content). The count is **cumulative** (e.g. 4 today + 5 tomorrow = 9; at 15 total, compaction runs). Only role **user** (main user of that session) is counted; other participants (relay contacts, other bot users) have separate sessions. Memories are stored under the whitelist user's `user_scope_id`, so they appear in the same Memory graph and are used in later Web and Telegram chats. A **contact chat** the agent answers (Front Office contact, open conversation) compacts on the same interval into that chat's own memory namespace: the facts are about the contact and what was agreed with them, they appear in the Memory graph under one node per chat, they are read back only by turns inside that chat and by the WhatsApp Composer for that chat, and they are NOT used in the owner's Web or channel chats. Deleting the chat node on the Memory page removes them permanently. Relay contacts learn nowhere. Reply length: `memory_compaction_max_tokens` (default 4000). See [MEMORY_SYSTEM.md](../memory/MEMORY_SYSTEM.md#session-compaction-background).
- **Bounded history after compaction:** After each Telegram Memory Learning run, session history is trimmed to keep only the most recent user-turn window (aligned with `memory_compaction_interval`, default 15). This keeps dashboard history bounded and avoids unbounded growth of Telegram session files.
- **Progress display:** The dashboard counter reflects the **current cycle progress** (resets to `0 / interval` after each Memory Learning) while still showing the last compaction checkpoint turn.

### Configuration

Stored in your VAF config (locally). The bot token is not part of it: it lives in the
encrypted key ring (`vaf/core/channel_secrets.py`); a `bot_token` written into this block by
hand is moved there on the next read.

```json
{
  "telegram_config": {
    "verified": true,
    "enabled": true,
    "whitelist": [
      {
        "telegram_user_id": "123456789",
        "telegram_username": "your_username",
        "user_scope_id": "uuid-from-auth",
        "vaf_username": "your_vaf_username"
      }
    ]
  }
}
```

Global options (top-level in config):

| Option | Default | Description |
|--------|--------|-------------|
| `telegram_idle_timeout` | 120 | Seconds to keep the model loaded after the last Telegram prompt when there are no Web connections. |
| `telegram_debounce_seconds` | 5 | Seconds to wait for follow-up messages in the same chat before sending the combined text as one prompt. Minimum 1. |

### Requirements

- Python package: `python-telegram-bot` (v21+)
- Install via: `pip install python-telegram-bot`

### Troubleshooting

- **No reply for a non-whitelisted Telegram account**: Expected behavior. Unauthorized traffic is not answered by design; the messages are still stored for you to read.
- **No reply for a whitelisted account**: Ensure the bridge is running (Settings → Connections, the admin's Telegram toggle on; another user's toggle does not start the bot). After a VAF restart, the bridge auto-starts if Telegram is enabled.
- **High unauthorized traffic**: Unauthorized drops are logged with per-user throttling to avoid log amplification under spam/flood attempts, into the channel's inbound log (`telegram_inbound_<date>.log`), which is written with debug logging off too. The sender sees nothing; the owner reads the kept message in the Telegram window and the inbox.
- **Telegram reconnects after restart even after Disconnect**: Disconnect stops the bridge, removes the bot token from the key ring and removes `telegram_config` from the saved config (`DELETE /api/config/channels/telegram/credentials`), so there is nothing left to start from after a restart. If it still reconnects, run `vaf secure status`: it names a bot token still sitting in config.json, which would be picked up again on the next read.

## WhatsApp Integration

For full technical documentation (architecture, voice flow, configuration, troubleshooting), see [WHATSAPP_INTEGRATION.md](WHATSAPP_INTEGRATION.md).

### Features

- **The linked account is the agent's number**: The account you scan the QR code with becomes your agent's own WhatsApp number. The agent writes to contacts and other people from it; nobody chats with the agent from that phone (its own chat is dropped). Link a spare phone or the company number, not the phone you chat from.
- **Your own number is optional**: Register the number you chat from (wizard step two, or the dashboard) and the agent can reach you on WhatsApp; messages from it get the full agent, like Telegram. Without it the agent is outbound only. An admin may register the number for another account in the dashboard by typing that account's user name.
- **Answer read-only chats yourself**: a chat the agent does not answer (a sender nobody allowed, or the whole channel with `inbound_to_agent` off) has a compose box under the conversation that sends from the agent's number, and the Composer beside it drafts into that box in the tone this number writes in, knowing what the agent learned in that chat if it ever answered there. Your own message changes nothing for the agent: it answers where it is allowed to, and writing to somebody by hand is not a permission. Details in [WHATSAPP_INTEGRATION.md](WHATSAPP_INTEGRATION.md#dashboard).
- **Per-user isolation**: Each VAF user links their own account. Credentials are stored in `~/.vaf/users/<username>/whatsapp/`. Other users cannot see or use your WhatsApp; there is no shared credential set.
- **QR link**: Scan a QR code with WhatsApp (Linked Devices) to link your phone.
- **Who is answered**: the registered main-user number (full chat), every contact you set to **allowed** (on every channel where you have their address, whatever the switch says), and, while Front Office is switched on for WhatsApp in Connections (`channel_ingress_policy.whatsapp.open_to_new_senders`, off by default), everybody you have not decided about, who is then added to the contact book. A contact you **blocked** is answered nowhere. See [WHATSAPP_INTEGRATION.md](WHATSAPP_INTEGRATION.md#roles-the-linked-account-is-the-agent).
- **Read-only for everyone else**: Messages from other numbers are stored for you (the dashboard lists the chat as read-only, the inbox tools read it) and recorded in the channel's inbound log; the agent never answers them. The same rule holds for Telegram (any sender) and Discord (DMs; guild chatter is not kept): the ingress policy decides who is answered, not what you may read on your own bot.
- **Node.js required**: Uses Baileys via a Node subprocess. Its dependencies are installed from the lockfile automatically on the first start (and by `vaf update`); nothing to run by hand.
- **Agent tools**: `inbox` (channel `whatsapp`), `find_whatsapp_messages`, `read_whatsapp_chat` list/search/read chats. **`send_whatsapp`** sends text, voice messages, or **documents (PDF, etc.)** to the user – WhatsApp as a channel where the bot can send the user content. `whatsapp_call` is a placeholder (not implemented).
- **Voice (TTS/STT)**: Incoming voice messages are downloaded, transcribed via Whisper STT (speech_stt_docker_url, default localhost:5003), and passed as text to the agent. When the user sends a voice message, replies can automatically be sent as voice (TTS) in the detected language. The agent can also explicitly send voice via `send_whatsapp(voice_lang="de")` or `send_telegram(voice_lang="de")`.

#### WhatsApp as send-only channel (optional)

If you want WhatsApp only as a place **where the bot can send you things** (audio, reports, notes, PDFs) and **not** as a two-way chat (incoming messages do not trigger the agent), set **`inbound_to_agent`** to `false` in `whatsapp_config`. The user remains linked and reachable; the bot can still use `send_whatsapp` to send you content. Incoming WhatsApp messages are no longer enqueued to the agent.

#### Agent WhatsApp tools (inbox, find_whatsapp_messages, read_whatsapp_chat, send_whatsapp)

| Tool | Purpose | When to use |
|------|---------|-------------|
| `inbox` | Every conversation across every channel, newest first, with unread and who waits; `channel="whatsapp"` narrows it (see [INBOX.md](INBOX.md)). Returns chat_id, name, last activity. Use `find_whatsapp_messages` to search; `read_whatsapp_chat` to read a chat. | User asks "list WhatsApp chats" or "show my WhatsApp conversations". |
| `find_whatsapp_messages` | Search messages by query (matches body, chat name, sender). Optional `chat_id` to limit to one chat. | User asks "find messages from Alice" or "what did X say in WhatsApp" → find_whatsapp_messages(query="Alice"). |
| `read_whatsapp_chat` | Read messages from a chat (`chat_id`, `limit`). Use chat_id from the inbox or find_whatsapp_messages. | read_whatsapp_chat(chat_id="+49...") for full thread. |
| `send_whatsapp` | Send text, voice message (`voice_lang`), or **document** (`file_path` to PDF, DOCX, etc., up to 100 MiB). Use when the user asks for a report, notes, or PDF via WhatsApp. | User asks to receive something via WhatsApp (text, voice, or document); use `file_path` for PDFs/reports. |

### Setup

1. Install Node.js (20 or newer, with npm); the installers do this. The bridge installs its own dependencies on first start.
2. Go to **Settings → Connections**
3. Click **Connect** on WhatsApp
4. Scan the QR code with WhatsApp on your phone (Linked Devices)
5. The wizard shows the linked account as your agent's number. Optionally register **your own** number (the one you chat from); the agent's own number is refused there.
6. Turn the connection **on**; the bridge starts automatically when enabled.

### WhatsApp Dashboard

The WhatsApp window (Settings → Connections → WhatsApp) is laid out like the mail client: chats on the left with a badge saying who each one is to the agent (Owner, Contact, Assign number, Read-only, the lane's own answer), the active conversation in the middle, and a gear that opens the settings (agent number, your own number, who else may write, reply window, activity). Details in [WHATSAPP_INTEGRATION.md](WHATSAPP_INTEGRATION.md#dashboard).

- **Connection status** (dot next to the agent number): Green = WhatsApp connected, amber = your account's WhatsApp is running but not connected, gray = your account's WhatsApp is not started. `running` in the status is your own account's connection, not the whole bridge.
- **Refresh**: Refreshes the chat list and re-checks the connection (ping/pong with the Node bridge); starts your own account's process when it is switched on but not running.
- **Who starts and stops what**: an admin's Start, Stop and Restart act on the whole bridge (an admin's Start also starts any switched-on account that has no process yet); anybody else's act on their own account's process only, and a newly linked account's process starts as soon as it is switched on, without restarting anybody else's ([details](WHATSAPP_INTEGRATION.md#who-starts-and-stops-what)). Each account's switch is its own: the toggle in Connections (`PUT /api/whatsapp/switch`) writes the caller's own switch and starts or stops the caller's own process, admins included. The global `whatsapp_config.enabled` is the local admin's own switch and gates nobody else's.
- **Reconnection**: Every two minutes VAF reconnects each account whose connection has been down for 90 seconds (its own process is restarted with stored credentials, nobody else's), at most three times in a row; a connection you stopped stays stopped, and a WhatsApp that crashed is brought back up to three times. If yours still stays disconnected (amber), use "Restart WhatsApp" in the dashboard, or switch WhatsApp off and on again in Settings → Connections; wait 20–30 seconds, then refresh.
- **send_whatsapp** now verifies delivery: The tool waits for confirmation from the Node bridge. If the message fails (e.g. "WhatsApp not connected"), the agent receives an error instead of a fake success.

### Configuration

```json
{
  "whatsapp_config": {
    "enabled": true,
    "inbound_to_agent": true,
    "whitelist": [
      {
        "phone_number": "+49123456789",
        "user_scope_id": "uuid-from-auth",
        "vaf_username": "your_vaf_username"
      }
    ]
  }
}
```

- **`inbound_to_agent`** (default `true`): When `true`, incoming WhatsApp messages are enqueued and the agent replies (two-way chat). When `false`, WhatsApp is send-only: the bot can send you content (text, voice, documents), but incoming messages do **not** trigger the agent. The user stays reachable; only the direction "user → agent" is disabled. Off stops every sender, so an open Inbound switch answers nobody on WhatsApp while it is off, and the inbox rows and the WhatsApp window say so (`messaging_connections.whatsapp_inbound_to_agent` is the one reader of the key; `front_office_open("whatsapp")` folds it in).
- **`whitelist`**, **`lid_to_e164`**, **`lid_to_e164_by_scope`** and **`lid_learned_by_scope`** change only through the dashboard's add, remove and LID-assign routes and the bridge; a settings save never changes them (`Config.ROUTE_OWNED_SUBKEYS`), so a Settings page left open while a number was removed cannot bring it back. `lid_to_e164` is the shared LID map every account's bridge reads: an admin's **Assign number** and an admin's own bridge (when WhatsApp supplies a LID's number) write it. Anybody else's assignment goes into `lid_to_e164_by_scope[<their scope>]` and what their bridge learned into `lid_learned_by_scope[<their scope>]`, both read by their own lane only ([Who may bind a LID chat](WHATSAPP_INTEGRATION.md#who-may-bind-a-lid-chat)). A non-admin's whitelist remove takes only their own entry; for any other number the answer is the same, whether another account registered it or nobody did.

### Troubleshooting

- **QR/Link debugging**: Wa-bridge stderr (including all `connection.update` events) is logged to `whatsapp_qr_<date>.log`. After QR scan: WhatsApp disconnects with 515/516 → wa-bridge creates a new socket with stored credentials → `open`. If "logging in" stays stuck on the phone, it's often the computer (network/firewall).
- **"Node.js not found"** or **"WhatsApp needs Node.js 20 or newer; this machine runs ..."**: Install a current Node.js and start WhatsApp again.
- **"WhatsApp bridge dependency install failed"**: npm is missing, offline, or `vaf/whatsapp_node/` is not writable; `whatsapp_qr_<date>.log` (`[deps] ...`) has the npm output. Offline: connect the network and start WhatsApp again. Fallback: run `npm ci --omit=dev` there by hand.
- **Black terminal / no QR code**: Install Node.js 20+ (with npm) and restart VAF; the bridge installs its dependencies itself.
- **No reply**: Ensure the bridge is running (Settings → Connections, WhatsApp toggle on) and that you are writing from your registered number, not from the agent's phone (its own chat is dropped: `SELF_CHAT dropped` in `whatsapp_inbound_<date>.log`).
- **Running, not connected to WhatsApp** (amber): Node is running but Baileys socket is not `open`. **Causes:** (1) Still connecting – wait 10–30 s and Refresh. (2) Session invalid (401/device_removed) – **Reset & get new QR**, scan again. (3) 515/516 – wait or **Restart WhatsApp**. (4) Network/firewall – test [web.whatsapp.com](https://web.whatsapp.com), disable VPN. **Diagnosis:** Open `whatsapp_qr_<date>.log`. If you see **`Bad MAC`** or **`Failed to decrypt message with any known session`**, the session keys are broken → **Reset & new QR**. Otherwise search for `connection=close status=<code>`: 401 → Reset; 515/516 → wait or restart. VAF also reconnects each account whose connection stays down, at most three times in a row.
- **Auto-disconnect on session expiry**: When an account's process needs a new QR (session invalid) but cannot display it, VAF stops that account's process and nobody else's and changes no switch: the WhatsApp window then says the connection is switched on but not running, and to link again if the session expired. OpenClaw has the same constraint (Baileys session can expire); they use `clawdbot channels login` to re-pair. We use Reset in the UI.
- **Restart doesn't help**: If "Restart WhatsApp" keeps showing amber (not connected) after 20–30 seconds:
  - **1. Reset and new QR**: The session may be invalid. Settings → Connections → WhatsApp → Reset & get new QR code. Scan with your phone; wait for "Linked".
  - **2. Check logs**: Open `whatsapp_qr_<date>.log`. Look for `connection.update: connection=close` and the status code (401, 515, etc.). 401/device_removed → Reset; 515/516 → wait, Baileys auto-reconnects.
  - **3. Network**: Test [web.whatsapp.com](https://web.whatsapp.com) in a browser on the same PC. If that fails, the issue is network/firewall. Disable VPN; try a different network.
  - **4. VPS/server**: Some server IPs are blocked by WhatsApp. A home/office PC often works better.
- **send_whatsapp reports success but no message on phone**:
  - Check `whatsapp_reply_<date>.log`: Look for `SENDER ok` (message was sent to Node) or `DROPPED process_not_running` / `ERROR` (send failed).
  - **Phone number format**: Whitelist must use E.164 (e.g. `+491761234567`), not `0176...`. Wrong format → wrong JID → message may not reach you.
  - **Bridge/Process**: Settings → Connections → WhatsApp → Stop, then Start. Ensure "Linked" and QR was scanned successfully.
- **Messaging the agent's own number from its own phone does nothing**: by design. The linked account is the agent; write from your registered number instead. `whatsapp_inbound_<date>.log` shows `ACCEPT reason=explicit_pair`, `DEBOUNCE_FLUSH`, `HEADLESS processing` for a processed message and `SELF_CHAT dropped` or `REJECT` for a filtered one.
- **A reply from someone the agent wrote to is not answered**: that is the rule, not a fault. Writing to somebody never opened a door, and the 72 hour reply window that used to open one is gone (it answered people on channels the owner had closed). Set the person to **allowed** in the contact book, or switch Inbound on for that channel.
- **Contact with Front Office doesn't get a reply**:
  - **Inbound off is not the whole answer**: a contact set to **allowed** is answered with Inbound off; a contact set to **blocked** is answered with Inbound on. Only people you have not decided about depend on the switch, and the hint under the control in the contact book says which case you are looking at.
  - The contact must have their **WhatsApp number** in the contact's **Channels** (phone/WhatsApp, E.164 e.g. +491701234567). Add it in Settings → Connections → Contacts → select the contact → **Add channel** in the Channels card (opens the edit form with the channels editor).
  - **Diagnose:** Check `whatsapp_qr_<date>.log` for `[inbound] MESSAGE`, `[inbound] REJECT` (with `reason=` and `access=`, the latter being `allowed`, `denied` or `undecided`), or `[inbound] ACCEPT` / `[inbound] ENQUEUED`. Python also logs received event types (`[Python] got type='message'`) and JSON decode or read-loop errors in the same file. If you see "voice downloaded" but no `[inbound]` or `[Python] got type='message'` lines, restart the **full VAF application** (not only the bridge), then try again. See [WHATSAPP_INTEGRATION.md](WHATSAPP_INTEGRATION.md#diagnostic-logs-whatsapp_qr_datelog) for a full list of diagnostic lines.
- **Few or no chats visible**: VAF uses WhatsApp as a linked device (like WhatsApp Web). WhatsApp decides how many chats to sync – often few or none. The chat list fills when someone messages you (`chats.upsert`). **Diagnosis**: `GET /api/whatsapp/dashboard/debug` shows `raw_chats_count`; if 0, Baileys has no chat list. **Tips**: Restart WhatsApp, wait 30–60 s, open dashboard, click Refresh; check wa-bridge stderr for `messaging-history.set: X chats`.
- **Code 515 ("restart required")**: Common shortly after QR scan. Baileys reconnects automatically – wait 10–20 seconds, no reset needed.
- **Loading ~30 seconds, then error**: The problem is on the **VAF machine** (not the phone). The machine cannot establish a stable connection to WhatsApp servers. Test: Open [web.whatsapp.com](https://web.whatsapp.com) in a browser on the same PC. If that also fails, the issue is network/firewall.
- **401 / device_removed**: Often the issue is on the **VAF machine**:
  - **VPN**: Disable VPN on the PC and try again.
  - **Network**: VPS/server IPs can be blocked by WhatsApp. A home/office PC with normal internet often works better.
  - **Wait**: After several failures, wait 24 hours, then try again.
  - **Other network**: Test VAF on a different machine/network.
  - After each failure: Click "Reset & get new QR code" before scanning again.
- **Verification timeout**: Send the exact 6-digit code to the bot in a **private chat** (DM).

## Contacts

Contacts provide a **central list** of people with **channel IDs** (WhatsApp, Telegram, Discord, email), a **personal file** per contact (language, how to address, birthday, notes, company, role, tags, status) and, in the Contacts window, one **timeline** of everything the stores hold about the person (messages, mails, notes, events). In your own chat the agent can resolve a name (e.g. “Max”) to that contact’s channels and then use the usual read/find tools (e.g. “Has Max written to me?” → `get_contact(name="Max")` then `read_whatsapp_chat` or `find_mail`); a Front Office turn has none of these tools, only `contact_history`, which reads the one person it is answering across every channel (see [FRONT_OFFICE.md](../agents/FRONT_OFFICE.md#tool-restriction)): the contact is the hub, so Bob asking on WhatsApp about the mail he sent is answered from Bob's own mail. Once Inbound (the Front Office) is switched on for a channel (Settings → Connections → Inbound, the card under Contacts), everybody you have not decided about is answered there by your assistant (on mail: everyone your mail provider verified as the sender, and by default as a draft you approve first, see [FRONT_OFFICE.md](../agents/FRONT_OFFICE.md#mail)), and **Let the agent reply** is the per-person control that overrules the switch in both directions; the assistant handles them in your context (like a front office for you), not as a separate user account.

### Channel links (WhatsApp today)

The contact book is the one place the agent finds a person, so a messaging channel folds what it knows about people into it (`contacts_store.sync_channel_contacts`, called by the WhatsApp bridge on every chat-list update, throttled to once a minute per user, and for each accepted inbound message that carries a name):

- Only **direct chats with a phone number and a name WhatsApp shows** qualify (the phone's address-book name, a business name, or the name the person set for themselves). Groups, newsletters, broadcasts, unresolved LIDs and number-only chats are left out: a bare number is a chat, not a contact.
- The number is matched against every phone/WhatsApp channel value of every contact (canonical digits, so `0152...` and `+49152...` are one number). A match records the link on that contact; the contact's own name is replaced only when it was empty or was itself a number.
- No match **creates the contact** with the WhatsApp name and the number as a `whatsapp` channel.
- **The sync never decides anything about a person.** Whether the agent may answer for somebody is the user's own answer in the contact book, not something a chat list decides, so a synced record carries no decision at all. That is also why a record without one means "nobody decided" and never "blocked": reading it as a refusal would silence every person the channel sync had ever named.

The link is stored as `links.whatsapp = {endpoint, display_name, last_seen_ts, linked_at}`. The Contacts window shows the channel icons in the list row together with the relative time of the newest `last_seen_ts` over every link (the default sort order of the list), "Last contact" in the Key figures card, the WhatsApp messages themselves in the activity timeline, and a "Contact added, imported from WhatsApp" entry at the bottom of that timeline when the sync created the record (`linked_at`, see the **Added** field below). `get_contact` reports the link to the agent as `Linked via whatsapp, last contact <date>` plus `(shown there as <name>)` when the WhatsApp name differs from the contact's. Further channels hang their own key under `links` the same way, but only a real one-to-one conversation may create a contact: mail and Telegram are deliberately not synced automatically, because a mailbox or a bot list would import newsletters, notification senders and bots as people. The one exception is the same on every channel: a sender the open Front Office answers is enrolled as a contact with NO decision on the record (on mail only a person the provider verified and the machine-mail rule let through, never a newsletter). The open channel is what answers them, so closing it closes it for them again, and the record is where the owner allows or blocks them for good.

### Personal file fields

All optional. Every label in the Contacts window follows the UI language (`settings.contactsDashboard` in the message catalogues; German is the master).

| Field | Description |
|-------|-------------|
| **Preferred language** | e.g. `de`, `en` |
| **How to address** | e.g. “du”, “Sie”, “First name only” |
| **Birthday** | MM-DD or ISO date |
| **Notes** | Free-form text |
| **Company** | `company`: the company or organisation the person belongs to; shown under the name in the detail header (`company · role`) and in the list row. |
| **Role** | `role`: the person's role or job title. |
| **Tags** | `tags`: a list of free labels. Whatever arrives (a list from the window and the routes, a comma-separated string from the agent tools) is normalised by `contacts_store._normalize_tags` the same way: whitespace collapsed, empty entries dropped, duplicates removed case-insensitively keeping the first spelling, at most 40 characters per tag and 20 tags per contact; `null` or anything that is not a list or string stores an empty list, never `None`, so every reader may iterate the field. The search box matches tags, `list_contacts(tag=...)` filters by one; every tag in use is offered as a suggestion, most frequent first (`GET /api/contacts/tags/values`). |
| **Source** | `source`: who created the record: `manual` from the window, `agent` from `create_contact`, or the channel name when a sync created it (`whatsapp`). |
| **Added** | `created_at`: when the record was created. Records from before these two fields existed carry neither; for them `contacts_store.contact_created` takes the date and the source from the OLDEST channel link (`links[<channel>].linked_at`, that channel as source), so every contact in the book shows an "added" date: in the window's File card ("Source: WhatsApp, since <date>"), in the `Added: YYYY-MM-DD (<source>)` line of `get_contact`, as the `created` field of the overview and as the "Contact added" entry that closes the timeline. |
| **Let the agent reply** (`assistant_access`) | One switch, showing whether the agent answers this person right now. **On** means either you allowed them, and then the agent answers on every channel where you have their address even with that channel's Inbound off, or nobody decided and that channel's Inbound stands open, which the line under the switch says. **Off** means either you blocked them, and then the agent answers them nowhere even with Inbound on, or nobody decided and their channels are shut. Switching it off writes a refusal, so it holds when a channel opens later; a new or synced record starts with no decision and follows its channel until you touch the switch. The assistant processes them in your context (like a front office for you), not as a separate user. |
| **Status** | A free label for the relationship (`lead`, `in_contact`, `customer`, `archived` are the suggestions; anything typed once is offered afterwards). The list can be filtered by it, `list_contacts(status=...)` too. |
| **Notes log** | `notes_log`: dated entries with their author (`user` from the dashboard, `agent` from `update_contact(add_note=...)`), e.g. "interested in feature X", "follow up next week". The free-form `notes` field stays for the standing description. |
| **Events** | The contact's appointments are events of the user's calendar linked to the contact (`contact_ids`), added from the dashboard (with a reminder) or `update_contact(add_event_title=..., add_event_when=...)`; times are read in the user's timezone (`vaf.core.user_time`). `contact_events` reads them back in the record's old shape; a record's legacy `events` list is moved into the calendar the first time the scope's calendar is opened. Upcoming calendar events that mention the contact's name or address without being linked are shown next to them, from the same store. See [CALENDAR_INTEGRATION.md](CALENDAR_INTEGRATION.md). |

**Record-internal versus cross-store.** Status, tags, company, role and notes live inside the contact record, so they are isolated exactly like the record: one `contacts.json` per username or scope (see [USER_ISOLATION.md](../security/USER_ISOLATION.md)), and none of the record-internal functions (`contact_summary`, `contact_self_view`, the notes helpers) reads another file; the appointments are events of the user's calendar linked to the contact, read through `contact_events`, which opens nothing when the scope has no calendar. The Contacts window additionally shows **cross-store glances**: live reads of the SAME user's other stores, keyed by the same username and scope that picks the contacts file, never stored and best-effort by design (each source sits in its own try/except, a missing store answers nothing and is never created, so opening a contact materialises no database):

- `GET /api/contacts/{id}/timeline?limit=50&cursor=...&kinds=message,mail,note,event,created` (`contacts_store.contact_timeline`): one newest-first list of the stored messages per channel endpoint (WhatsApp keyed by `+<digits>` plus any `@lid` jid the caller's LID map resolves to the same number: the shared `lid_to_e164` overlaid with the caller's own `lid_to_e164_by_scope` entry, `contacts_store.whatsapp_lid_map`; a message reached under both keys is listed once, Telegram by numeric chat id, Discord by user id; deleted tombstones skipped), the mails per address, the record's dated notes, the contact's appointments from the calendar (placed at the moment they were created, `ref.when_ts` is the appointment) and its creation. Each item carries `kind`, `ts`, `channel`, `direction` (`in`/`out`), `title`, `body`, `source` and a `ref` (`chat_id` for a message, so the window can jump into the chat; `note_id`; `event_id`; the mail keys). `kinds` narrows the sources (the window's tabs), so a notes-only view opens no message store. Paging is by an opaque `cursor`, the sort key `(ts, kind, id)` of the last item shown: every source is asked for `limit + 1` rows at or before that timestamp (inclusive, so a second shared by several items is never skipped), the merge drops what sorts at or above the cursor, and `next_cursor` is set while more remains. `limit` is clamped to 1..200. A lane that takes longer than ten seconds answers an empty page marked `timed_out: true` instead of blocking the window.
- `GET /api/contacts/{id}/overview` (`contact_summary` over `contact_events` plus `contact_calendar_events`: status, last contact over every channel link, the contact's appointments as `events`, `upcoming_events` and `next_event`, newest notes, and the calendar events that mention the contact without being linked to it) also carries `stats` (`contact_activity_stats`: message count, how many left the agent's side, the oldest STORED and the newest message, per channel; the oldest stored message is not the first contact ever, because WhatsApp history loads on demand), `endpoints` (`contact_endpoints`: the store keys per channel, the value the window hands to a chat window) and `created` (`contact_created`, see the **Added** field).
- Two named boundaries of the glances: the mail lane reads the v2 store (`mail.db`: the address as a complete mailbox in From, To or Cc, parsed from the headers with `vaf/mail/addressing.header_addresses`, so `ann@example.com` never matches `joann@example.com`; Junk, Trash and Drafts left out; direction from the headers and the Sent folder) and, for a legacy per-username user (username set, no scope), only the legacy `email_sync.db`, which is INBOX-only and therefore inbound-only (`vaf/mail/tool_bridge.messages_for_address_merged`); and Discord rows are written under the literal admin identity, so the Discord lane runs for the local admin only. A v2 store that cannot be read is logged and the legacy rows still answer, the same degradation the mailbox listing has. A message item's `id` is `<channel>:<store key>:<message_id>`, so two messages in the same second are two items and two page keys.

Notes and events are added and removed through `POST/DELETE /api/contacts/{id}/notes[/{note_id}]` and `.../events[/{event_id}]`; status, tags, company and role through `PATCH /api/contacts/{id}`. Several contacts at once: `POST /api/contacts/bulk` with `{ids, status?, add_tags?, remove_tags?}` answers `{"updated": n}` (a `status` left out is unchanged, `null` or `""` clears it), `POST /api/contacts/bulk/delete` with `{ids}` answers `{"deleted": n}`; both are POST so nothing collides with `PATCH /{contact_id}`, and ids that are not in the caller's own file are ignored. Suggestions come from `GET /api/contacts/statuses/values` (the four defaults plus every status in use) and `GET /api/contacts/tags/values` (every tag in use, most frequent first), both as `{"values": [...]}`. Every route takes its identity from the authenticated caller.

### Where to manage contacts

**Settings → Connections → Contacts** (gear icon) opens the Contacts window (`web/components/connections/ContactsDashboard.tsx`), a wide two-pane window (`max-w-[95vw] h-[90vh]`; on a phone the list sits above the detail, see [MOBILE_UI.md](../web-ui/MOBILE_UI.md)):

- **List column**: a search over name, company, role, tags, every channel value and the names the channels show; status chips with counts (**All**, one chip per status in use, **No status**); a sort toggle (last contact over every channel link by default, or name); rows with an initials avatar, name, a green dot for a contact who can reach the agent, the status pill, the company or the "last contact via <channel>" line, the relative time and the channel icons. A checkbox appears on hover; any selection shows the **bulk bar** (`{n} selected`, a status select that also offers **No status**, a tag input with suggestions, **Apply**, **Delete selected** behind a confirmation dialog, deselect) which calls `POST /api/contacts/bulk` and `POST /api/contacts/bulk/delete`.
- **Detail header**: avatar, name, `company · role`, the status (click to type, suggestions from the known values), the tag chips (remove, **Add tag** inline), the actions **Open WhatsApp chat** / **Open Telegram chat** (shown when the overview's `endpoints` carry a key for that channel: the Contacts window closes and the channel dashboard opens on that chat; when the dashboard has no stored chat under that key it selects its first chat and says "No chat is stored here for this contact"), **Note** (focuses the composer), **Event** (opens the inline event form), a menu with **Edit** and **Delete contact**, and the **Let the agent reply** switch with a one-line hint naming what made it so: you allowed this person, you blocked them, or nobody decided and their channel's Inbound is open or shut. The switch shows the effect rather than the word on the record, so the server folds the two (`contacts_store.assistant_reach`) and the row carries `assistant_answers` with its reason; the browser never folds it, because it only has the policy flag and the flag is not the whole door. Switching it on asks once, in the same dialog the WhatsApp dashboard uses, whether the agent may answer this person in Front Office mode; switching it off asks nothing and writes a refusal.
- **Activity** card: tabs **All**, **Messages**, **Notes**, **Events**, **Emails** with counts (messages from `stats`, notes and events from the record, mails as loaded), a note composer (Enter saves), and the timeline grouped by day (Today, Yesterday, then the date) with an icon per kind: message bubbles (green when sent from the agent's side) with **Open in chat**, mails with subject and snippet, notes with author and a remove button behind a confirmation, "Event added" entries, and the "Contact added" entry at the very end (imported from a channel, or by you or the agent). **Load older entries** at the bottom follows `next_cursor`. A tab change reloads the timeline with `kinds=`; a failed or timed-out load says so instead of showing an empty list.
- **Right cards**: **Channels** (icon, label, value, copy to clipboard; **Add channel** opens the edit form), **File** (company, role, language, how to address, birthday with "in N days", the source with "since <date>", the free-form notes; **Edit** opens the form), **Upcoming** (own events with a remove button, calendar events that mention the person marked "From your calendar", an inline add form, past events folded away) and **Key figures** (messages, of which from the agent, oldest stored message, last contact; a hyphen where there is no figure).
- **Edit form** (**Add contact** in the header, **Edit** in the menu or a card): name, the channels editor (WhatsApp, phone, Telegram, email, Discord; a phone number counts as WhatsApp once the contact may write to the agent), company, role, tags as a comma-separated field with suggestions and the personal file fields. Whether the person may reach the agent is switched only in the detail header, behind its confirmation; a new record starts closed. A create or update that fails is reported in the form's footer next to the save button, and the form stays open with the typed values.
- Escape steps back one level through the shared registry (see [WEB_UI.md](../web-ui/WEB_UI.md), Escape): a confirmation dialog, then the edit form, then an open inline editor or menu, then the window.

### Front Office behaviour

**What the agent sends on your own chat turn waits for you.** A WhatsApp message the agent
addresses to an explicit number (`send_whatsapp(to_phone=...)`, the only messenger call that can
reach a stranger) is parked as a draft when
you ordered it in the web chat, the turn ends there, and a card in the conversation sends, edits or discards it. `send_telegram`
and `send_discord` are deliberately NOT parked: their parameters carry no recipient at all, so
they reach your own endpoint, and holding one would ask you to approve a message to yourself.
Nothing that runs unattended is held: automations, workflow steps, channel turns, Front Office
answers and a timer the person scheduled (which fires later under the source of the chat it
belongs to) all send as before. The decision lives in
[`vaf/core/outbound_hold.py`](../../vaf/core/outbound_hold.py), the switch is `outward_send_hold`, and the parked call is stored as a CALL rather than as an outbound
message row, because an outbound row is a message that left, and nothing has left yet.

When somebody the agent may answer sends a message (via WhatsApp, Telegram, a Discord direct message or, verified by the mail provider, by mail) - a contact you set to **allowed**, or anybody you have not decided about while that channel's Inbound is on - the agent responds in **Front Office** mode: it uses a dedicated system prompt (role + anti-prompt-injection) and a restricted tool set so the contact cannot abuse the system. **The bot replies directly** to the contact on WhatsApp, Telegram and Discord, and on mail as a draft you approve first unless you switch the mail channel to send at once; the config key `front_office_contact_reply_require_approval` exists but is not read by any code at the moment (see [FRONT_OFFICE.md](../agents/FRONT_OFFICE.md), Reply approval). See [FRONT_OFFICE.md](../agents/FRONT_OFFICE.md) for when it activates, which tools are allowed, and how to override the anti-injection text.

**Settings → Connections → Inbound** (the Front Office in the UI). The card right under Contacts (admin only, because the policy behind its switch is an instance-wide key) shows whether Inbound is on and how many contacts may reach the agent on every channel; the gear opens the Inbound window. The window owns a switch **per channel** (WhatsApp, Telegram, Discord, E-Mail): on means everybody you have not decided about is answered there in Front Office mode, and a new sender is added to the book with no decision on them. The switch grants nobody and writes nothing into the contact book, so switching it off leaves no permissions behind; one person is kept out for good by switching **Let the agent reply** off for them in the channel window or the contact book, and one person is answered whatever the channel says by switching it on. Switching on asks once, the way allowing a single contact does; a note says when a channel is not connected or WhatsApp forwards nothing to the agent. The window also holds the owner's **instructions** for those turns and the **knowledge**: documents learned into the Front Office lane of the memory store, which only a contact's turn reads, with the switch that lets those turns also read the owner's general memory (off by default). Routes and the framework half are described in [FRONT_OFFICE.md](../agents/FRONT_OFFICE.md#the-front-office-window-in-connections); every change of the switch is a `front_office_changed` security event per channel (see [SECURITY_DASHBOARD.md](../security/SECURITY_DASHBOARD.md)).

### Agent tools and user identity

- Contact tools (`list_contacts`, `get_contact`, `create_contact`, `update_contact`, `delete_contact`) use the same user identity (username and user_scope_id) as the current Web UI or bridge session. Storage and lookup walk the caller's own scope and username paths, so contacts are found whether they were saved by scope (e.g. JWT user) or by username; the local admin's book (`data_dir/contacts.json`) is a candidate for the local admin only and never a fallback for another user, so a tenant with no or an empty contacts file reads an empty book, not the admin's. An older book saved by name can lie under the name without dots, spaces and other signs; it is read only while no other account's name has that form (`account_names.readable_folder`). Scope/UUID format is normalized so different string representations of the same user resolve to the same contact list.
- **`list_contacts(status=..., tag=...)`**: Returns all contacts with name (status in brackets when set), **contact_id**, channels and `Tags: a, b` when set; `status` narrows the list to one label, `tag` to the contacts carrying that tag (case-insensitive). Use when the user asks who is in their contact list. The **contact_id** is required for `update_contact` and `delete_contact`.
- **`get_contact(name="...")`**: Returns one contact’s **contact_id**, channel IDs, personal file, company, role, tags, `Added: YYYY-MM-DD (<source>)`, status, last contact over any channel link, upcoming events, the newest notes, the channel links and, as `Recent activity (newest first)`, up to five of the newest stored messages and mails with this person (`contact_timeline(limit=5, kinds={message, mail})`, each as `YYYY-MM-DD HH:MM <channel> in|out: <text>`). If multiple contacts share the same name, the tool returns all of them with their contact_ids and instructs the agent to ask the user which one they mean before any update or delete.
- **`create_contact`**: Create a contact (required: name; optional: email, whatsapp_phone, telegram_username, preferred_language, how_to_address, birthday, notes, `assistant_access` (`allowed` or `denied`; left out, nobody has decided), company, role, tags as a comma-separated string). The record is stamped `source: agent`. Returns the new contact with contact_id.
- **`update_contact(contact_id, ...)`**: Update a contact by **contact_id** (from list_contacts or get_contact). Optional fields: name, email, whatsapp_phone, telegram_username, preferred_language, how_to_address, birthday, notes, `assistant_access` (`allowed`, `denied` or `undecided`), status, company, role, tags (a comma-separated string that REPLACES the current tags; an empty string clears them); `add_note` appends a dated note (author `agent`), `add_event_title` + `add_event_when` attach a dated event. `get_contact` reports status, last contact, upcoming events and the newest notes, so the agent finds everything about a person in one place.
- **`delete_contact(contact_id)`**: Delete a contact by **contact_id**.

**Same name (disambiguation):** Multiple contacts can have the same display name (e.g. two “Max”). The agent must never guess which one the user means for update or delete. When `get_contact(name)` returns multiple matches, the agent tells the user “There are multiple contacts named [X]”, lists them (contact_id and a short label such as phone or email), and asks which one to update or delete. Only after the user confirms should the agent call `update_contact` or `delete_contact` with that contact_id. This behaviour is enforced in the system prompt and in the tool responses.

For questions like “Has [Name] written to me?” in your own chat, the agent calls `get_contact(name="...")` to resolve the name to channel IDs (or to disambiguate if there are several contacts with that name), then uses the appropriate read/find tool for that channel; `get_contact` also lists the newest interactions itself. This flow is the owner's: a Front Office turn has neither the contact tools nor the read tools.

## Proactive messaging

When you have one or more messaging connections (e.g. Telegram, Discord), the agent can **send you proactive messages**, for example when you ask it to "send me the result via Telegram" or "tell me how full my desktop is and send that to me".

- **System prompt**: The agent is informed which channels are available for the current user and whether a preferred channel (`main_messenger`) is set. This is stored in User Identity (see [USER_IDENTITY.md](../memory/USER_IDENTITY.md)).
- **Tool availability**: Only tools for **configured** connections are exposed to the agent: `send_telegram` when Telegram is connected, `send_discord` when Discord is connected, `send_whatsapp` when WhatsApp is linked, and `send_veyllo_app` when a Veyllo App of the account is paired (`send_slack` exists but answers that Slack cannot send yet: Slack is a known channel without a bridge). The agent never sees a per-channel send tool for a channel you do not have. The channel-agnostic `send_to_user` is additionally pinned whenever at least one messenger is connected (it resolves the platform itself at run time, see *Channel model* below).
- **First time**: If you have not set a preferred channel, the agent will ask once (e.g. "Should I send it via WhatsApp, Telegram or Discord?") and store your answer in User Identity as `main_messenger` (via the `update_user_identity` tool). Only a channel VAF can deliver to can be the main messenger (`MAIN_MESSENGERS` in `vaf/core/channels.py`); any other stored value reads as "not set", so the agent asks again rather than delivering somewhere the setting does not name.
- **Sending**: When you named a platform ("send it via Telegram"), the agent uses the matching tool (`send_telegram`, `send_discord`, `send_whatsapp` or `send_veyllo_app`). When no platform was named - and always in automations/workflows - it uses `send_to_user`, which resolves `main_messenger` at run time. For **Telegram**, the agent can send to you once your Telegram is paired with your account; it writes to your own paired Telegram (the one you last wrote from, when you paired two), never to a contact who wrote to the bot. For **WhatsApp**, VAF uses the chat it saved for you while that is one of the numbers you registered, else your registered number. Any other saved chat (a contact, another account's number, a number nobody registered, a group) is removed before anything is sent. Without a registered number the message becomes a notification in the web UI. A message from a lane that carries no account (the Discord bridge, reminders from older versions) is the local admin's: it goes out only through the admin's own linked WhatsApp, to the chat saved or registered under the admin's account, or to the web UI. Chat IDs / endpoints are stored in `messaging_endpoints.json` under the platform data directory.
- **Discord**: Proactive send is implemented via `send_discord` (with the same user-scope checks used by other messaging tools).
- **Veyllo App**: `send_veyllo_app` (and `send_to_user` with the Veyllo App as main messenger) reaches the account's own paired devices that may still receive; a device that is away gets the message, and its file, when it connects again. With no such device the delivery says no and `send_to_user` falls back to the Web UI ([VEYLLO_APP.md](VEYLLO_APP.md)).

## Channel model

Messaging platforms are **channels**: each contributes a connection config, endpoint
store entries, and per-channel tools (send/read/find). The LISTING is channel-agnostic
too: `vaf/core/inbox.py` builds one list of conversations across every channel (see
[INBOX.md](INBOX.md)), and `messaging_connections.owner_endpoints` answers which endpoints
are the person's own on a channel from the same whitelists the bridges pair against. The
delivery RULE is channel-agnostic and exists exactly once:

- **The rule**: automations and workflows deliver with `send_to_user(message,
  file_path)`. Send steps are deterministic - they deliver their arguments verbatim -
  so the final user-facing text is produced FIRST (a CONTENT_ONLY generation step),
  then sent. The platform is resolved at RUN time from the user's `main_messenger`
  (User Identity); it is never chosen by the model and never frozen into a stored
  automation/workflow definition, so switching your main messenger later retargets
  every existing automation automatically.
- **The adapter**: `deliver_to_main_messenger` in `vaf/core/messaging_connections.py` is
  the single dispatch point mapping `main_messenger` to a concrete channel send
  (Telegram/WhatsApp/Discord/Veyllo App today). VAF's own file link in the text (a
  workflow answer naming its folder) is sent as the path it opens (`own_links_as_labels`),
  since a messenger cannot open a host path; any other link stays as written. The text send
  decides success; a file is
  attached best-effort as a separate message (avoids per-channel caption limits).
  How large a file may be is the channel's `file_limit` in `vaf/core/channels.py`: 100 MiB for
  WhatsApp, 50 MB for Telegram, 20 MiB for Discord, 25 MiB for the Veyllo App. Every sender
  asks it before it reads the file (`OutgoingFile.refusal_for`). The answer is a `Delivery`
  (`sent`, `channel`, `file_error`): a file that did not go out leaves its reason in
  `file_error`, one plain sentence, and the person reads "<name> could not be sent: <reason> Ask
  me for a link to it." on the same channel, recorded like the message. `send_to_user` and an
  automation's notification pass the reason on; the technical one (a status, an exception) goes
  to the backend log only. A document that was uploaded and that nobody confirmed (Telegram and
  Discord: `ArrivalUnknown` after a read timeout; WhatsApp: `SEND_UNCONFIRMED`) may have
  arrived: `Delivery.file_unconfirmed` is true, only the caller is told, and nothing sends it a
  second time by itself. `Delivery.text_cut` holds the last words that arrived when a long
  Telegram text broke off after its first parts; `sent` is true then. `Delivery.text_unclear`
  adds that the part after them was sent and nobody confirmed it. The person reads either on the
  same channel, or as a notification in the web UI when the channel does not take that message,
  and the mirrored history holds the beginning that arrived. Only a text sent with a file can
  report this: one without a file goes through the Telegram bridge's queue, which only logs a
  break, and Discord's sender answers "not sent" when a later part fails. With `sent` False,
  `text_unclear` says the same of a whole WhatsApp text: it went to the bridge and nobody
  confirmed it, so the web UI shows a notification and `send_to_user` tells the agent not to send
  it again unasked. A file whose text was refused or unconfirmed is not sent; `file_error` says so.
  `send_to_main_messenger` is the same call for a caller that needs only `(sent, channel)`.
  An EMPTY text with an existing file delivers attachment-only - the document goes
  out as the only message (filename caption) and its send decides success; the
  automation result lane uses this to hand over a produced file when an in-run
  send already delivered the text.
  When no messenger is reachable, delivery falls back to the Web UI (notification
  preview, and for automations the result lane) - content is never dropped silently.
  Every delivery is also mirrored into the channel session (`telegram_<chat id>`,
  `whatsapp_<user>_<digits>` as `messaging_connections.whatsapp_session_id` spells it, the one
  builder the bridge, the dashboard and the thinking lane share, `discord_<user id>`) through
  `SessionManager.append_background_message`, tagged with the caller's `kind`
  (`thinking` for a background question, `nudge` for its reminder, none for an
  automation result), so the channel's main agent has its own last message in
  context when the user replies to it, and a live agent already on that session
  rebuilds from the file instead of answering from a history that predates it.
- **Read marker and done marker**: next to the messages, `chat_marks` in the same
  message store holds the person's own state per chat (`seen_ts` when they last opened
  it, `done_ts` when they marked it done, `owner_asked_ts` when the agent asked them
  about it), keyed on (username, channel, chat_id). `chat_overview` is the one grouped
  read every conversation list is built from (unread = inbound rows after `seen_ts`,
  the newest agent and owner sends, the reply-window inputs), and every writer of the
  store announces `inbox_changed` to the person's browsers, throttled per scope with a
  trailing edge, so an open window refetches instead of polling. A store that already
  holds history starts with every chat read up to its newest row the first time the
  table is created.
- **Explicit platform requests** stay on the per-channel tools: "send this via
  Telegram" uses `send_telegram`.
- **Attachments are confined per user, on every channel**: each sender declares
  `file_access = "write"`, so a non-admin can only attach files from their own
  tree, and the shared path rule resolves symlinks and re-checks the real target
  (see [USER_ISOLATION.md](../security/USER_ISOLATION.md)).

Adding a new platform means a row in the channel registry and the parts that genuinely
differ per channel, NOT a change to the rule. The prompt surfaces that teach delivery
(automation workflow generator, calendar check prompt) stay unchanged.

**The registry** is `vaf/core/channels.py`: one `Channel` row per platform with its name,
label, whether a bridge exists (`bridge`), its send and read tools, whether the Front
Office can open it (`front_office`, off by default: a channel that gains a bridge without
a contact lane must not become a Front Office channel by being routable), and which fields
of its config block are credentials (`secrets`). Those fields never stay in config.json and
never reach a browser: `vaf/core/channel_secrets.py` keeps them in the encrypted key ring,
takes them out of every save on both save paths (`api_keys.absorb_config_keys`), blanks
them in the config the browser receives, and removes them only through
`DELETE /api/config/channels/{channel}/credentials` (a disconnect), because an empty field
means "not re-sent". After a disconnect a settings save stores the block again only with a new
token, so a page left open does not show the bot as connected (`Config.apply_settings_save`).
`tests/test_channel_secrets.py` refuses any other module reading a
credential field out of a config block. A channel's config block reaches an account
without admin rights only through the view `Config.config_for_user` builds for it, and a
channel without a view of its own there shows that account its own switch only, so a new
channel's block never goes out as stored. Everything that
has to know "which channels are there" reads it: the chat sources the tool policy and
host_bash's own guard recognise (`CHAT_CHANNELS`, `CHAT_SESSION_PREFIXES`), the ingress
policy and its closed-by-default doors (and `CHANNEL_TASK_SOURCES` beside it, the queue
sources of the channel lanes: the messengers plus mail, which only the queue runner answers),
the main messengers an owner can pick
(`MAIN_MESSENGERS`, the channels with a bridge), the send-tool sets of thinking mode, the
automation dedup, the Front Office allow-list and the workflow engine's scope injection
(`ALL_SEND_TOOLS`), the owner back-channel (`CHAT_SEND_TOOLS`), the labels, the inbox lanes
(`INBOX_CHANNELS`, the chat channels whose row says `inbox=True`) and read tools, and the Front Office prompt's table of which tool reaches the owner.
`KNOWN_CHANNELS`, `ROUTABLE_CHANNELS` and `CHANNEL_SEND_TOOLS` stay importable from
`messaging_connections` and are the registry's own objects.

A row with `bridge=False` (Slack today) is known: its send tool exists and answers that it
cannot send yet. It is not a chat source, not a place `send_to_user` delivers to and not a
main messenger. Setting `bridge=True` turns all of that on at once, which is why the bridge
has to exist first.

**Tools that must not run from a chat** declare `channel_restrictions = ("channel",)`. The
sentinel matches whatever the registry calls a chat channel, so a new channel is blocked
from its first day; a tool that lists channels by name would be open on it (measured when
the registry arrived: four of the seven restricted tools would have run on a fourth
channel). The admin switch `channel_tools_unrestricted` lifts the policy block for every
channel alike, except for a tool that needs a person: a `dangerous` tool with `"channel"` in
its restrictions (`host_bash`, `python_exec`) is refused on a channel before the lift, from the
same chat-source answer ([TOOL_ROUTER_ARCHITECTURE.md](../agents/TOOL_ROUTER_ARCHITECTURE.md)).

**A channel whose far end is the account holder's own device** sets `holder_device=True` on
its row. Only the Veyllo App does: its far end is a device the account holder paired
themselves, and VAF can put a confirmation card for one call on it. There a tool kept off chats
by the `"channel"` sentinel is not refused but put to the holder on that device, on every call,
in a turn the holder started or their app agent asked for (section 1h of the policy). Every
messenger keeps `False`: a Telegram, WhatsApp or Discord bot reaches strangers too (the Front
Office), and nothing can be shown there. The field defaults to `False`, so a channel added later
fails closed, and `tests/test_channel_registry_sync.py` pins `HOLDER_DEVICE_CHANNELS` to
`("veyllo_app",)`. A tool that names the Veyllo App in its restrictions is refused there in
the lane that asks a person, also with the admin's lift on: its author excluded it on purpose,
and that must never be weaker than the sentinel, which opens only behind a card.

`tests/test_channel_registry_sync.py` refuses a hand-written channel list anywhere in
`vaf/` (two or more channel names, or their send and read tools, in one literal), refuses a
tool that restricts channels by name, and proves that a channel added to the registry is
blocked by every restricted tool. The few lists that name channels on purpose carry their
reason there (contact-book address formats, the inbox's group-id patterns, the tool-bundle
vocabulary, per-channel check functions, the security perimeter's per-channel paired count).
Session-id prefixes count as channel names: a chat session id starts with `<channel>_`, and
`CHAT_SESSION_PREFIXES` is the one list of them.

What a new channel still needs, because it differs per channel:

1. Its login fields in the row's `secrets`, read through `channel_secrets.channel_secret`
   and never out of the config block. Then the bridge, its `<platform>_config`, the availability detection in
   `get_messaging_connections()` and its paired-endpoint count in the security perimeter
   (`security_routes.collect_channels_status`, which reads each channel's own config
   shape), then `bridge=True` in its row.
2. A dispatch branch in `deliver_to_main_messenger` (`_to_main_messenger`) - this is all `send_to_user` needs. The
   channel's send half lives in the engine (`vaf/core/<platform>_send.py`, its reply hook in
   `vaf/core/<platform>_reply.py`), never only in the bridge module: the engine imports
   nothing from `vaf/api` (`tests/test_engine_upward_calls_ratchet.py`). Each sender needs a
   lane that works outside the bridge's process (a Bot API call, the WhatsApp file lane),
   which is what makes sends from a workflow, an automation and the terminal app work.
   Its `file_limit` in the row is the platform's own, and the sender asks
   `OutgoingFile.refusal_for` before it reads a file; without one every file is refused. A
   sender that uploaded a file and got no answer raises `outgoing_file.ArrivalUnknown` for a
   caller that passes `raise_unclear=True`, and answers a failure to every other.
3. Its tools (`send_<platform>` is named in the row; read/find/inbox as the channel
   supports them) and their rows in [TOOLS_CATALOG.md](../agents/TOOLS_CATALOG.md).
4. Its ingress: the bridge hands `evaluate_ingress` the two things only it knows,
   `explicit_match` (the owner's own paired endpoint) and `access` (the sender's state in
   the contact book, `contacts_store.contact_access`: `"allowed"`, `"denied"` or `None`).
   The channel's switch is read from the policy, whose closed door the registry already
   provides. Mail adds `case_reply`, the anchor the agent minted into its own outgoing
   Message-ID, which is the one door that survives a closed channel.
5. `front_office=True` only once the bridge has a contact lane
   (`tests/test_front_office_settings.py` holds the Front Office list against the bridges).
6. Its window in the web UI, and its entry in the web's `MAIN_MESSENGERS` picker list
   (the test holds that list against the registry).
7. `inbox=True` in its row once the inbox window has its lane: the rail entry, the colour
   square, `InboxChannel` and `inbox.channel.<name>` in every catalogue
   (`tests/test_inbox_lanes_sync.py` refuses one without the other; see
   [INBOX.md](INBOX.md#the-lanes)). A channel whose far end is only the account holder stays
   out, as the Veyllo App does.
8. A row in `Config.ROUTE_OWNED_SUBKEYS` for every sub-key of its `<platform>_config` that
   only its routes or bridge write (a pairing list, a runtime timeline): a settings save
   sends the page's old copy of the whole block, and the table puts those sub-keys back to
   their stored value (`tests/test_messenger_subkeys_route_owned.py`).

## Veyllo App

The Veyllo App is a chat channel in the registry like Telegram: `Channel("veyllo_app",
"Veyllo App", bridge=True, send_tool="send_veyllo_app", secrets=("relay_secret",),
accounts="shared", holder_device=True)`. What differs ([VEYLLO_APP.md](VEYLLO_APP.md) for the
whole picture):

- **The bridge is the link manager** (`vaf/core/app_link/bridge.py`), in the web server's
  process: a paired device's message becomes a turn in the account's one chat
  (`veyllo_app_<key>`) in process, and the reply streams back to the device. The account
  comes from the device row its certificate names, never from the message.
- **No read tool**: the account's one chat is its own history.
- **The far end is the account holder's own device** (`holder_device=True`): a tool kept off
  chats (the host shell, host Python, SSH, FTP, the sandbox environments, the browser agent,
  background commands, timers, the tool and workflow builders) runs from it only behind a
  confirmation card on the device, one tap for one call
  ([VEYLLO_APP.md](VEYLLO_APP.md#tools-in-the-app-chat)).
- **The conversation is the Veyllo App room**, pinned at the top of the chat list while a
  device is paired: you, your agent and the agent in the Veyllo App in one view, where a line
  you write goes to the app's agent and `@` with your agent's name asks your agent
  ([VEYLLO_APP.md](VEYLLO_APP.md#the-veyllo-app-room)). It is not an inbox conversation
  (`inbox` stays False, [INBOX.md](INBOX.md#the-lanes)): the room is where it is read.
- **`accounts="shared"`**: one relay instance serves every account; `veyllo_app_config.enabled`
  is the channel's switch, admins ride it, every other account has its own switch, which a
  confirmed pairing turns on.
- **The secret field** is the relay secret S of the installation's relay instance, in the
  key ring like a bot token. The generic disconnect refuses it: it goes only with the
  instance (`vaf relay dissolve`).
- **No Front Office**: only an account's own paired devices reach the channel.
- **Delivery**: the `send_to_main_messenger` branch stores the message once and lists it in
  every device's outbox; a device that is away gets it when it connects again.
- **The card in Settings, Connections** opens the Veyllo App window, where the account pairs a
  device and an admin manages the relay ([VEYLLO_APP.md](VEYLLO_APP.md#pairing)). It shows how
  many devices the account has paired and whether the relay is on, and it has no on/off switch
  and no disconnect: access ends per device (Settings, Account), the channel's switch is the
  installation's, and the relay secret goes only with the relay instance.

## Architecture

```
┌──────────────┐      Discord API      ┌──────────────┐
│   Discord    │◄─────────────────────►│ Discord Bot  │
│   (Users)    │                       │   (Bridge)   │
└──────────────┘                       └──────────────┘
                                                │
                                                │ TaskQueue task
                                                ▼
                                       ┌──────────────┐
                                       │ Headless +   │
                                       │   VAF Agent  │
                                       └──────────────┘
```

The Discord bridge:
1. Receives messages from Discord users
2. Enqueues tasks directly on `TaskQueue` with `source="discord"`
3. Receives responses from the agent
4. Sends responses back to Discord

Telegram uses the same pipeline as the Web UI:
1. Telegram bridge receives messages, looks up the sender in the whitelist (user_scope_id, username)
2. Messages are debounced per chat (wait for follow-up messages, then combine into one prompt)
3. A single task is enqueued on the same TaskQueue as the Web UI, with metadata (user_scope_id, username, telegram_chat_id, `origin_channel`, `task_class`)
4. Headless runner processes the task under session isolation; queue policy may run weighted-fair across classes (`interactive`/`automation`/`background`) when enabled
5. The agent reply (without internal reasoning blocks) is sent back to the Telegram chat via the bridge

## Email Integration

> Architecture design doc: [EMAIL_CLIENT.md](EMAIL_CLIENT.md) (the engine, safety
> layers, remote-content and tracking behaviour, and the Mail Composer). Read it
> before changing any mail-related file.

### Features

- **Multiple accounts**: Connect **Gmail** (OAuth2 + Gmail API), **Microsoft Outlook** (OAuth2 + Microsoft Graph Mail), or any provider via **IMAP/SMTP**. **iCloud Mail** has no OAuth mail API; use IMAP with an app-specific password (see Apple / iCloud below).
- **Secure storage**: OAuth tokens and IMAP passwords are stored in the OS keyring (Windows Credential Manager, macOS Keychain, Linux Secret Service). If the keyring is unavailable, credentials are stored in an AES-256-GCM encrypted file under the platform data directory. No passwords or tokens are stored in `config.json`.
- **Agent tools**: When at least one email account is connected, the agent can use `inbox`, `find_mail`, `read_mail`, `mark_mail_answered`, `label_mail`, and `send_mail`. Credentials are never passed to the agent; the transport layer resolves them by `account_id`. Access tokens are refreshed automatically when expired.
- **Dashboard–tool alignment**: Message listing still uses sync-store fallbacks so already-synced mail remains visible. **Account visibility is strict per user scope** in network mode: a user only sees accounts connected in that same authenticated scope. There is no cross-user account fallback.
- **Mail client during sync**: The client shows already-synced messages while a sync or refresh is in progress, so you can read mail without waiting for the sync to finish. A small "Updating…" indicator appears in the header during refresh.
- **Mail Composer**: the compose box can draft a reply from the open conversation or rewrite what you typed, streaming into the text field. It never sends - you press Send. It matches your own tone by reading the messages you wrote earlier in the same thread, and it can use what VAF remembers about you. Admin keys `mail_composer_*`; the design and its containment rules are in [EMAIL_CLIENT.md](EMAIL_CLIENT.md). The same Composer sits in the WhatsApp window for the chats the agent does not answer (see [WHATSAPP_INTEGRATION.md](WHATSAPP_INTEGRATION.md#dashboard)).
- **Phishing visibility split (UI vs agent)**: Suspicious mails remain visible in the mail client, marked with a warning badge and explanation tooltip. The same mails are hidden from agent-facing mail tools by default, so they cannot be used as normal context for automated actions.

#### Agent email tools (inbox, find_mail, read_mail, mark_mail_answered, label_mail, send_mail)

| Tool | Purpose | When to use |
|------|---------|-------------|
| `inbox` | Every conversation across every channel; `channel="mail"` lists the mail threads of every connected account, newest first, with unread counts and whether the last word was the correspondent's. `account_id` and `folder` narrow it. Output: one line per thread plus an "IDs by index" block with `account_id`, `message_id`, `folder` for `read_mail`. Suspicious threads are hidden by the phishing filter. | User asks to check, read or show their mails or who is waiting. |
| `find_mail` | Search the synced mailbox by subject or sender (`query`, optional `folder`, `limit`). Returns matches with `account_id`, `message_id`, `provider_message_id`; if exactly one match, returns the full body. Suspicious matches are filtered from agent output by default. | User asks "what does the X mail say?" or "details about the Postman/Twitch/… email" → use find_mail(query="X"); if result includes full body use it, else call read_mail with first match's IDs. |
| `read_mail` | Return the full body of one message as plain text. Parameters: `account_id`, `message_id`, `folder` (default INBOX), optional `provider_message_id`. Use IDs from the inbox "IDs by index" block or from find_mail. | When the user wants to read a message; use the IDs from the inbox output (by index) or find_mail; do not ask the user for these. |
| `mark_mail_answered` | Mark a message as answered by the agent (`account_id`, `message_id`, `folder`). Sets a timestamp so the Mail UI shows an answered indicator and the message is not handled twice. | After the agent has processed or replied to an email. |
| `label_mail` | Set a message's label/category (`account_id`, `message_id`, `category`; optional `folder`). Use categories like `promotions`, `newsletter`, `social`, `primary`, or a custom label. Adds a sender rule so future mails from that sender get the same label (same as changing the label in the mail client). | User asks to label emails (e.g. "label newsletters as promotions", "mark this as newsletter"). Use message_id from inbox "IDs by index" block. |
| `send_mail` | Send an email (`account_id`, `to`, `subject`, `body`; optional `cc`, `bcc`, `attachment_paths` for documents, and `in_reply_to` with the original `message_id` for reply threading). Recipient addresses are validated; paths support folder aliases (Downloads, Desktop, Documents). The attachments of one mail may take 50 MiB together. High-risk patterns (e.g., urgency + transfer/credential requests) are blocked unless explicitly confirmed with `confirm_high_risk=true`. | User asks to send or reply to an email; for documents pass `attachment_paths`; when replying pass `in_reply_to`. For sensitive requests, require explicit user confirmation before retrying with `confirm_high_risk=true`. |

The `inbox` tool uses a compact list format (one line per conversation, a short date, the unread count and the waits-for-you marker) plus a separate "IDs by index" block for mail so more conversations fit in context and the agent can present N distinct entries when the user asks for "N mails". Best practice: when the user asks for a number, pass it as `max_chats`.

Message bodies are always returned as plain text: HTML and MIME structure are stripped, and the same cleaned text is used in the mail client and for the agent. This keeps context size low and avoids raw markup.

### Agent-side phishing protection

- **Goal**: reduce prompt-injection and social-engineering risk from email content while keeping operator visibility in the dashboard.
- **Agent filter scope**: `inbox` and `find_mail` apply a phishing heuristic filter before returning results to the agent. Messages over the configured risk threshold are hidden from tool results.
- **Dashboard scope**: suspicious messages are still shown in the mail client with a warning indicator and reason tooltip.
- **Config keys** (registered in `Config.DEFAULTS`, admin-write-only;
  see [CONFIG_SCHEMA.md](../setup/CONFIG_SCHEMA.md)):
  - `email_agent_phishing_filter_enabled` (default `true`)
  - `email_agent_phishing_score_threshold` (default `3`, range `1..10`)
  - `email_agent_trusted_sender_domains` (list of domains that bypass suspicious
    classification; the From header is not authenticated, so use sparingly)
- **Important**: this layer is additive to provider spam filtering; it does not delete or modify mailbox data.

### Setup

1. Go to **Settings → Connections** and click **Connect** on Email.
2. Choose a provider:
   - **Google (Gmail)** / **Microsoft (Outlook)**: If an admin has set the OAuth client (see below), **Sign in with Google** or **Sign in with Microsoft** works with one click for all users. Otherwise use **Other (IMAP/SMTP)** (e.g. Gmail with app password). Mail is read/sent via Gmail API / Microsoft Graph when OAuth is used, or via IMAP/SMTP otherwise.
  - **Admin setup (once per instance)**: In the mail wizard, expand **For admins: OAuth client**. Enter Google and/or Microsoft Client ID and Client secret (from a Web application OAuth app), then Save. After that, everyone on this VAF instance gets one-click sign-in. Redirect URI depends on your mode: in TLS/network mode use `https://localhost:8443/api/email/oauth/callback` - `8443` is the effective proxy port on **any** platform (Linux/macOS/Windows) when the privileged port 443 cannot be bound by a non-root user; if the proxy does bind 443, use `https://localhost/api/email/oauth/callback`. In localhost mode use `http://127.0.0.1:8001/api/email/oauth/callback`. Tip: register **both** the `:8443` and the no-port (`:443`) variants so sign-in works regardless of which port the proxy binds. Do not commit the secret to source code. See “Gmail: Desktop vs Web OAuth client” below for creating the OAuth app.
   - **Apple (iCloud Mail)**: No OAuth mail API. The wizard shows a notice: use **Other (IMAP/SMTP)** and enter your iCloud email and an app-specific password (Apple ID → Sign-In and Security → App-Specific Passwords).
   - **Other (IMAP/SMTP)**: Enter your email and password (or app password if 2FA). Optionally set IMAP/SMTP host/port; defaults are used for ~60 known domains (Gmail, Outlook, Yahoo, AOL, iCloud, GMX, WEB.DE, mail.com, T-Online, IONOS, 1&1, freenet, Posteo, mailbox.org, Zoho, Fastmail, Yandex, Mail.ru, Vodafone, Bluewin, A1, Orange, La Poste, Libero, Seznam). A refused login answers with what that provider actually needs.
3. Manage accounts in the wizard: list, verify connection, add another, or remove (credentials are deleted and the account is removed from config).

### OAuth2 (Google, Microsoft)

- **Good UX (like other local apps)**: The app can ship a **default** OAuth client ID so users never open Google Cloud Console. Distributors/packagers set env vars: `VAF_EMAIL_OAUTH_GOOGLE_CLIENT_ID`, `VAF_EMAIL_OAUTH_MICROSOFT_CLIENT_ID` (and optionally `VAF_EMAIL_OAUTH_GOOGLE_CLIENT_SECRET`, `VAF_EMAIL_OAUTH_MICROSOFT_CLIENT_SECRET`). User override in Settings (config) takes precedence over env.
- **Flow**: Authorization Code with PKCE; redirect to the **local** VAF backend (for example `https://localhost:8443/api/email/oauth/callback` in TLS/network mode, or `http://127.0.0.1:8001/api/email/oauth/callback` in localhost mode). VAF is a **desktop/local** app - no public web app; the browser redirects to your machine’s backend, which exchanges the code for tokens.
- **Network-mode session binding**: In network mode, OAuth start requires an authenticated Web session, and a **LAN** callback actor must match the user encoded in OAuth `state` (username/scope); mismatches are rejected to prevent cross-user token attachment. A genuine **loopback** callback (the desktop flow - the provider redirects the system browser to `127.0.0.1`/`localhost`, which cannot carry the Qt window's session cookie) is instead trusted via the signed, single-use, PKCE-bound `state` alone. The loopback check uses the real client IP (the proxy overwrites `X-Forwarded-For` with the true peer), so a forged header cannot make a LAN request look local. This applies uniformly to Email, Cloud, and GitHub (shared guard).

#### Gmail: Desktop vs Web OAuth client (Google)

- **Desktop client** (type “Desktop” in Google Cloud): No client secret; PKCE only. Per [Google’s docs](https://developers.google.com/identity/protocols/oauth2/native-app), `client_secret` is optional for installed apps. In practice, when the **token exchange** is done by a **server** (your VAF backend), Google’s token endpoint may still return **“client_secret is missing”**. If you see that error, use a **Web application** client (below).
- **Web application client** (recommended if you get “client_secret is missing”): In [Google Cloud Console → APIs & Services → Credentials](https://console.cloud.google.com/apis/credentials), create an OAuth 2.0 Client ID of type **Web application**. Add authorized redirect URI(s) that match your active mode exactly, for example `https://localhost:8443/api/email/oauth/callback` (TLS/network mode - `8443` is the cross-platform fallback when 443 is not bindable), `https://localhost/api/email/oauth/callback` (when the proxy binds 443), and `http://127.0.0.1:8001/api/email/oauth/callback` for localhost mode. Registering both the `:8443` and no-port variants covers every platform. Enable Gmail API for the project. Set **Client ID** and **Client secret** in VAF: env vars `VAF_EMAIL_OAUTH_GOOGLE_CLIENT_ID` and `VAF_EMAIL_OAUTH_GOOGLE_CLIENT_SECRET`, or Settings → Connections → Email OAuth. This is how many local/desktop apps that use a local callback server work (e.g. VS Code, Slack): they use a Web client and keep the secret only on the deployer’s machine.
- **Redirect URI**: Must match exactly (scheme, host, and port). In network mode with TLS, use the HTTPS callback URL of the proxy entry point; in localhost mode, use the HTTP backend callback URL.
- **Scopes**: **Gmail**: `gmail.readonly`, `gmail.send`, `userinfo.email`. **Microsoft**: `User.Read`, `Mail.Read`, `Mail.Send`, `offline_access`, `openid`.
- **Token storage**: Access and refresh tokens are stored only in the keyring (or encrypted fallback file). Config holds only account metadata (`email_config.accounts`: `account_id`, `provider`, `email`, `enabled`, `last_verified_at`, optional server fields for IMAP).
- **Transport**: Gmail uses the Gmail REST API (messages list/get/send). Microsoft uses Microsoft Graph (`/me/messages`, `/me/sendMail`). Tokens are refreshed automatically when expired.
- **Verify**: Use **Verify** in the wizard to re-test the connection (Gmail: profile; Microsoft: GET /me; IMAP: NOOP). Success updates `last_verified_at`.
- **Revocation**: When you remove an account in the UI, tokens are deleted locally. Optionally revoke the grant in the provider’s security settings (Google Account, Microsoft Account).

### Apple / iCloud Mail

- **Sign in with Apple** provides identity only; it does **not** grant mail read/send access. iCloud Mail does not expose a public OAuth Mail API. To connect iCloud Mail, use **Other (IMAP/SMTP)** and enter your iCloud email and an **app-specific password** (Apple ID → Sign-In and Security → App-Specific Passwords). Defaults: `imap.mail.me.com` / `smtp.mail.me.com`.

### IMAP/SMTP fallback

- For providers that do not support OAuth (or if you choose “Other mail provider”), use email + password or app password.
- **Two-factor authentication**: IMAP has no second-factor step, so a provider with 2FA switched on cannot accept the mailbox password at all. It hands out an **app-specific password** instead, and that is what belongs in the password field. VAF says which one applies when a login is refused, and links the provider's own page for creating it.
- **Gmail with 2FA**: Prefer **Google (Gmail)** OAuth in the wizard. If you use IMAP with Gmail and 2FA, you need an [App Password](https://myaccount.google.com/apppasswords) (create one there).
- **GMX / WEB.DE / mail.com**: Two things, and both cause the same "authentication failed". Create an app-specific password (Account verwalten > Login & Sicherheit > Anwendungsspezifische Passwörter), and switch POP3/IMAP access on (Einstellungen > POP3/IMAP Abruf). The IMAP switch turns itself back off after a long idle period, so a working account can start failing with no change on your side.
- **T-Online**: uses a separate password for mail programs that exists without any 2FA. The customer-centre password does not work in a mail client.
- **Proton Mail / Tuta**: Proton serves IMAP only through its local Bridge application (enter `127.0.0.1` under advanced options and set `email_allow_private_hosts`); Tuta offers no IMAP at all.
- **Microsoft/Outlook.com**: Outlook.com no longer supports IMAP with password (Microsoft retired Basic auth in 2024). Use **Sign in with Microsoft** (OAuth) in the wizard; an admin must configure the OAuth client first.
- **TLS**: IMAP and SMTP use TLS; the server certificate is verified against the system trust store, and connections use a connect timeout (port 465 uses implicit SMTP_SSL).
- **Private / self-hosted mail servers (SSRF guard)**: By default VAF refuses IMAP/SMTP hosts that resolve to a loopback, private (RFC-1918), or link-local address, so a user cannot point the mailer at internal services (e.g. the cloud metadata endpoint). If you genuinely run a mail server on your LAN or the same host, set `email_allow_private_hosts` to `true` (top-level in `config.json`). Multicast/reserved/link-local addresses (including `169.254.169.254`) are never allowed, even with this flag.
- **Defaults**: Known domains get default IMAP/SMTP host/port; you can override in the advanced options. The list lives in `MAIL_PROVIDERS` (`vaf/core/email_accounts.py`), which carries the server settings and the auth guidance in one entry per provider. An address whose domain is unknown and whose host was left blank is refused with that instruction rather than probed against someone else's server.

### Configuration (metadata only)

In `config.json`, `email_config` contains only:

```json
{
  "email_config": {
    "accounts": [
      {
        "account_id": "user@gmail.com",
        "provider": "gmail",
        "email": "user@gmail.com",
        "enabled": true
      },
      {
        "account_id": "other@example.com",
        "provider": "imap",
        "email": "other@example.com",
        "enabled": true,
        "imap_host": "imap.example.com",
        "imap_port": 993,
        "smtp_host": "smtp.example.com",
        "smtp_port": 587
      }
    ]
  }
}
```

You can optionally add **sender rules** so that messages from certain senders are auto-labelled (e.g. Social or Promotions). Rules apply to **new** syncs and can be **re-applied to existing** messages (backfill).

- **Config key**: `sender_category_rules` inside `email_config` (single-user) or inside each user’s object in `email_config_by_user` (multi-user).
- **Format**: Array of `{ "pattern": "substring", "category": "social" }`. The pattern is matched case-insensitively against the full **From** header (e.g. `Twitch <no-reply@twitch.tv>`). First match wins. Category is normalized (e.g. `social`, `promotions`, `primary`, or a custom label).
- **Example** (mark Twitch and similar as Social):

```json
"email_config": {
  "accounts": [ ... ],
  "sender_category_rules": [
    { "pattern": "twitch.tv", "category": "social" },
    { "pattern": "newsletter@", "category": "promotions" }
  ]
}
```

- **New syncs**: When mail is fetched (Gmail, Microsoft, IMAP), each message’s category is set from the provider (Gmail labels) or from sender rules. So new mails get the right label automatically.
- **Continuous sync**: the mail engine keeps each enabled account up to date by itself - one IDLE connection pinned to the inbox for near-instant new mail, plus a periodic sweep of the other folders. Mail is updated even when the mail window or the browser is closed, as long as the VAF server (web or headless) is running. The per-account **Auto-sync** toggle in the account panel takes that account out of the sweep; a mail still queued for sending leaves regardless. The old 30-minute polling loop is gone: it fetched every inbox a second time into a separate store.
- **Label in UI**: When the user changes a message's label in the mail client (Primary, Social, Promotions, or custom), the backend automatically adds a sender rule for that message's From address and applies it to all synced messages from that sender (existing and future). No extra action is required.
- **Manual backfill**: If you edit `sender_category_rules` in config by hand, call **POST** `/api/mail/messages/apply-sender-rules` (with auth) to re-apply rules to all synced messages. Response: `{ "ok": true, "updated": 42 }`.

### Mail sync store (SQLite)

- **Path**: By default the DB file is `email_sync.db` in the platform data dir (e.g. `%LOCALAPPDATA%\\vaf` on Windows). To use a Docker volume or custom path, set the environment variable **`VAF_EMAIL_SYNC_DB`** to the full path of the SQLite file (e.g. `/data/vaf/email_sync.db`). The parent directory is created if missing. **Best practice (Docker):** If you run VAF in Docker, mount a volume (e.g. at `/data/vaf`) and set `VAF_EMAIL_SYNC_DB=/data/vaf/email_sync.db` so the Mail DB lives in the volume and is persistent.
- **Version control**: Database files (`*.db`, `*.db-wal`, `*.db-shm`) are listed in `.gitignore`; synced mail data is never committed to the repository.
- **Per-user DB (network mode)**: When multiple users are enabled (network / login), **each user gets their own SQLite file**: `data_dir/users/{username}/email_sync.db` or `data_dir/scopes/<user_scope_id>/email_sync.db`. User A and User B never share mail data. The **agent tools** (`inbox`, etc.) try the primary store (from the chat session’s user/scope), then the legacy store and, when only one scope has accounts, that scope’s store, so the same messages shown in the mail client are available to the agent even if the chat was connected with a different identity (e.g. local admin vs. JWT scope).
- **Retention**: Messages older than **90 days** (by message date, or by sync date if the message date cannot be parsed) are **deleted automatically** on each sync. This keeps the store size bounded.
- **Answered flag**: When the agent has processed or replied to a message, it can call the **`mark_mail_answered`** tool so the message is marked with a timestamp. The Mail UI then shows an answered timestamp and an "Answered" badge in the list, so the same mail is not handled twice.

OAuth client IDs (optional) at top level: `email_oauth_google_client_id`, `email_oauth_google_client_secret`, and similarly for Microsoft and Apple. Credentials (tokens, passwords) are never stored in config.

### Secure credential storage (OS-independent)

- **Per-account credentials** (OAuth access/refresh tokens, IMAP/SMTP passwords) are **never** stored in `config.json`. They are stored in:
  - **Keyring** when available: Windows Credential Manager, macOS Keychain, or Linux Secret Service (via the same API), so behaviour is OS-independent.
  - **Fallback**: If keyring is unavailable, an AES-256-GCM encrypted file under the platform data directory (see `Platform.data_dir()`) is used. Encryption is envelope-based: a random data key encrypts the file and is itself wrapped by a key-encryption key. That KEK is derived from a master passphrase (`VAF_MASTER_PASSPHRASE`, via scrypt) when one is set - in which case no encryption secret is written to disk - or otherwise a random key kept outside `config.json`: the OS keyring (Credential Manager) on Windows, an owner-only file `secure_store.kek` in `~/.vaf` on Linux and macOS (`secure_store_kek_backend` overrides either; the file is the default there because a VAF started by a supervisor script has no session bus to reach the keyring through). The encrypted file, its wrapped-key sidecar, the KEK file, and `config.json` are all written with owner-only (`0600`) permissions. Read-modify-write is serialized with a process-local and a cross-process lock, so concurrent writers (e.g. backend and CLI) cannot lose updates. Paths and behaviour are cross-platform.
- **OAuth client ID and client secret** (app-level, set by admin) are stored in config when provided. Do **not** commit config that contains client secrets to source control. VAF writes `config.json` with owner-only (`0600`) permissions on platforms that support it; on Windows, ensure only the running user can read `~/.vaf/`.

### Multi-user (network) mode

When **local network** is enabled and users log in (e.g. Max and Susan), email data is **scoped per user**:

- **Account list**: Each user only sees and manages their own email accounts. Max’s accounts are stored under his user; Susan’s under hers. The backend uses `email_config` for the local admin (single-user) and `email_config_by_user[username]` for named users.
- **Credentials**: Stored with a user-scoped key (e.g. keyring entry includes the username). So Max’s and Susan’s credentials are isolated.
- **Synced messages**: The email sync store (SQLite) has a `username` column. List/sync only reads and writes rows for the current user. **Susan cannot see Max’s synced emails, and Max cannot see Susan’s.**

Single-user (no login or local admin) continues to use the legacy `email_config` and unscoped credentials/sync store.

## Cloud Storage Integration

### Features

- **Browse full cloud**: Navigate entire Google Drive or OneDrive (not limited to a single folder). OAuth scopes include `drive.readonly` for Google.
- **Read without local copy**: Extract document content (PDF, Word, Google Docs, etc.) via API; no permanent download required.
- **Download**: Save files from cloud to the user's Downloads folder by `file_id`.
- **Upload (VAF Sync)**: Copy local files into the VAF Sync folder; they are uploaded on the next sync.
- **Sync**: Optional sync of the "VAF Sync" folder between local storage and cloud; the download direction does not work at the moment (see [VAF Sync folder](#vaf-sync-folder)).
- **Agent tools**: The `cloud_storage` tool is available to the main agent and to the Librarian sub-agent. Use for browse, download, read, save, list, and status.

### Setup

1. Go to **Settings → Connections** and open the Cloud section.
2. Click **Add an account** and choose **Google Drive** or **OneDrive**.
3. **Google Drive**: Sign in with Google. If OAuth is not configured, an admin must set Client ID and Secret first (see below).
4. **OneDrive**: Sign in with Microsoft.
5. After connection, open the **Cloud Dashboard** (gear icon) to browse the files in the cloud and search their names, and choose **Sync now** to upload the VAF Sync folder.

### OAuth setup (admin, once per instance)

For **Google Drive**, create an OAuth 2.0 Client (Web application) in [Google Cloud Console](https://console.cloud.google.com/apis/credentials):

1. Enable **Google Drive API** for the project.
2. Add redirect URIs that match your mode (same effective-port rule as email): in TLS/network mode `https://localhost:8443/api/cloud/oauth/callback` (8443 is the cross-platform fallback when 443 is not bindable) and `https://localhost/api/cloud/oauth/callback` (when the proxy binds 443); in localhost mode `http://localhost:8001/api/cloud/oauth/callback` (and the `127.0.0.1` variant). Registering all variants covers every platform. The base is overridable via `cloud_oauth_callback_base_url`.
3. Set `cloud_oauth_google_client_id` and `cloud_oauth_google_client_secret` in config or env: `VAF_CLOUD_OAUTH_GOOGLE_CLIENT_ID`, `VAF_CLOUD_OAUTH_GOOGLE_CLIENT_SECRET`.

> **Google Drive shares the email OAuth client.** If you use VAF's shipped Google client (an installed-app type), loopback redirects are auto-allowed and you do **not** need to register a redirect URI - connecting Drive works out of the box like email. The steps above apply only when you bring your own **Web application** client.

**Scopes**: `drive.readonly` (browse full Drive), `drive.file` (read/write app-created files, e.g. VAF Sync), `userinfo.email`.

**OneDrive** uses Microsoft Graph; scopes: `Files.ReadWrite`, `User.Read`, `offline_access`. Configure `cloud_oauth_microsoft_client_id` and `cloud_oauth_microsoft_client_secret`.

### Agent cloud_storage tool

| Action | Parameters | Purpose |
|--------|------------|---------|
| `search` | `query` (required), `mime_type` (optional) | Search entire cloud by filename in one call; returns matches with `file_id` (preferred for finding files) |
| `browse` | `folder_id` (default `root`) | List folders and files in cloud; returns `file_id` for navigation |
| `read` | `file_id` | Download to temp, extract text with Librarian, return content, delete temp |
| `download` | `file_id` | Download file to user's Downloads folder (only under a plain file name; a cloud name with a path in it is refused) |
| `save` | `file_path`, `remote_path` | Copy local file into VAF Sync folder for next sync; a file over `cloud_sync_max_file_size_mb`, which the sync would skip, is not saved and the answer says so |
| `list` | - | List files in local VAF Sync folder |
| `retrieve` | `file_path` | Copy file from local sync folder to Downloads |
| `status` | - | Check connection and last sync time |

**Typical flow for "find and read document"**: `search` with `query` (e.g. "approval", "report") → `read` or `download` with `file_id` from results. Use `browse` only when listing folder contents.

### VAF Sync folder

- A "VAF Sync" folder is created in the cloud root (Google Drive, OneDrive, etc.).
- Optional sync keeps this folder in sync with a local directory.
- Known limitation: the cloud-to-local direction does not work at the moment, for two reasons. The providers name remote files with a leading `/`, and the sync engine refuses such a rooted path instead of stripping it; and the local sync folder lies inside VAF's own data, where VAF's safe open (`open_for_write`) refuses the write. Each such download fails and is logged while the rest of the sync goes on. A remote path that would leave the sync folder is refused the same way. Reach files in the cloud with the `search`, `read` and `download` actions instead.
- Known limitation: the background sync (`cloud_sync_enabled`) syncs a different local folder than **Sync now**. The worker reads `cloud_sync/<provider>`, while **Sync now** and the agent's `cloud_storage` tool use `cloud_sync/<account_id>`, so with background sync on, files in VAF Sync are still uploaded only by **Sync now**.
- Known limitation: a Nextcloud account is refused by **Sync now** and by the Cloud Dashboard's browse and search. Those routes (`vaf/api/cloud_routes.py`) ask for OAuth credentials, and a Nextcloud account holds an app password (WebDAV), so the sync shows the route's refusal and the dashboard reports the account as one that could not be searched.
- Known limitation: the file count the Cloud Dashboard shows under an account counts every file VAF tracks for that account's provider, because the sync record (`SyncManifest`) is kept per user and provider; two accounts of one provider show the same number.
- The agent can browse the **entire** drive; sync is optional for specific use cases.

### Credential storage

OAuth tokens are stored in the OS keyring (or encrypted fallback file), same pattern as Email. Config holds only account metadata (`cloud_config.accounts`: `account_id`, `provider`, `display_name`, `sync_enabled`).

### Troubleshooting (connection no longer appears)

If the Google Drive (or other cloud) connection sometimes **disappears from the dashboard** (Settings → Connections):

- **Transient API/network errors**: The UI now keeps the last known cloud list when the accounts API fails and uses config as a fallback for the "Connected" state, so a short network or server glitch should no longer hide the connection. Refresh the page or reopen Settings → Connections to retry loading accounts.
- **Multi-user**: Ensure you are logged in as the same user who added the account. Cloud accounts are stored per user (`cloud_config` for local admin, `cloud_config_by_user[username]` for others). If you added Google Drive while not logged in (or as admin), it is tied to that user; other users will not see it. The lists change only in Settings, Connections, Cloud (a settings save does not write them), and the config fallback shows an account only its own accounts.
- **Token expired**: If the account appears in the list but browse/sync fails with "Token expired or invalid", remove the account in Settings → Connections → Cloud and add Google Drive again (re-authorize in the browser).

## Future Integrations

Additional platforms are listed in **Settings → Connections** as “Coming Soon” and may be implemented in future releases:

### Communication & team tools
- **Slack** – Slack Bolt API for workspace bots, channels, threads
- **Signal** – Chat with your agent via Signal
- **Microsoft Teams** – Bot Framework for Teams integration
- **Matrix (Element)** – Open-source chat protocol
- **IRC** – Classic IRC for communities

### Social & streaming
- **LinkedIn** – Messaging API for professional contacts, lead generation
- **X (Twitter)** – Twitter API v2 for DMs, mentions, tweet interactions
- **Facebook Messenger** – Messenger Platform (similar to Instagram)
- **Reddit** – Reddit API for PMs, comments, subreddit moderation
- **YouTube** – YouTube Data API for comments, Community tab
- **Twitch** – Twitch API for chat bots, subscriber messages
- **Steam** – Steam Chat API for gaming community

### Calendar & business
- **Calendly** – Appointment scheduling and booking
- **HubSpot** – CRM integration via HubSpot API
- **Salesforce** – CRM integration via Salesforce API
- **Shopify** – Customer support and order updates
