# Telegram Integration

VAF provides a full-featured Telegram bot integration with support for text messages, voice messages, and bidirectional voice communication.

## Overview

The Telegram bridge allows users to interact with VAF through Telegram, supporting:

- **Text Messages**: Standard text-based conversations
- **Voice Messages**: Automatic transcription via the configured STT lane (local Whisper container by default, or a cloud provider via `speech_stt_provider` - see [SPEECH_FEATURES.md](../web-ui/SPEECH_FEATURES.md))
- **Voice Replies**: Agent responses as voice messages (TTS; local Piper container or a cloud provider via `speech_tts_provider`)
- **Incoming Documents**: PDF, DOCX, XLSX, PPTX, TXT, MD, CSV, JSON, XML – downloaded, text extracted via Librarian, passed to agent as context
- **Photos**: Placeholder – replies with "coming soon"; full OCR/Vision implementation planned
- **Multi-User Support**: User whitelisting with scope isolation
- **Memory Integration**: Conversations are stored in VAF's memory system

---

## Architecture

```
Telegram User
     │
     ▼ (voice/text message)
┌─────────────────────────────┐
│  Telegram Bot API           │
│  (python-telegram-bot)      │
└─────────────────────────────┘
     │
     ▼
┌─────────────────────────────┐
│  telegram_bridge.py         │
│  ├─ handle_message()        │  ◄── Text messages
│  ├─ handle_voice()          │  ◄── Voice messages
│  ├─ handle_document()       │  ◄── PDF, DOCX, etc. (extract → agent)
│  ├─ handle_photo()          │  ◄── Placeholder (OCR/Vision planned)
│  ├─ _transcribe_voice()     │  ◄── Whisper STT
│  └─ send_voice()            │  ◄── TTS response (vaf.core.telegram_send)
└─────────────────────────────┘
     │
     ▼
┌─────────────────────────────┐
│  VAF Agent                  │
│  (per-user session)         │
└─────────────────────────────┘
     │
     ▼
┌─────────────────────────────┐
│  Response Queue             │
│  _sender_loop()             │
└─────────────────────────────┘
     │
     ▼
Telegram User (text or voice reply)
```

---

## Configuration

### Bot Setup

