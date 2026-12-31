# Build your own web interface

VAF can show your web page instead of its own. Your page is a folder of plain files: HTML, CSS and JavaScript,
written by hand or made by any build tool. VAF serves the folder, signs people in, runs the agent and keeps
the chats. Your page talks to it over one WebSocket. This page is all you need. The finished example in
[examples/own_web_ui](../examples/own_web_ui) does everything described here in three files.

## Ten-minute start

No VAF yet, or no model? Skip to [Try it without a model](#try-it-without-a-model). Otherwise you need a VAF
that answers in its own web interface: follow the [README](../README.md#installation), create your account
and choose a model. Do this first: your own page has no settings window. You can always go back to VAF's.

1. Put the three files of [examples/own_web_ui](https://github.com/Veyllo-Labs/VAF/tree/main/examples/own_web_ui)
   into a folder of your own. (In a VAF you cloned, copy them before you change them, or `vaf update` stops.)
2. Tell VAF to serve the folder:

   ```bash
   vaf server ui set my-interface     # the path of your folder, with an index.html in it
   vaf server ui show                 # the folder in use, the address, and why a folder is refused
   vaf server ui reset                # back to VAF's own interface
   ```

3. Open the address `show` prints (usually `http://localhost:8001`) and sign in. You see your page.

Change a file and reload the page. VAF needs no restart, not even for `set` and `reset`. The page works
only at VAF's address: opened from the disk or from another port, VAF refuses it.

What to know about the folder ([more](web-ui/WEB_UI.md#serving-your-own-web-interface)):

- **Keep no secret in any file, pages included.** Everybody who can reach VAF can load the files; only the
  pages need a sign-in, and not even they in every case.
- **Serve only a folder you trust.** Its scripts run with the sign-in of everyone who opens the page.
- Write addresses from the top: `/style.css`, not `style.css`. `/about` shows `about.html`, and an address
  without a file shows your `404.html`, not `index.html`.

## Try it without a model

`vaf server ui try my-interface` shows your folder on a VAF of its own that answers from a script. It needs
no running VAF, no key and no Docker, only the package `vaf[server]`, and it keeps nothing. It answers the
messages and requests on this page: any other message gets an `error` with `unavailable`, any other request 403.

1. Open the address it prints, `http://127.0.0.1:8010`, and not `localhost`: a browser keeps one sign-in
   per name, so yours at `localhost:8001` stays. (If you use your VAF at `127.0.0.1`, that one ends.)
2. Choose an account. `carol` asks for the second step: an authenticator app takes the key the page shows,
   a new one at each start, and gives you six digits. A `login.html` in your folder is used instead.
3. Write one of the words it lists: you get a tool, a question, a file, a long answer you can stop, or a
   failure. Type `drop` in the terminal, and the connection breaks.

## Sign in

You build nothing. Whoever is not signed in and opens a page of yours is sent to `/login`. That is VAF's own
sign-in page, with the second step and the first setup. Afterwards VAF opens `/`. Everybody has to sign in,
also in a browser on the machine VAF runs on.

- **You must check before you connect:** `GET /api/auth/me` answers 200 with `{id, username, role}`
  for a signed-in browser, and 401 otherwise. On 401 go to `/login`. No answer, or any other one,
  means that VAF is not ready: try again in a moment.
- To sign out, send `POST /api/auth/logout` and then go to `/login`.
- The browser keeps the sign-in in a cookie that scripts cannot read, and sends it along by itself.

### If you want a sign-in page of your own

Put a `login.html` into the folder. VAF then shows yours. First check `protocolVersion` in the answer of
`GET /api/auth/needs-setup`, the way you do when you [connect](#connect). All bodies and answers are JSON:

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

A new VAF has no account yet, and with your own page the first setup is yours too. If VAF is set up
already, you need none of this. `GET /api/auth/needs-setup` also answers `{needs_setup, setup_code_required}`.
When `needs_setup` is true, `POST /api/auth/bootstrap` with `{username, password}` makes the first account,
and with `setup_code` too when `setup_code_required` is true (`vaf setup code` shows it on VAF's machine).
You get `{temp_token, user}`; go on with `setup-2fa`.

### Deleting an account

Only if your interface manages accounts; an administrator's sign-in is needed.
`DELETE /api/users/{id}?data=keep` or `?data=delete` deletes one. **Ask the person every time, with
"keep" chosen beforehand,** and say before that a deletion for good takes chats, files, memories and
the project folder and cannot be undone. Without `data` the data is kept. With `data=delete` send the
account's user name too, `&name=<username>`: without it, or with another one, nothing is deleted and
the answer is 400 with the code `name_needed`. Take it from what the person confirmed.

- `GET /api/users` has `data_can_be_deleted` in every row. Where it is false, offer only "keep": the
  data belongs to the owner of the computer.
- The answer has `data` (`"kept"`, `"deleted"`, `"partly_deleted"`) and `left`, a list of what is not
  gone. Each row has `part`, for a text of your own (`sign_ins`, `connections`, `chats`, `rooms`,
  `browser`, `environments`, `memories`, `projects`, `files`, `other`), `what` and `why` in English,
  and `shared: true` when somebody else uses it too (another account, or a guest in a room), so that
  it stays.
- A refusal has a `code`: `own_account`, `last_admin`, `owners_data`, `name_needed`,
  `end_not_recorded`, `ended_accounts_unreadable`, `not_finished` (something of it may be gone; read
  the list again). No answer, 502 or 504 says nothing: the deletion goes on in VAF.
- `GET /api/users/ended` lists the kept and the unfinished ones: `{accounts: [{id, name, at, state,
  left, can_be_deleted, name_only}]}`, `state` being `kept`, `ending` (access is left) or `deleting`
  (data is left). `DELETE /api/users/ended/{id}?name=<name of the entry>` deletes one for
  good, or tries again, and needs the name in the same way;
  `POST /api/users/ended/retry` tries the unfinished ones again and deletes no kept data.
- A new account can answer `code: "keyring_silent"` with `entries`, old connections whose passwords
  are in a keyring that does not answer. `POST /api/users/ended/forget-connection` with `{entry}`
  removes one, after you asked.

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
- If `auth_state` has not come after 15 seconds, close the socket and connect again.

VAF then sends the chat list (`session_list`), the newest chat (`history_update` with `autoLoad: true`),
what its running turn did so far (`live_replay`), and its open permission question, if there is one. The
newest chat is never a room. An account without any chat gets a new, empty one.

## The messages

"Turn" means one message of a person and everything the agent does to answer it. "Round" means one
stretch of the agent's text inside a turn: before a tool call and after it are two rounds. A chat runs one
turn at a time. A message sent meanwhile is fine: it waits in line.

### You send

| `type` | Fields | What it does |
|---|---|---|
| `load_session` | `id` string | Opens a chat. You get `history_update`, `live_replay` and an open question. When it cannot be opened, you get an `error` with `command` `load_session` instead, at once, and VAF goes on sending the chat you had |
| `new_session` | none | Makes a chat. You get `session_list`, then an empty `history_update` with the new `sessionId` |
| `get_sessions` | none | Asks for the chat list again |
| `chat` | `content` string; `sessionId` string; `client_id` string; `files` list | Sends a message. `client_id` is a UUID you make up (`crypto.randomUUID()`), it comes back in `chat_queued`. Anything that is not a UUID comes back as an empty string. `files` is a list of `{name, mimeType, data}` with `data` in base64 |
| `stop_generation` | `sessionId` string; `scope` "all" | Stops the reply, **and drops the messages of this chat that wait in line** (each gets a `turn_left_queue` with `dropped: true`). An open question ends with `gate_decision`. With `scope: "all"` also the helpers the agent started |
| `gate_response` | `gate_id` string; `sessionId` string; `decision` "allow_once", "allow_chat", "allow_always" or "cancel" | Answers a permission question |

### You receive

A field can be missing. Take a missing true or false as false. Two are different: a missing
`always_trusts_folder` counts as true, and whether `live` is there at all tells you something (see
`history_update`). `sessionId` names the chat a message belongs to. It is in every message about a chat and
is not repeated here. Times are the clock of VAF's machine, without a time zone: `2026-01-05T10:00:01.123456`.

`turnId` is null when VAF speaks by itself, for example about the result of a helper. Such text is one
message of its own, up to the next `message_complete` with null. That one only ends it: its text always came
before, so do not show its `content`.

| `type` | Fields | What to do |
|---|---|---|
| `auth_state` | `authenticated` true or false; `protocolVersion` number; `accountId` string or null; `username` string or null; `role` string or null; `chatFields` list | **Needed.** Check the version, keep `accountId`. If `authenticated` is not true, close the socket and ask `/api/auth/me` again. Ignore the rest |
| `session_list` | `sessions` list of chat rows | **Needed.** Draw the chat list. It is sorted already, the newest chat first, and replaces the old one. It does not come after a turn: ask with `get_sessions` |
| `history_update` | `messages` list of stored messages; `autoLoad` true or false; `isActive` true or false; `live` true or false; `currentStatus` string; `chatWait` object or null | **Needed.** Draw this chat from scratch. `isActive`: a turn is running or waits. `chatWait`: like `chat_wait`. With `live` (true or false) it is a chat that was loaded, and one `live_replay` follows. Without `live` it is a new, empty chat, or the chat on screen once more because VAF changed it, and no `live_replay` follows: draw it at once. Ignore `currentStatus` |
| `live_replay` | `events` list | **Needed.** Handle each event as if it had just arrived |
| `chat_queued` | `client_id` string; `turnId` string | **Needed.** Your message was accepted and is this turn now |
| `chat_wait` | `position` number; `more` true or false; `eta_ms` number or null; `waited_ms` number | Useful. The place in line; 0 means the turn starts. With `more` true it is this place or a later one: VAF stops counting at 20 |
| `agent_message_update` | `role` string; `content` string; `round` number; `answer` true or false; `turnId` string or null | **Needed.** The agent's text. **Replace what you show, never append.** See the first rule below. Ignore `answer`; `role` is always `assistant` |
| `tool_update` | `subType` "start", "end" or "error"; `toolId` string; `name` string; `data` string or null; `aborted` "stopped" or "timeout"; `turnId` string or null; `timestamp` string | **Needed.** A tool starts or ends. See the rule for tools below |
| `gate_required` | `gate_id` string; `tool` string; `reason` string; `args_preview` string; `args_preview_truncated` true or false; `args_preview_redacted` number; `args_preview_neutralized` number; `command_categories` list; `cwd` string; `offer_standing` true or false; `always_trusts_folder` true or false | **Needed.** Ask the person. See the rule for questions below |
| `gate_decision` | `gate_id` string; `decision` "allow_once", "allow_chat", "allow_always" or "cancel"; `tool` string | **Needed.** Close the question with this id |
| `gate_expired` | `gate_id` string | **Needed.** The question was no longer open. Close it and say so |
| `message_complete` | `content` string; `turnId` string or null | **Needed.** The turn is over. `content` is what the agent said |
| `turn_left_queue` | `turnId` string; `dropped` true or false | **Needed.** The turn is over, also when no `message_complete` came. With `dropped: true` it was taken out of the line and never ran |
| `generation_stopped` | `subagentsKept` true or false | May ignore. Your Stop arrived. The turn is not over yet. `subagentsKept`: a helper keeps working |
| `clear_last_assistant` | `round` number | Useful. Remove the text of this round of the running turn: the agent tries again |
| `agent_message_append` | `content` string; `role` string; `kind` string; `turnId` string or null | Useful. A complete message on its own, such as a reminder. With `role` `user` VAF wrote it: do not show it as the agent's or the person's words |
| `file_created` | `filePath` string; `title` string; `purpose` string; `toolId` string or null; `turnId` string or null | Useful. The agent made a file. Show a link. With `purpose` `check` it is a picture for the agent itself |
| `session_unread` | none | Useful. There is something new in that chat |
| `error` | `code` string; `message` string; `command` string; `client_id` string | **Needed.** VAF refused what you sent. `command` is the `type` you sent. Decide by `code`; `message` is an English sentence for a person. An `error` for `chat` is about your oldest message that has no `chat_queued` yet: VAF answers them in order. `client_id` comes only with messages to rooms |

The codes a chat page can meet: `access_denied` (not a chat of this account, or no such chat), `not_found`
(no such chat any more), `invalid_command` (no text and no file), `failed` (VAF could not, or cannot read the
chat), `unknown_type` and `bad_frame` (a mistake in your page), `unavailable` (not here, as on the test server).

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
| `turnId` | string | The turn, the same as in the live messages. Missing on tools and in old chats: the order of the list says what belongs together |
| `round` | number | The round, the same as in the live messages |
| `kind` | string | Present on a message VAF wrote itself, such as a reminder. Do not show it as the person's |
| `toolName` | string | For `tool`: the tool |
| `toolStatus` | string | For `tool`: `running`, `completed`, `error` or `unknown` (stopped, nobody knows how far it came). A tool the person refused can also say `completed` here: its `content` begins with `[CANCELLED]` |
| `images` | list | Each `{name, url}`; `url` is a file of VAF (below) or the picture itself (`data:`), ready for an `<img>` |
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
of text per `turnId` and `round`. The text of a round is there in full before its first tool starts. It can
be sent once more later: replace the block where it stands. If `round` is missing, the text replaces the
turn's last block, or is its first. The agent's reasoning comes inside the text as `<think>...</think>`,
and the last one may still be open. Show it folded, or leave it out.

**The end.** A turn is over at its `message_complete` or its `turn_left_queue`, whichever comes first. A
turn that VAF had to give up has only the second one. A second `message_complete` for the same turn changes
nothing. If you got no text of the turn at all, show the `content` of its `message_complete`.
`generation_stopped` is not the end. Show Stop while a turn runs, also when a chat you load says `isActive`.
A tool that is still open when its turn is over has an unknown outcome.

**Tools.** Find a card by `turnId` and `toolId` together. A `start` makes a new card. The next call may
use the same id again once the first has ended, so forget a card's id at its `end` or `error`. `data` is
the input as JSON text on `start`, and the result on `end` and `error`, cut after 800 characters. With
`aborted`, say that the outcome is unknown. An `error` whose `data` begins with `[CANCELLED]` is a tool the
person said no to, or stopped while it asked. The stored message of that tool begins the same way. A tool
may fail first with a note that a plan is required. That is normal: the agent makes the plan and tries again.

**Questions.** Show `tool`, `reason` and `args_preview`. A chat has one open question at most. Offer the four
answers only when `offer_standing` is true: only this time, in this chat, always, no. When it is false **or
missing**, offer only the first and the last. "Always" also trusts the folder `cwd`, unless
`always_trusts_folder` is false, so say so. If `args_preview_truncated` is true, say that the text is cut;
if `args_preview_redacted` is above 0, that secrets are hidden; if `args_preview_neutralized` is above 0,
that invisible characters are written out. Send the `gate_id` back. The agent waits five minutes, then the
answer is no. However the question ends (an answer in any window, Stop, the five minutes), a `gate_decision`
closes it.

**One chat at a time.** VAF sends you the live messages of one chat: the one you opened last, or the one you
wrote to if that was later. Ignore a message whose `sessionId` is not the chat on screen. These four types are
the exceptions:

- `history_update`. After `load_session`, take the one whose `sessionId` is the `id` you asked for, and put
  that chat on screen; if you asked for two chats, only the second counts. After `new_session`, take the first
  one that has no `live` and names a chat that is not on screen.
- `chat_queued`. It belongs to the message you sent.
- `message_complete`. Another chat has something new.
- `session_unread`. The same. It can name a chat that is not in your list: ignore it then.

What a person writes in another window of the same chat reaches you in no live message, only the agent's
answer does. Load the chat again to see it.

**When the connection breaks.** Ask `/api/auth/me` again, then connect again: after 1 second, then 2,
then 4, up to 30. If `accountId` is another one than before, reload the page, because somebody else has
signed in. If you already show a chat, ignore the `history_update` with `autoLoad: true` and send
`load_session` for yours. A message you sent without getting its `chat_queued` may or may not have
arrived: show it to the person again and let them decide. You need no ping. The browser answers VAF's.

**Loading a chat.** After a `history_update` with `live` comes one `live_replay`. While turns run or wait,
`messages` ends with what the person wrote for them, each with its `turnId`, the running one first. What the
agent did in a turn is in `messages` or in `live_replay`, never in both. Draw all in the order it arrives. The
same `tool_update` or `file_created` can come twice, live and in `live_replay`: draw it once. It is the same when
`turnId`, `toolId`, `subType` and `timestamp` (for a file `turnId` and `filePath`) are the same. Give up after
15 seconds, also on `new_session`: VAF says at once when a chat cannot be opened, but an older VAF may say nothing.

**A message that never ran.** You hear that a waiting message was dropped only while its chat is on screen. So
keep the `turnId` and the text of each message until its turn is over. When a chat you load says that
`isActive` is false and `messages` does not name that `turnId`, it was dropped, or VAF ended while it ran and
may have done part of it: tell the person so, and give the text back. If `isActive` is still true, load the
chat once more after the next `turn_left_queue`.

**Never as HTML.** Put everything VAF sends into the page as text (`textContent`). The text comes from a
model, from web pages and from other people. Shown as HTML it could run code with the person's sign-in.

**Markdown.** The agent writes Markdown. The example shows it as plain text. If you draw it: no raw HTML,
links only to `http`, `https` and `mailto`, and pictures only from VAF's own address. A picture from
elsewhere loads by itself, and a page the agent read could use its address to send the chat away.

**Files.** The address of a file is `/api/file?path=` followed by the path, encoded with
`encodeURIComponent`. The browser always saves it, also an HTML file, and never opens it as a page.

## Working with a build tool

Any tool works that writes plain files with an `index.html`: Vite, Astro, a static export of Next.js.
Let it write into the folder VAF serves and reload the page.

- A development server with live reload needs `VAF_WEB_UI_DEV_ORIGIN`:
  [the steps](web-ui/WEB_UI.md#a-development-server-for-a-page-of-your-own). **It must listen on this machine
  only.** Whoever reaches it counts as VAF's owner, without signing in.
- The browser's console may say that a script "would" be blocked. That is a report. Nothing is blocked.
- Names in the browser's storage that start with `vaf_` belong to VAF. Use others.
- Use no service worker: it would stay in the browser after `vaf server ui reset` and keep showing your page.

## Where the rest is

- [WEBUI_WEBSOCKET_FLOW.md](web-ui/WEBUI_WEBSOCKET_FLOW.md): all messages, rooms and voice included.
- [OBSERVABILITY.md](OBSERVABILITY.md#event-types): the fields of a permission question in detail.
- [NETWORK_FEATURES.md](setup/NETWORK_FEATURES.md#7-authentication-endpoints): all sign-in requests, and
  tokens for programs that are not a browser.
- [EMBEDDING.md](EMBEDDING.md#build-your-own-ui): an interface in Python, without a web server.
- [CHANGELOG](../CHANGELOG.md): what changes. A break raises `protocolVersion` (without `/ws`: `GET /api/version`):
  the number covers the messages and the HTTP requests on this page. Every other route under `/api` may change with a
  line there only, and so may keys inside `config`: they are settings, not message fields.
