# Build your own web interface

VAF can show your web page instead of its own. Your page is a folder of plain files: HTML, CSS and
JavaScript, written by hand or made by any build tool. VAF serves the folder, signs people in, runs
the agent and keeps the chats. Your page talks to it over one WebSocket.

This page is all you need. The finished example in
[examples/own_web_ui](../examples/own_web_ui) does everything described here in three files.

## Ten-minute start

You need a VAF that runs and answers in its own web interface. If you have none yet, follow the
[README](../README.md#installation), open the address it names, create your account and choose a
model. Do this first: your own page has no settings window. You can go back to VAF's at any time.

1. Put the three files of `examples/own_web_ui` into a folder of your own. (In a VAF you cloned with
   git you can also use the folder where it is.)
2. Tell VAF to serve the folder:

   ```bash
   vaf server ui set my-interface     # the path of your folder, with an index.html in it
   vaf server ui show                 # the folder in use, the address, and why a folder is refused
   vaf server ui reset                # back to VAF's own interface
   ```

3. Open the address `show` prints (usually `http://localhost:8001`) and sign in. You see your page.

Change a file and reload the page. VAF needs no restart, not even for `set` and `reset`.

What to know about the folder:

- **It is public to everybody who can reach VAF.** The pages need a sign-in, the other files do not.
  Keep no secret in it.
- **Serve only a folder you trust.** Its scripts run with the sign-in of everyone who opens the page.
- VAF refuses your home folder, its own folders and every folder that contains one of them.
- Write addresses from the top: `/style.css`, not `style.css`.
- `/about` shows `about.html`. An address without a file shows your `404.html`, not `index.html`.

## Sign in

You build nothing. Whoever is not signed in and opens a page of yours is sent to `/login`. That is
VAF's own sign-in page, with the second step and the first setup. Afterwards VAF opens `/`.

Everybody has to sign in, also in a browser on the machine VAF runs on.

- **You must check before you connect:** `GET /api/auth/me` answers 200 with `{id, username, role}`
  for a signed-in browser, and 401 otherwise. On 401 go to `/login`. No answer, or any other one,
  means that VAF is not ready: try again in a moment.
- To sign out, send `POST /api/auth/logout` and then go to `/login`.

The browser keeps the sign-in in a cookie that scripts cannot read. It goes along with every request
of your page by itself.

### If you want a sign-in page of your own

Put a `login.html` into the folder. VAF then shows yours, and the first setup of a new installation
is yours to build as well. All bodies and answers are JSON:

| Request | You send | You get |
|---|---|---|
| `POST /api/auth/login` | `{username, password}` | `{user}`: signed in. Or `{requires_2fa: true, needs_2fa_setup, temp_token}`: one more step, within 15 minutes |
| `POST /api/auth/setup-2fa`, only when `needs_2fa_setup` is true | no body, the header `Authorization: Bearer <temp_token>` | `{qr_code_base64, secret}`: a PNG picture in base64 and the same key as text, for an authenticator app |
| `POST /api/auth/verify-2fa` | `{code, temp_token}` | `{ok: true}`: signed in |

When it fails, look at the status first and then at `code` in the answer:

- 401 with `code: "sign_in_expired"`: the step took too long. Start again with the password.
- 401 without a `code`: wrong name, wrong password, or wrong six digits.
- 400 with `code: "code_spent"`: these six digits were used already. Wait for the next ones.
- 429: too many tries. The header `Retry-After` says how many seconds to wait.

## Connect

Open a WebSocket to `/ws` at the address your page came from. The cookie signs it in:

```js
const socket = new WebSocket(location.origin.replace(/^http/, "ws") + "/ws");
```

Every message is one JSON object with a `type`, in both directions.

- **You must wait for `auth_state`,** the first message, before you send anything.
- **You must check `protocolVersion` in it.** This page describes version 1. On any other number, say
  that your page needs an update and stop.
- **You must ignore every `type` you do not know.** VAF sends more than a chat page needs.

VAF then sends the chat list (`session_list`), the newest chat (`history_update` with `autoLoad: true`),
what its running turn did so far (`live_replay`), and its open permission question, if there is one.

## The messages

"Turn" means one message of a person and everything the agent does to answer it. "Round" means one
stretch of the agent's text inside a turn: before a tool call and after it are two rounds.

### You send

| `type` | Fields | What it does |
|---|---|---|
| `load_session` | `id` string | Opens a chat. You get `history_update`, `live_replay` and an open question |
| `new_session` | none | Makes a chat. You get `session_list`, then an empty `history_update` with the new `sessionId` |
| `get_sessions` | none | Asks for the chat list again |
| `chat` | `content` string; `sessionId` string; `client_id` string; `files` list | Sends a message. `client_id` is a UUID you make up, it comes back in `chat_queued`. `files` is a list of `{name, mimeType, data}` with `data` in base64 |
| `stop_generation` | `sessionId` string; `scope` "all" | Stops the reply. With `scope: "all"` also the helpers the agent started |
| `gate_response` | `gate_id` string; `sessionId` string; `decision` "allow_once", "allow_chat", "allow_always" or "cancel" | Answers a permission question |

### You receive

A field can be missing, so read it with care. `sessionId` names the chat a message belongs to. It is in
every message about a chat and is not repeated here.

| `type` | Fields | What to do |
|---|---|---|
| `auth_state` | `authenticated` true or false; `protocolVersion` number; `accountId` string or null; `username` string or null; `role` string or null; `chatFields` list | **Needed.** Check the version, keep `accountId` |
| `session_list` | `sessions` list of chat rows | **Needed.** Draw the chat list. It replaces the old one |
| `history_update` | `messages` list of stored messages; `autoLoad` true or false; `isActive` true or false; `live` true or false; `currentStatus` string; `chatWait` object or null | **Needed.** Draw this chat from scratch. `isActive`: a turn is running or waits. `chatWait`: like `chat_wait` |
| `live_replay` | `events` list | **Needed.** Handle each event as if it had just arrived |
| `chat_queued` | `client_id` string; `turnId` string | **Needed.** Your message was accepted and is this turn now |
| `chat_wait` | `position` number; `more` true or false; `eta_ms` number or null; `waited_ms` number | Useful. The place in line; 0 means the turn starts. `more`: the line is longer than VAF counts |
| `agent_message_update` | `role` string; `content` string; `round` number; `answer` true or false; `turnId` string or null | **Needed.** The agent's text. See the first rule below |
| `tool_update` | `subType` "start", "end" or "error"; `toolId` string; `name` string; `data` string or null; `aborted` "stopped" or "timeout"; `turnId` string or null; `timestamp` string | **Needed.** A tool starts or ends. See the rule for tools below |
| `gate_required` | `gate_id` string; `tool` string; `reason` string; `args_preview` string; `args_preview_truncated` true or false; `args_preview_redacted` number; `args_preview_neutralized` number; `command_categories` list; `cwd` string; `offer_standing` true or false; `always_trusts_folder` true or false | **Needed.** Ask the person. See the rule for questions below |
| `gate_decision` | `gate_id` string; `decision` "allow_once", "allow_chat", "allow_always" or "cancel"; `tool` string | **Needed.** Close the question with this id |
| `gate_expired` | `gate_id` string | **Needed.** The question was no longer open. Close it and say so |
| `message_complete` | `content` string; `turnId` string or null | **Needed.** The turn is over. `content` is its last text |
| `turn_left_queue` | `turnId` string; `dropped` true or false | **Needed.** With `dropped: true` the message was taken out of the line and never ran |
| `generation_stopped` | `subagentsKept` true or false | May ignore. Your Stop arrived. The turn is not over yet |
| `clear_last_assistant` | `round` number | Useful. Remove the text of this round of the running turn: the agent tries again |
| `agent_message_append` | `content` string; `role` string; `kind` string; `turnId` string or null | Useful. A complete message on its own, such as a reminder |
| `file_created` | `filePath` string; `title` string; `purpose` string; `toolId` string or null; `turnId` string or null | Useful. The agent made a file. Show a link |
| `session_unread` | none | Useful. There is something new in that chat |
| `error` | `code` string; `message` string; `command` string; `client_id` string | **Needed.** VAF refused what you sent. `command` is the `type` you sent. Decide by `code`; `message` is an English sentence for a person. `client_id` comes only with messages to rooms |

The codes a chat page can meet: `access_denied` (not a chat of this account, or no such chat),
`invalid_command` (a message without text or file), `failed` (VAF tried and could not), `unknown_type`
and `bad_frame` (a mistake in your page).

One chat row:

| Field | Type | Meaning |
|---|---|---|
| `id` | string | Send it as `id` in `load_session` and as `sessionId` in `chat` |
| `title` | string | The name |
| `kind` | "app_room", "chat" or "room" | **Show only the rows with "chat".** The others are rooms, which this page does not cover |
| `date` | string | The last change |
| `messageCount` | number | How many messages it holds |
| `source` | string or null | Where the chat comes from, null for the web |

One stored message:

| Field | Type | Meaning |
|---|---|---|
| `role` | string | `user`, `assistant` or `tool` |
| `content` | string | The text, or the result of the tool |
| `timestamp` | string | When |
| `turnId` | string | The turn, the same as in the live messages |
| `round` | number | The round, the same as in the live messages |
| `kind` | string | Present on a message VAF wrote itself, such as a reminder. Do not show it as the person's |
| `toolName` | string | For `tool`: the tool |
| `toolStatus` | string | For `tool`: `running`, `completed`, `error` or `unknown` (stopped, nobody knows how far it came) |
| `images` | list | Each `{name, url}`; `url` is ready for an `<img>` |
| `files` | list | Each `{name, path}`, files the agent made |

### One conversation

A person asks, the agent uses a tool that needs a yes, and answers. Your messages start with `>`,
VAF's with `<`. Ids are shortened.

```text
> {"type": "chat", "content": "Send Alice a note", "sessionId": "c1", "client_id": "7d1e..."}
< {"type": "chat_queued", "sessionId": "c1", "client_id": "7d1e...", "turnId": "t1"}
< {"type": "agent_message_update", "sessionId": "c1", "turnId": "t1", "round": 1, "role": "assistant", "content": "I will"}
< {"type": "agent_message_update", "sessionId": "c1", "turnId": "t1", "round": 1, "role": "assistant", "content": "I will send it."}
< {"type": "tool_update", "sessionId": "c1", "turnId": "t1", "subType": "start", "toolId": "k1", "name": "send_note", "data": "{\"text\": \"Hello\"}", "timestamp": "2026-01-05T10:00:01"}
< {"type": "gate_required", "sessionId": "c1", "gate_id": "g1", "tool": "send_note", "reason": "It sends something.", "args_preview": "{\"text\": \"Hello\"}", "offer_standing": true}
> {"type": "gate_response", "sessionId": "c1", "gate_id": "g1", "decision": "allow_once"}
< {"type": "gate_decision", "sessionId": "c1", "gate_id": "g1", "tool": "send_note", "decision": "allow_once"}
< {"type": "tool_update", "sessionId": "c1", "turnId": "t1", "subType": "end", "toolId": "k1", "name": "send_note", "data": "sent", "timestamp": "2026-01-05T10:00:09"}
< {"type": "agent_message_update", "sessionId": "c1", "turnId": "t1", "round": 2, "role": "assistant", "content": "Done.", "answer": true}
< {"type": "message_complete", "sessionId": "c1", "turnId": "t1", "content": "Done."}
< {"type": "turn_left_queue", "sessionId": "c1", "turnId": "t1", "dropped": false}
```

## The rules

**Text.** `content` is always the whole text so far. Replace what you show, never append. Keep one block
of text per `turnId` and `round`. A round's last words can arrive after its tool has started or ended.
They belong in the block above the tool. If `round` is missing, the text replaces the turn's last block.
The agent's reasoning comes inside the text as `<think>...</think>`, and the last one may still be open.
Show it folded, or leave it out. The rest is Markdown; the example shows it as plain text.

**The end.** A turn runs until its `message_complete`. That can come twice, and it can come for a turn
whose text you never got: show its `content` then. `generation_stopped` is not the end. Show Stop while
a turn runs, also when a chat you load says `isActive`.

**Tools.** Find a card by `turnId` and `toolId` together. A `start` makes a new card. The next call may
use the same id again once the first has ended, so forget a card's id at its `end` or `error`. `data` is
the input as JSON text on `start`, and the result on `end` and `error`, cut after 800 characters. With
`aborted`, say that the outcome is unknown. A tool may fail first with a note that a plan is required.
That is normal: the agent makes the plan and tries again.

**Questions.** Show `tool`, `reason` and `args_preview`. Offer the four answers: only this time, in this
chat, always, no. When `offer_standing` is false, offer only the first and the last. "Always" also trusts
the folder `cwd`, unless `always_trusts_folder` is false, so say so. If `args_preview_truncated` is true,
say that the text is cut; if `args_preview_redacted` is above 0, that secrets are hidden; if
`args_preview_neutralized` is above 0, that invisible characters are written out. Send the `gate_id` back.
The agent waits five minutes, then the answer is no. The question closes in every open window of the chat
when somebody answers.

**One chat at a time.** You get the live messages of the chat you opened or wrote to last. Ignore a
message whose `sessionId` is not the chat on screen. Three are the exception: `chat_queued` belongs to
the message you sent, and `message_complete` and `session_unread` say that another chat has something
new. `session_unread` can name a chat that is not in your list. Ignore that one.

**When the connection breaks.** Ask `/api/auth/me` again, then connect again: after 1 second, then 2,
then 4, up to 30. If `accountId` is another one than before, reload the page, because somebody else has
signed in. If you already show a chat, ignore the `history_update` with `autoLoad: true` and send
`load_session` for yours. A message you sent without getting its `chat_queued` may or may not have
arrived.

**Loading a chat.** After `history_update` comes one `live_replay`. While a turn runs, its text and its
tools are in there and not in `messages`. It can repeat a `tool_update` you
just got live. It is the same one when `turnId`, `toolId`, `subType` and `timestamp` are the same.
Give up after 15 seconds: a chat that cannot be read is sometimes answered with nothing.

**Never as HTML.** Put everything VAF sends into the page as text (`textContent`). The text comes from a
model, from web pages and from other people. Shown as HTML it could run code with the person's sign-in.

**Files.** The address of a file is `/api/file?path=` followed by the path, encoded with
`encodeURIComponent`.

## Working with a build tool

Any tool works that writes plain files with an `index.html`: Vite, Astro, a static export of Next.js.
Let it write into the folder VAF serves and reload the page.

- Your page can talk to VAF only from VAF's own address. A page on another address is refused.
- For a development server with live reload, start VAF with that server's address in
  `VAF_WEB_UI_DEV_ORIGIN`, let the server pass `/api` and `/ws` on to VAF, and sign in at VAF's address
  first. [WEB_UI.md](web-ui/WEB_UI.md#running-frontend-locally) shows it with VAF's own interface.
- The browser's console may say that a script "would" be blocked. That is a report. Nothing is blocked.
- Names in the browser's storage that start with `vaf_` belong to VAF. Use others.
- Use no service worker. It would stay in the browser after `vaf server ui reset` and keep showing your
  page. If you have one, unregister it before you go back.

## Where the rest is

- [WEBUI_WEBSOCKET_FLOW.md](web-ui/WEBUI_WEBSOCKET_FLOW.md): every message VAF knows, rooms and voice
  included.
- [OBSERVABILITY.md](OBSERVABILITY.md#event-types): the fields of a permission question in detail.
- [NETWORK_FEATURES.md](setup/NETWORK_FEATURES.md#7-authentication-endpoints): all sign-in requests, and
  tokens for programs that are not a browser.
- [EMBEDDING.md](EMBEDDING.md#build-your-own-ui): an interface in Python, without a web server.
- What changes between versions is in the [CHANGELOG](../CHANGELOG.md). A change that breaks a page
  raises `protocolVersion`.