1. Create a bot via [@BotFather](https://t.me/botfather) on Telegram
2. Copy the bot token
3. Configure it in **Settings → Connections → Telegram** (the wizard), or by hand in
   `~/.vaf/config.json`. A token pasted there is moved into the encrypted key ring the
   first time VAF reads it and removed from config.json; from then on it lives only in the
   ring (`vaf/core/channel_secrets.py`) and is never shown again:

```json
{
  "telegram_config": {
    "enabled": true,
    "bot_token": "YOUR_BOT_TOKEN",
    "bot_username": "your_bot_name",
    "verified": true,
    "whitelist": [
      {
        "telegram_user_id": "123456789",
        "telegram_username": "YourUsername",
        "user_scope_id": "00000000-0000-0000-0000-000000000001",
        "vaf_username": "admin"
      }
    ]
  }
}
```

### Configuration Options

| Key | Type | Description |
|-----|------|-------------|
| `enabled` | bool | Enable/disable Telegram bot |
| `bot_token` | string | Bot token from BotFather. Accepted here once; VAF moves it into the encrypted key ring and removes it from this file |
| `bot_username` | string | Bot username (without @) |
| `verified` | bool | Set to `true` after token verification |
| `whitelist` | array | List of authorized users |

### User Whitelist

Each whitelist entry maps a Telegram user to a VAF user scope:

| Field | Description |
|-------|-------------|
| `telegram_user_id` | Telegram user ID (numeric) |
| `telegram_username` | Telegram username |
| `user_scope_id` | VAF user scope UUID |
| `vaf_username` | VAF username for display |

An entry is added in one of two ways, both through the one writer (`vaf/core/channel_pairing.py`, `pair_telegram_account`):

- **Pairing by code (every account).** Settings → Connections → Telegram → **Pair my Telegram** asks `POST /api/telegram/pair` for a one-time code (ten minutes, one per account, spent by its first use). The account opens the returned `t.me/<bot>?start=<code>` link or sends `/start <code>` to the bot in a private chat; the running bot links the Telegram account that sent it to the account that asked, turns that account's Telegram switch on, and answers "Paired". `GET /api/telegram/pair` tells the card when it happened. A code never moves a Telegram account that another VAF account has paired: the bot says so, and only an admin can move it. The bot answers `/start` with a code only when the code is live; anything else goes on as before.
- **The setup wizard (admins).** The wizard's verification and `POST /api/telegram/whitelist-add` answer admins only, like the rest of the bot's setup; it links the verified Telegram account to the admin's own VAF account and may move one another account had.

A relay contact (`relay_whitelist`) is a person whose messages are passed on to one account, with a fixed reply and no tools. It is added in one of two ways, both through the one writer (`vaf/core/channel_pairing.py`, `pair_telegram_relay`):

- **Invite link (every account).** The relay card of the Telegram window (Settings, the gear) has **Invite a relay contact**, which asks `POST /api/telegram/relay-pair` for a one-time code on its own channel (ten minutes, one per account, spent by its first use; asking for one does not withdraw the account's own pairing code). The account sends the returned `t.me/<bot>?start=<code>` link to the person; when they open it, the running bot makes the Telegram account that sent the code a relay contact of the account that asked, turns that account's Telegram switch on, and answers "Done: what you write here is now passed on to <account> (VAF account). You will get a short fixed reply." `GET /api/telegram/relay-pair` tells the card when it happened; when the code is gone and no contact was added (it ran out, or the bot refused it), the card says so in one line. **Cancel** withdraws the code on the server (`DELETE /api/telegram/relay-pair`), so a link sent to the wrong chat stops working at once; closing the window only stops the card waiting and leaves the link live until it runs out. A link that was used, withdrawn or ran out gets no answer from the bot: the message is treated like any other `/start` from that person (a stranger is turned away silently, as every unknown sender is). A code never moves another account's relay contact (the bot says so, and only an admin can move it).
- **By Telegram id (admins).** `POST /api/telegram/relay-whitelist-add` answers admins only: an id typed into a form proves nothing about who holds it. An admin may move another account's relay contact. While no bot is set up (never, or disconnected) the relay writer writes nothing and the route answers 409.

An id that is on the whitelist, any account's own pairing, can never be a relay contact: the relay writer refuses it (the route answers 409, the bot says so), and pairing a Telegram account as an owner (`pair_telegram_account`) removes a relay entry with the same id in the same write, recorded as `channel_unpaired relay <id>`. That Telegram account is reached as its owner. Each entry records how it was proven (`paired_by`: `code` or `admin`); entries written before this rule have none and stay in place. An admin sees each one with its account in the Telegram window and can remove it; the security log has a `channel_paired relay <id>` event only for entries added since that event was recorded. A non-admin removes only their own relay contacts, an admin any, and the removal runs under the config lock like the writers. A non-admin's Telegram window shows only the activity rows written under their own account, whatever ids their relay list holds.

Each account's Telegram switch is enforced: the bot answers a paired account (its own pairing, its relay contacts and its contacts) only while that account's lane is on, and VAF sends to it there only then. Nothing is on while the bot is off; the local admin and every admin account ride the bot's switch; every other account needs its own switch on as well (`messaging_connections.channel_enabled_for_scope`; [USER_ISOLATION.md](../security/USER_ISOLATION.md#telegram) has the rule).

In addition, any Telegram user whose ID is stored in a VAF user's **Contacts** and set to **allowed** under **Let the agent reply** can write to that user's assistant (handled in the user's context, like a front office); while Inbound is on for Telegram, so can anybody the owner has not decided about, but only while exactly one account is paired on the bot (whitelist and relay entries together): the bot is shared by every account on the install, so with several owners such a sender cannot be attributed to one of them and gets no reply. A contact set to **blocked** cannot write in either way. The bridge checks the config whitelist first, then the relay whitelist, then the contact's own state. A relay entry may precede the contact books because it is proven: the person sent the account's code to the bot, or an admin added the id.

### Proactive send (send_telegram)

The agent can send you messages via Telegram (e.g. "send me the result via Telegram") using the `send_telegram` tool. Resolution (`messaging_connections.telegram_chat_id_of`) uses: (1) the stored chat (the one you last wrote from), only while it is one of your own paired Telegram ids, or (2) your first paired id. Your paired ids are the whitelist entries of your account, matched by scope alone; an entry or a lane without a scope is the local admin's, as the bot's lane switch reads it, and a username never decides. The relay whitelist and your contacts are never among them. The bridge offers the chat of every sender it admits, and the store keeps it only when it is one of your paired ids, so a contact, a relay contact, somebody the open Inbound answered or a group chat never becomes the place VAF reaches you. A stored chat that is not one of your paired ids (released versions stored every admitted sender's) is removed before anything is sent and recorded once as the security event `owner_endpoint_reset`.

Proactive delivery now works in both the main VAF process and in background/subprocess runs such as scheduled automations. When the current process has the live Telegram bridge callback, `send_telegram` hands a text or a voice message to the normal in-process queue. When it does not, and for a document in every process, the tool uses a direct Telegram Bot API send using the configured bot token (`vaf.core.telegram_send.send_telegram_message`). The Bot API calls live in the engine, not in the bridge: the bridge's sender thread posts through the same module (`post_text`, `send_voice`), so a process without the bridge, and an application built on VAF, sends with nothing from `vaf.api` loaded. The two senders differ on purpose in one point: the bridge sends the text when a voice reply fails, because a person is waiting for the answer; `send_telegram_message` returns the failure, because the tool reports to the agent what happened. This avoids false "sent" reports from background runs and makes delivery errors visible to the caller.

---

## Message Handling

### Inbound Messages

- **A password in a message**: when the agent stores a credential it read in one of your messages (`store_credential`), the bridge tries to delete that message in the Telegram chat. It is an attempt, not a promise: a bot may delete a person's message in a private chat only for 48 hours, the Bot API can refuse, and a message that arrived before the bridge last started is not found, because the bridge keeps the chat's recent text messages in memory only - it needs them to find the message at all, because a debounced burst is one turn and only its text says which message carried the value (`_remember_inbound`, `_forget_listener` in `vaf/api/telegram_bridge.py`). The outcome is logged in `telegram_reply_<date>.log` (`CREDENTIAL_MESSAGE deleted` / `not deleted`, with chat and message id). The value is replaced everywhere VAF keeps the chat as well ([CONNECTIONS.md](CONNECTIONS.md)).
- **Debouncing**: Incoming messages are buffered per chat. After each message, the bridge waits a short period (default 5 seconds, configurable). If another message arrives in that period, the timer resets and the new text is appended. When no further message arrives for the full period, the combined text is sent as a single prompt.
- **Cross-Channel Synchronization**: **New:** Activity on Telegram is now synchronized with Thinking Mode.
  1. **History Sync:** If the background Thinking Agent asks you a question via Telegram, that question is automatically persisted to your Telegram chat history. When you reply, the Main Agent sees the full context of the background question.
  2. **Unified Activity (No Interruptions):** Sending a Telegram message immediately resets the idle timer for your entire logical user (including WebUI and Admin aliases), ensuring Thinking Mode does not start during an active conversation.

### Replies

- **Internal Filtering**: You receive only the agent’s final reply. Internal reasoning blocks (`<think>` and `<thinking>` in any case, `<redacted_reasoning>`, also a block the model never closed, which cuts the reply there) and raw tool-call JSON are automatically removed from replies. The marks are the same as for the web chat's answer (`strip_think_blocks`), read block by block: a block ends at its first closer, because a messenger reply can join several rounds of one turn, and reading from the first opener to the last closer, as the web answer does, would remove the answers between them. Named boundary: text before a closer that has no opener (`plan</think>Answer`) is sent, without the closer, because nothing marks it as reasoning.
- **System Log Suppression**: Pure internal system logs (e.g. "API returned empty responses") are never sent to Telegram.
- **Formatting rendering**: Outgoing text replies are sent with Telegram HTML parse mode when formatting markers are present, so common markdown-like output renders correctly in chat (for example `**bold**`, `` `inline code` ``, code fences, and links). If Telegram rejects parsed entities, VAF automatically falls back to plain text delivery.

---

## Voice Message Support

### Incoming Voice Messages

When a user sends a voice message:

1. **Download**: Audio file is downloaded from Telegram (OGA/Opus format)
2. **Transcription**: Sent through the shared speech client (`vaf/core/speech_client.py`): the provider set in Settings first, the Whisper container only on the Full profile
3. **Language Detection**: The lane returns the detected language
4. **Processing**: Transcribed text is processed by the agent
5. **Voice Reply**: Response is synthesized and sent as voice message

### Transcription Flow

```python
# Excerpt: the download through the Bot API, the known-bad check and the cleanup are left out.
async def _transcribe_voice(bot_token: str, file_id: str) -> tuple[Optional[str], Optional[str]]:
    ...  # download the voice note to temp_path
    from vaf.core import speech_client
    text, language = speech_client.transcribe(temp_path, mime="audio/ogg", filename="voice.ogg")
    if not text:
        return None, None
    return text, language or "en"
```

### Voice Reply Flow

```python
# vaf/core/telegram_send.py (excerpt: the send through the Bot API and the error handling
# are left out). user_key is the sender's scope, which the bridge remembers per chat.
async def send_voice(bot_token: str, chat_id: str, text: str, language: str, *,
                     user_key: Optional[str] = None) -> bool:
    from vaf.core import speech_client
    # The text-to-speech provider first; the TTS container only on the Full profile.
    audio_data = speech_client.synthesize(text, language, want_format="ogg", user_key=user_key,
                                          deadline_s=speech_client.WAIT_LIVE_S)
    ...  # send audio_data as a voice note
```

### Language Detection

The speech-to-text lane (the provider, or Whisper on the Full profile) detects the spoken language and returns it:

```json
{
  "text": "Hallo, wie geht es dir?",
  "language": "de"
}
```

VAF uses this to:
- Route the response to the correct TTS voice (German, English, French)
- Maintain conversation language consistency
- Enable multilingual voice conversations

---

## Message Handling

### Text Messages

```python
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle incoming text messages."""

    # 1. Verify user is whitelisted
    user = get_whitelisted_user(update.effective_user.id)
    if not user:
        return  # Silently ignore non-whitelisted users

    # 2. Get or create session
    session = get_or_create_session(user["user_scope_id"])

    # 3. Queue message for processing
    await queue_message(
        chat_id=update.effective_chat.id,
        text=update.message.text,
        user_scope_id=user["user_scope_id"]
    )
```

### Voice Messages

```python
async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle incoming voice messages."""

    # 1. Verify user is whitelisted
    user = get_whitelisted_user(update.effective_user.id)
    if not user:
        return

    # 2. Get voice file ID
    voice = update.message.voice
    file_id = voice.file_id

    # 3. Transcribe via Whisper
    text, detected_lang = await _transcribe_voice(bot_token, file_id)

    if not text:
        await update.message.reply_text("Could not transcribe voice message.")
        return

    # 4. Queue with voice language for TTS reply
    await queue_message(
        chat_id=update.effective_chat.id,
        text=text,
        user_scope_id=user["user_scope_id"],
        voice_lang=detected_lang  # Triggers voice reply
    )
```

---

## Response Queue

VAF uses a response queue and one sender thread to handle message sending. The thread posts
through the engine's sender, `vaf.core.telegram_send`, and falls back to text when a
voice reply fails. Documents do not wait here (see below), so the queue holds no open file; it has
no upper bound, and an entry is one short text. A chat whose person sent a voice note is answered aloud: the pending
voice reply is the shared table in `vaf.core.channel_reply` (key: the chat id), which the
runner clears when a failed turn answers in text.

```python
# Simplified from vaf/api/telegram_bridge.py
def _sender_loop(bot_token: str):
    while True:
        chat_id, text, voice_lang = _outgoing_queue.get()   # voice_lang may be missing
        voice_lang = voice_lang or take_voice_reply("telegram", chat_id)
        if voice_lang and telegram_send.send_voice_blocking(
                bot_token, chat_id, text, voice_lang, user_key=_voice_reply_scope.get(chat_id)):
            continue
        telegram_send.post_text(bot_token, chat_id, text)
```

### Response Item Structure

| Field | Type | Description |
|-------|------|-------------|
| `chat_id` | string | Telegram chat ID |
| `text` | string | Response text |
| `voice_lang` | string | Language code for TTS (optional). Set when user sent voice (auto-reply) or when agent calls `send_telegram` with `voice_lang` (proactive voice). |
| `user_scope_id` | string | VAF user scope UUID |

### Proactive Document Delivery

When the user asks for a document (e.g. "Send me the contract") via Telegram, the agent uses `send_telegram` with `file_path`:

```
send_telegram(message="Here is your contract", file_path="/path/to/invoice.pdf")
```

The tool sends the file itself via the `sendDocument` API with the message as caption (`telegram_send.send_telegram_message`), in VAF's own process as in background runs, and its answer says whether Telegram took it. Supports PDF, DOCX, and other document types.

A document may have up to 50 MB, Telegram's limit for a bot (`Channel.file_limit` in `vaf/core/channels.py`). A larger one is refused before it is read, and the answer names the limit. When Telegram is the main messenger, `send_to_user` and an automation's result send the text first and the document after it, both directly; a text of more than 4096 characters goes out in parts, as an answer in the chat does. A part Telegram puts off (429) is sent once more after the pause it names, at most 10 seconds for one text. With a document behind it, no further part starts once the text has taken 45 seconds; a text alone has no such limit. When a later part does not get through, the document still follows, `send_to_user` says up to which words the text arrived, so that only the rest is sent again, and the person reads the same in a message after the document. When Telegram does not take that message either, it becomes a notification in the web UI. A later part that was sent and whose answer never came (a time-out, or a connection that broke) may have arrived; one that found no connection did not. Both are told when it may have, and the agent asks before it sends the rest. The chat history holds the beginning that arrived, not the whole text. A long text without a file goes through the bridge's queue, and there a break is only logged.

The upload has 30 seconds and one more per MiB, at most 75 (`telegram_send._upload_timeout`), so a document of 50 MB needs about 5.5 Mbit/s of upload; Telegram's answer has another 30. A connection or an upload that breaks off is a failure. When the document was uploaded and no answer came, it may have arrived (`outgoing_file.ArrivalUnknown`, for a caller that passes `raise_unclear=True`): the tool says so and tells the agent not to send it again unasked.

### Proactive Voice Delivery

When the user asks for a voice message via Telegram (e.g. "send it as voice via Telegram"), the agent uses `send_telegram` with `voice_lang`:

```
send_telegram(message="Here is the summary", voice_lang="de")
```

The bridge synthesizes audio via TTS and sends it as a Telegram voice message. In background/subprocess runs, `send_telegram` can also send the voice message directly through the Bot API path (`telegram_send.send_telegram_message`) if no in-process bridge callback is available.

**Path resolution:** The `file_path` argument supports:
- Absolute paths (e.g. `C:\Users\...\Downloads\file.pdf`)
- Folder aliases: `Downloads`, `Desktop`, `Documents` (and German variants like `Herunterladen`) resolve to the user's home directory
- Relative paths with aliases (e.g. `Downloads\file.pdf`) are resolved correctly regardless of the agent's working directory

### Incoming Documents (User → Agent)

When the user sends a **document** (PDF, DOCX, XLSX, PPTX, TXT, etc.) via Telegram:

1. Bridge downloads the file via Telegram Bot API
2. Librarian extracts text (pdfplumber → Markdown, python-docx, OCR for scanned PDFs)
3. Agent receives: `[Document: filename.pdf] (User caption if any)\n\n--- Document content ---\n{extracted text}`

The agent can then answer questions about the document, summarize it, or extract data.

The extracted text is inlined for the current turn and **additionally indexed for attachment RAG** (when `attachment_rag_enabled` is on), so it stays retrievable in later turns of the conversation.

**Supported formats:** `.pdf`, `.docx`, `.xlsx`, `.pptx`, `.xls`, `.txt`, `.md`, `.csv`, `.json`, `.xml`

### Incoming Photos (Vision)

When the user sends a **photo**, the bridge downloads the highest-resolution rendition and routes it to the **vision pipeline** - the same path the Web UI uses for image attachments:

1. Bridge downloads the photo and persists it to the user's attachments folder (`_persist_attached_images_to_files`)
2. The image is attached to the agent turn via `metadata["images"]` (referenced by path)
3. The vision backend generates a base description; the agent can call `analyze_image` for details on demand

An image sent as a **file** (uncompressed document) is detected by MIME type and routed to the same vision path (attachment RAG intentionally skips `image/*`).

> **Requires a vision model.** Configure `vision_provider` / `vision_model` (Settings → AI & Model). Without one, the image is received but not described.

### Reading Telegram history (agent tools)

Incoming and outgoing Telegram messages are recorded in a searchable, per-user message store, so the agent can recall past conversations - the Telegram counterpart of the WhatsApp read tools:

- `read_telegram_chat` - read a Telegram chat's recent messages (defaults to the user's own chat)
- `find_telegram_messages` - search Telegram messages by keyword
- `inbox` (channel `telegram`) - list the Telegram chats that have stored messages, with unread and who waits (see [INBOX.md](INBOX.md))

They respect per-user scope isolation. History that predates this feature is imported into the store once, on first use.

---

## Docker Requirements

For voice message support with the local speech lane, ensure these containers are running
(`vaf repair` starts them on the Full installation profile; the Lean profile has none and
transcribes and speaks through the speech providers set in Settings):

```bash
vaf repair
```

Required on the Full profile for the local speech lane (a Lean installation runs neither):
- `vaf-stt` (port 5003) - Whisper STT for transcription
- `vaf-tts` (port 5002) - Piper TTS for voice synthesis

### Verify Services

```bash
# Check STT
curl -X POST "http://localhost:5003/asr?encode=true&output=json" \
  -F "audio_file=@test.wav"

# Check TTS with OGG output
curl -X POST http://localhost:5002/synthesize \
  -H "Content-Type: application/json" \
  -d '{"text": "Test", "format": "ogg"}' \
  -o test.ogg
```

---

## Idle Timeout

To conserve resources, Telegram sessions can have an idle timeout:

```json
{
  "telegram_idle_timeout": 120,
  "telegram_debounce_seconds": 5
}
```

| Setting | Default | Description |
|---------|---------|-------------|
| `telegram_idle_timeout` | 120 | Minutes before idle session cleanup |
| `telegram_debounce_seconds` | 5 | Debounce time for rapid messages |

---

## Activity Tracking

VAF tracks Telegram activity for session management:

```json
{
  "telegram_config": {
    "chat_activity": [
      {
        "chat_id": "123456789",
        "user_scope_id": "00000000-0000-0000-0000-000000000001",
        "ts": 1770322598.073,
        "direction": "in"
      }
    ]
  }
}
```

---

## Troubleshooting

### Bot Not Responding

1. **Check bot is enabled:**
   ```json
   "telegram_config": { "enabled": true }
   ```

2. **Verify token:**
   ```bash
   curl https://api.telegram.org/bot<YOUR_TOKEN>/getMe
   ```

3. **Check user is whitelisted:**
   Verify `telegram_user_id` in whitelist matches your Telegram ID.

### Proactive Send Fails From Automation Or Background Task

1. **Check that Telegram is configured and verified:**
   `telegram_config.enabled` and `telegram_config.verified` must be set and a bot token must be stored (the key ring, see Token Security).

2. **Check that the user can be resolved:**
   `send_telegram` still needs a valid chat target: a whitelist entry of the user's own account with a Telegram id (paired in Settings, Connections, Telegram). A stored chat from an earlier message counts only while it is one of those ids.

3. **Interpret the error literally:**
   If `send_telegram` returns a failure, delivery did not succeed. Background runs no longer silently treat a missing bridge callback as success.

### Voice Transcription Fails

1. **Check STT container:**
   ```bash
   docker logs vaf-stt
   ```

2. **Test STT directly:**
   ```bash
   curl -X POST "http://localhost:5003/asr?encode=true&output=json" \
     -F "audio_file=@test.oga"
   ```

### Voice Reply Not Sending

1. **Check TTS container:**
   ```bash
   docker logs vaf-tts
   ```

2. **Test TTS OGG output:**
   ```bash
   curl -X POST http://localhost:5002/synthesize \
     -H "Content-Type: application/json" \
     -d '{"text": "Test", "format": "ogg"}' \
     -o test.ogg

   # Verify file
   file test.ogg
   # Should show: Ogg data, Opus audio
   ```

### Get Your Telegram User ID

1. Send a message to [@userinfobot](https://t.me/userinfobot) on Telegram
2. It will reply with your user ID

---

## Security

### User Whitelisting

Only users in the whitelist can interact with the bot. Non-whitelisted users are silently ignored.

### Scope Isolation

Each whitelisted user is mapped to a VAF user scope, ensuring:
- Separate memory contexts
- Isolated conversation history
- Per-user agent sessions

### Token Security

- The token lives in the encrypted key ring, not in `~/.vaf/config.json`; `vaf secure status`
  names one still left in config.json until it moves
- The config API never returns it, and **Disconnect** removes it from the ring
- Never commit tokens to version control
- The Bot API carries the token in every request URL
  (`api.telegram.org/bot<TOKEN>/...`). VAF sets the `httpx`/`httpcore`
  loggers to WARNING in the Telegram bridge so request URLs (and the token)
  never reach the terminal or log files - do not raise these loggers back to
  INFO/DEBUG when debugging.
- A failed request's exception quotes that URL too ("Max retries exceeded with url:
  /bot<TOKEN>/sendMessage"). `vaf.core.telegram_send` takes the token out of it
  (`without_token`, as `[TELEGRAM_BOT_TOKEN]`, also percent-encoded and in the form requests
  writes into the URL, which matters for a stored token with a space, an umlaut or a `%`)
  before the text becomes a send's result, which the agent reads, or a line of the
  `telegram_reply` log or the bridge's logger, and those lines carry no traceback, which
  would repeat it.
- If you ever shared terminal or log output containing
  `api.telegram.org/bot...`, revoke the token via @BotFather and enter the
  new one in Settings.

---

## Related Documentation

- [SPEECH_FEATURES.md](../web-ui/SPEECH_FEATURES.md) - TTS/STT technical details
- [DOCKER_SERVICES.md](../setup/DOCKER_SERVICES.md) - Container setup
- [MEMORY_SYSTEM.md](../memory/MEMORY_SYSTEM.md) - Memory and user scopes
