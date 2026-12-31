# Speech Integration (TTS & STT)

This document provides comprehensive documentation for VAF's Text-to-Speech (TTS) and Speech-to-Text (STT) capabilities across all interfaces: CLI, Web UI, and Telegram.

## Overview

VAF's speech processing is local by default: Docker containers provide high-quality neural TTS (Piper) and Whisper-based STT. Optionally, an admin can select a cloud voice provider per direction (TTS: ElevenLabs or OpenAI; STT: Veyllo, ElevenLabs, or OpenAI); the local lane remains the fallback. The system supports multiple languages and interfaces.

### Key Features

- **Local by Default**: All processing runs locally via Docker unless an admin selects a cloud voice provider
- **Optional Cloud Providers**: ElevenLabs and OpenAI for TTS and STT, plus Veyllo for STT (`veyllo-transcribe`), selectable independently (`speech_tts_provider` / `speech_stt_provider`), with automatic fallback to the local lane on any API error on the Full profile (the Lean profile has no local lane and reports the error)
- **Multi-Language Support**: Automatic language detection and routing to appropriate TTS voices
- **Multi-Interface**: Speech works across CLI, Web UI, and Telegram
- **Bidirectional Voice**: Telegram and WhatsApp support receiving and sending voice messages (STT for incoming, TTS for outgoing)
- **Browser-Native Audio**: Web UI handles audio conversion client-side for optimal compatibility

---

## Architecture

### Docker Services

| Service | Container | Port | Purpose |
|---------|-----------|------|---------|
| TTS Multi-Lang | `vaf-tts` | 5002 | Piper TTS (single container, multi-language, voices installed on demand) |
| STT | `vaf-stt` | 5003 | Whisper ASR (onerahmet/openai-whisper-asr-webservice) |

### Core Components

```
vaf/
├── core/
│   ├── speech.py              # SpeechManager (TTS/STT engine)
│   ├── speech_fillers.py      # Filler phrases by language
│   └── agent.py               # Integration: _speak(), _speak_filler()
├── harness/
│   └── web_server.py          # WebSocket handlers for Web UI speech
├── api/
│   ├── telegram_bridge.py     # Telegram voice message handling
│   └── whatsapp_bridge.py      # WhatsApp voice (STT + TTS reply)
docker/
└── tts-multilang/
    ├── app.py                 # Flask TTS API with multi-voice support
    ├── Dockerfile             # Container build with ffmpeg
    └── requirements.txt       # Python dependencies
```

---

## Text-to-Speech (TTS)

### Engines

VAF supports multiple TTS engines configured via `speech_tts_engine`:

| Engine | Description | Use Case |
|--------|-------------|----------|
| `docker` | HTTP TTS service (Piper in container) | **Recommended** - Best quality |
| `chatterbox` | Chatterbox-style HTTP TTS server (`speech_tts_chatterbox_url`) | Alternative HTTP TTS backend |
| `piper` | Local Piper binary (`bin/piper/`), downloaded on first use, checked against its pinned SHA-256 | Offline without Docker |
| `system` | macOS `say` command only (pyttsx3 removed - caused 1-4 GB RAM explosion on Windows via SAPI/comtypes) | macOS fallback only |

When `speech_tts_provider` is set (`elevenlabs` or `openai`), the cloud lane takes
precedence over `speech_tts_engine`. On any provider error (quota, rate limit,
network) the request falls back to the configured local engine; on the Lean profile only
to an engine that runs no local model (`chatterbox`, `system`). See
[Cloud provider lane](#cloud-provider-lane-elevenlabs--openai).

### Multi-Language Docker TTS

The `vaf-tts` container (`docker/tts-multilang`) supports multiple languages with automatic voice selection:

**Supported Languages and Voices:**

| Language | Voice Model | Quality |
|----------|-------------|---------|
| German (de) | `de_DE-thorsten-medium` | Medium |
| English (en) | `en_US-hifi_tts_92-medium` | Medium |
| French (fr) | `fr_FR-siwis-medium` | Medium |
| Spanish (es) | `es_ES-carlfm-x_low` | Extra low |
| Italian (it) | `it_IT-riccardo-x_low` | Extra low |
| Dutch (nl) | `nl_NL-mls-medium` | Medium |
| Polish (pl) | `pl_PL-gosia-medium` | Medium |
| Portuguese (pt) | `pt_BR-faber-medium` | Medium |
| Russian (ru) | `ru_RU-dmitri-medium` | Medium |
| Ukrainian (uk) | `uk_UA-ukrainian_tts-medium` | Medium |
| Chinese (zh) | `zh_CN-chaowen-medium` | Medium |

The container installs a voice on demand (Settings > Voice & Speech) from the table in
`docker/tts-multilang/models.json`; see
[Where Piper and its voices come from](#where-piper-and-its-voices-come-from).
Portuguese is the Brazilian voice: Piper's European Portuguese voice has a non-ASCII name,
which VAF's voice paths do not take.

### Which voices VAF offers

VAF offers only voices whose licence allows any use, commercial use and redistribution
included: MIT, Apache-2.0, BSD, CC-BY-4.0, CC0-1.0 or public domain
(`ALLOWED_WEIGHT_LICENCES` in `vaf/core/speech_pin.py`, the rule in
[THIRD_PARTY.md](../legal/THIRD_PARTY.md#container-images-and-model-weights), where each
voice has its row). A voice fine-tuned from another model carries that model's licence
too: most published Piper voices started from `en_US-lessac`, which is licensed for
non-commercial use only, so they are not offered whatever their own data allows. The
manifest records per voice its licence, its dataset, the model it started from and its
`MODEL_CARD` (by digest); a voice whose licence is not on the list is never downloaded.

Piper on your computer (`speech_tts_engine = piper`) has a second limit: the pinned Piper
program, from 2023, cannot read most voices published since 2025 (their phonemes have
more than one codepoint, which it refuses, and it reads only espeak and plain-text
phonemes). The voices of the computer are therefore the ones both checks allow:

| Language | Voice | Licence |
|----------|-------|---------|
| English (en) | `en_US-ljspeech-high` | public domain |
| German (de) | `de_DE-mls-medium` | CC-BY-4.0 |
| French (fr) | `fr_FR-mls-medium` | CC-BY-4.0 |
| Spanish (es) | `es_ES-carlfm-x_low` | public domain |
| Italian (it) | `it_IT-riccardo-x_low` | BSD-3-Clause |
| Icelandic (is) | `is_IS-bui-medium` | CC-BY-4.0 |
| Swedish (sv) | `sv_SE-nst-medium` | CC0-1.0 |
| Ukrainian (uk) | `uk_UA-ukrainian_tts-medium` | CC0-1.0 |
| Kazakh (kk) | `kk_KZ-issai-high` | CC-BY-4.0 |
| Greek (el) | `el_GR-rapunzelina-medium` | CC0-1.0 |
| Dutch (nl) | `nl_NL-mls-medium` | CC-BY-4.0 |

Any other language is read by the English voice, and VAF says so once per language, by the
language's own name ("There is no voice for Türkçe (tr) in this VAF release; the English
voice reads it."). A speech
recognition language is not affected: Whisper still understands every language it knows.

Voices an earlier VAF downloaded and this release no longer offers are deleted from
`models/voices/` the first time VAF prepares a Piper voice after the update, by their exact
names (the `.onnx` and `.onnx.json` of each voice in `SpeechManager.RETIRED_VOICES`), never
by a pattern; a folder or any other file there stays, a link is removed without touching what
it points to, and VAF says how many voices it removed and how much space that freed (a link,
or one name of a file that has another, frees nothing and adds nothing to the space freed). A file
that cannot be removed (in use on Windows) is tried again at the next start. The speech
container removes the voices of the languages it no longer offers at its start (`retired`
in its table: Japanese and Turkish, for which no voice with such a licence exists) and
installs again any voice that is not the pinned one (see below).

### Where Piper and its voices come from

Every file VAF itself fetches for Piper, the Piper voices, the speaker models and the
turn-end model is checked against a SHA-256 and a size recorded with the release, in
`vaf/core/speech_assets_pin.json` (written by `scripts/pin_speech_assets.py`, see
[RELEASING.md](../setup/RELEASING.md)), before it is unpacked, loaded or run. Not covered:
the speech-to-text weights (the in-process faster-whisper models and the Whisper weights
inside the `vaf-stt` container, which openai-whisper itself checks), the speech container
images and the `piper-tts` package inside the TTS image, and a local voice-call model.

Each download writes its own partial file next to the destination and renames it into
place only when that file's own bytes matched, so two downloads of the same file at once
cannot mix their bytes; a download that sends more than the recorded size is stopped
there. The size is required: a download without a positive pinned size is refused before
anything is fetched. A partial file a killed download left behind is removed by the next
download of the same file once nothing was written to it for an hour. Named boundary: a
transfer that stalls for an hour can lose its partial file that way; that download then
fails, and the destination still only ever receives verified bytes. Downloaded files are
readable by their owner only (mode 0600 on Linux and macOS).

- **The Piper program** (`speech_tts_engine = piper`): the archive of Piper release
  `2023.11.14-2` for this computer. It is downloaded into `bin/piper.staging/`, unpacked
  there the same way as llama.cpp (tarfile's data filter, at most 512 links, every link
  checked again after the archive's `piper/` folder is lifted), and its `piper` program
  must have the recorded digest; only then is `bin/piper/` replaced as a whole folder. A
  download that does not match changes nothing. An installed Piper counts as installed only
  when its program has the recorded digest (checked once per process) and no link in its
  folder leads outside it (and `bin/piper/` is not itself a link), so a Piper of another
  build is replaced on its next use. Named boundary: the libraries and `espeak-ng-data` next
  to a matching program are not compared (the manifest holds no digest of the whole folder
  yet), so an install an earlier VAF unpacked keeps its other files as they are. The install
  runs under a file lock (`bin/.piper.lock`); a second VAF process says it is waiting. On
  Apple Silicon the program of Piper's macOS arm64 archive is an x86_64 build (measured:
  both macOS archives hold the same program), so it runs through Rosetta 2.
- **The Piper voices** (on the host, `models/voices/`): from one pinned commit of
  `rhasspy/piper-voices`, both the `.onnx` model and its `.onnx.json`. A voice already
  there with the recorded digest is kept, a truncated or different one is fetched again, and
  bytes that do not match are never written under the voice's name. A voice whose download
  did not match, or that the server refused (a 4xx answer), is not fetched again until VAF
  starts anew; a server error (5xx) or a connection that failed is tried again at the next
  reply. A voice whose licence is not on the list, or that the pinned Piper cannot read, has
  no download at all ([Which voices VAF offers](#which-voices-vaf-offers)).
- **The speech container's voices**: the same commit, from `models.json`; both files of a
  voice are staged in a folder of their own, which replaces the installed folder whole only
  when both matched (so an installed pair is never a mix of two downloads); a mismatch ends
  the install with an error, and the language card in Settings shows that error (wrapped,
  up to three lines; below the `lg` width the card takes the full row). A second install of a language that
  is downloading is answered with the running one. A language counts as installed only
  when its installed pair is the pinned voice: the model of the pinned size and the
  settings with the pinned digest (hashed once per process). A voice an earlier VAF
  installed under the same language (another build or another speaker) is therefore not
  installed and never synthesized; at its start the container installs the pinned one
  again, one language after another in the background, with the progress on the language
  card, and the server answers meanwhile. Named boundary: the model file itself is
  identified by its size and its settings, not hashed again at every start.
  Named boundary: a container killed between the two renames of that swap, or a rename
  back that fails, leaves the language shown as not installed with its old voice whole in
  `.<lang>.previous`; the next start of the container, or the next install of that
  language, puts it back before anything else. Removing a language removes such a kept
  voice first and the installed folder last, so once the kept voice is fully removed, a
  removal cut short cannot bring the older voice back. The kept folder is deleted file by
  file, though: a removal killed while that is still going on, for a language with no
  installed folder, leaves part of it, and the next start puts that part back. With both
  files left, the older voice is installed again whole; with one, the language stays not
  installed.
- **Speaker recognition** (`silero_vad.onnx`, the 3D-Speaker ERes2Net model) and the
  turn-end model (`smart-turn-v3.2-cpu.onnx`, pinned to a commit): the same check, in
  `models/speaker/`.

**API Endpoint:** `POST /synthesize`

```json
{
  "text": "Hello, this is a test.",
  "language": "en",
  "format": "wav"
}
```

**Parameters:**
- `text` (required): Text to synthesize
- `language` (optional): ISO 639-1 code (`de`, `en`, `fr`). Default: `de`. The multi-language
  container **selects the voice from this code**, so callers control the spoken voice by the
  language they send. A live call voices a model reply in ITS OWN detected language when the
  lane can speak it (`web_server._tts_lang_for` + `SpeechManager.call_lane_speaks`; see
  [VOICE_AGENT.md](../agents/VOICE_AGENT.md) step 7), else it stays on the call language.
- `format` (optional): Output format (`wav` or `ogg`). Default: `wav`

**Response:** Binary audio data (WAV or OGG/Opus)

### OGG/Opus Output

The TTS container supports OGG/Opus output for Telegram voice messages:

```python
# Request OGG format
response = requests.post(
    "http://localhost:5002/synthesize",
    json={"text": "Hello!", "language": "en", "format": "ogg"}
)
# Returns OGG/Opus audio (libopus codec, 64kbps)
```

The conversion uses ffmpeg built into the container - no local ffmpeg installation required.

### Content Filtering

Before TTS playback, content is cleaned via `_clean_markdown()`:

- **Removed:** Code blocks, reasoning blocks (`<think>` and `<thinking>` in any case, `<redacted_reasoning>`, also one the model never closed, by the reply cleaner's rule `strip_think_blocks`), emojis, markdown formatting, long URLs
- **Kept:** Pure answer text (the "blue text" in TUI)

Reasoning is removed only where it is marked; answer text is spoken as written, also when it
starts with "I will" or quotes "the user".

---

## Speech-to-Text (STT)

### Engines

| Engine | Description | Configuration |
|--------|-------------|---------------|
| `docker` | Whisper via HTTP API | **Recommended** |
| `local` | faster-whisper + ffmpeg | `pip install vaf[speech]` (not in the base install) |

**One resolver decides, for every microphone: `speech_api.resolve_stt_engine()`.**
It answers `docker` or `local`, and both mic lanes (Web UI and CLI) ask it instead
of reading `speech_stt_engine` themselves - they used to, and they disagreed about
the rule below. Two things it settles:

- When `speech_stt_provider` is set (`veyllo`, `elevenlabs`, or `openai`) AND
  resolves (known, STT-capable, key present), the cloud lane takes precedence over
  `speech_stt_engine`. On any API error the turn degrades to the **Docker container**
  on the Full profile, not to faster-whisper - both live behind `speech_client.transcribe`.
  The Lean profile runs no container, so there the error is reported. See
  [Cloud provider lane](#cloud-provider-lane-elevenlabs--openai).
- Only the literal `local` selects faster-whisper. An unset, empty or unrecognised
  value means `docker`, because faster-whisper is an optional extra and audio must
  not be routed into an engine that may not be installed.

Under the `api` inference profile (an installation without local models,
[INSTALL_PROFILES.md](../setup/INSTALL_PROFILES.md)) there is no local lane at all: the
resolver never answers `local`, and whatever goes wrong with the provider (an API error,
a timeout, no text at all) the turn reports it instead of sending the audio to a container
that does not run. Text-to-speech
behaves the same for the `docker` and `piper` engines; a `chatterbox` server you run
elsewhere and the macOS `system` voice stay usable.

A configured provider whose key is missing does NOT win - it cannot run - so the
engine toggle decides again. The Settings selector therefore also resets
`speech_stt_engine` to `docker` when a cloud provider is picked, so that case lands
on the container rather than on a stale `local` pick.

### Docker Whisper STT

VAF uses the `onerahmet/openai-whisper-asr-webservice` container.

**API Endpoint:** `POST /asr`

```bash
curl -X POST "http://localhost:5003/asr?encode=true&output=json" \
  -F "audio_file=@recording.wav"
```

**Response:**
```json
{
  "text": "This is the transcribed text.",
  "language": "en"
}
```

**Key Features:**
- Automatic language detection via `language` field
- Supports WAV, MP3, OGG, WebM input formats
- Returns detected language code for routing TTS responses

---

## Waiting in line: the speech queues

Neither speech container runs two requests in parallel. Measured on a 16-core machine
with the containers healthy: three STT requests at once took 1.84-1.94 s each against
0.54-0.61 s alone, three TTS requests 3.11-3.19 s each against 1.05 s, and all three
finished at the same moment. So every speech request waits in a fair queue
(`vaf/core/fair_queue.py`, exported as `vaf.ResourceQueue`) and the container gets
one at a time: the first caller is answered three times sooner, the last no later.
The order is fair between people: the next slot goes to the person served least
recently, so one person with many requests does not hold up the others.

| Queue | Resource | Slots | Where it is taken |
|---|---|---|---|
| `stt` | the STT container (`/asr`, and its `/transcribe` fallback in the same slot) | 1 | `speech_client.transcribe` |
| `stt_local` | the local faster-whisper model | 1 | `speech_client.transcribe_local`, in an executor thread (it ran on the event loop before and froze every connection while it ran) |
| `stt_api` | a cloud STT provider | unbounded, measured only | `speech_client.transcribe` |
| `tts` | the TTS container | 1 | `speech_client.synthesize_docker` |
| `tts_chatterbox` | a chatterbox server | 1 | `speech_client.synthesize_docker`, chosen by the URL |
| `tts_piper` | the Piper binary (CLI read-aloud) | 1 | `SpeechManager.synthesize_audio` |
| `tts_api` | a cloud TTS provider | unbounded, measured only | `speech_client.synthesize_api` |

Each resource is admitted at exactly one place, so nothing waits twice. The slot
numbers are constants in `speech_client.py`, not config keys: they are measured, and
a key arrives with the measurement of a speech server that can do more. At most 12
requests wait per queue, and at most 3 of them from one person (a call turn, a dictation
and a read-aloud of one account fit; a fourth is that person's own "busy"), so several
tabs of one account cannot fill the queue and lock everybody else out. A refusal comes at
once.

How long a request waits for its slot (`speech_client.WAIT_LIVE_S` and
`WAIT_BACKGROUND_S`):

- **15 s when a person watches**: the voice call, dictation and read-aloud in the web
  UI. At the measured STT median of 0.6 s that is about 25 requests ahead. After that
  the person hears an honest "busy" instead of silence (see the WebSocket protocol
  below and [VOICE_AGENT.md](../agents/VOICE_AGENT.md)); the call's own TTS waits up
  to 20 s, gets its full synthesis time on top once the slot is granted, and sends the
  reply as text when it gets no slot or no audio in time.
- **180 s for channels and the CLI**: nobody watches a spinner there, and a voice note
  answered late beats one dropped.

The waiting person learns their own place and an estimate (from the median service
time once three requests were served), never who else waits. `vaf health` shows each
queue's length, wait and service time and its refusals as the `queues` row
([DOCKER_SERVICES.md](../setup/DOCKER_SERVICES.md)). The queue lives in each process:
a CLI dictation and the web server still share the container the old way.

---

## Cloud provider lane (ElevenLabs / OpenAI)

Implemented in `vaf/core/speech_api.py` (mirroring the vision pattern in
`vaf/core/vision_infer.py`): a never-raise choke point that is consulted BEFORE
the local engine dispatch. Selection is explicit opt-in only; an empty provider
key means the local Docker lane. On ANY provider problem (missing key, quota
402, rate limit 429, timeout, non-audio response) the functions return `None`
and the caller degrades to the local engine - a voice turn never breaks because
a cloud API is down. Veyllo's key shares one request window with the chat lane
(`vaf/core/rate_limit_gate.py`): while it is closed, `_veyllo_stt` returns `None`
at once without sending and without waiting, and the caller degrades exactly as
for a 429. On the Lean profile there is no local engine to degrade to, and the
caller reports the failure instead. All call sites go through `vaf/core/speech_client.py`, so
the Web UI, Telegram, WhatsApp, and the CLI mic all honour the same provider
selection.

### Configuration keys (admin-write-only)

| Key | Values | Meaning |
|-----|--------|---------|
| `speech_tts_provider` | `""`, `elevenlabs`, `openai` | Cloud TTS provider; `""` = local engine |
| `speech_tts_api_model` | model ID | `""` = default (`eleven_flash_v2_5` / `gpt-4o-mini-tts`) |
| `speech_tts_api_voice` | voice ID / name | `""` = default (ElevenLabs Rachel / OpenAI `alloy`) |
| `speech_stt_provider` | `""`, `veyllo`, `elevenlabs`, `openai` | Cloud STT provider; `""` = local engine |
| `speech_stt_api_model` | model ID | `""` = default (`veyllo-transcribe` / `scribe_v2` / `whisper-1`) |
| `api_key_elevenlabs` | key | ElevenLabs API key (read-redacted for non-admins) |

The OpenAI lane reuses the existing `api_key_openai`; the Veyllo STT lane reuses
`api_key_veyllo` and `veyllo_base_url` (the same key and endpoint as the Veyllo
chat/vision provider). ElevenLabs is an audio-only vendor and is deliberately
NOT part of the LLM provider catalog (see
[PROVIDER_MODES.md](../llm/PROVIDER_MODES.md)); Veyllo IS a chat provider, but its
`veyllo-transcribe` audio model is filtered out of chat-model dropdowns
(`provider_registry.is_veyllo_chat_model`). Unlike the other lanes, `speech_stt_provider`
is seeded to `veyllo` the first time a Veyllo key is added, whether at onboarding, in
Settings, or via the CLI provider menu, as long as no STT provider was chosen yet.
`Config.apply_veyllo_stt_default` runs centrally inside `Config.save`, so every
config-write path is covered and none can consume the absent-to-present key
transition without seeding. "No STT provider chosen" means an empty
`speech_stt_provider` AND a default `speech_stt_engine`: an explicit `local_whisper`
pick (`speech_stt_engine='local'`, non-default) blocks the seed so a deliberate local
opt-out is never flipped to the metered cloud (`local_docker`/unset both leave the
default engine, so that pristine-default case is seeded). Runtime selection stays
explicit opt-in: the seed just writes that explicit value, and any later choice
(local, OpenAI, ElevenLabs) overwrites it.

### What an ordinary account sees

Settings > Voice shows an ordinary account its own switch **Auto-speak responses**
(`tts_auto_speak`, stored per account in `tts_auto_speak_by_scope`) while voice output is on
and has a voice, or a sentence that voice output is off and who can turn it on, and the note that
an administrator manages the rest. Turning voice output on
or off, the provider and the Piper language manager hold for the whole installation, so only an
admin is offered them.

### Request contracts

- **ElevenLabs TTS**: `POST https://api.elevenlabs.io/v1/text-to-speech/{voice_id}`
  with header `xi-api-key` and query `output_format=wav_24000` (browser/CLI) or
  `opus_48000_64` (messenger voice notes). `language_code` is sent only for the
  flash models; `eleven_multilingual_v2` auto-detects from the text.
- **ElevenLabs STT (Scribe)**: `POST https://api.elevenlabs.io/v1/speech-to-text`
  with multipart field `file` (the local Whisper container uses `audio_file`) and
  `model_id`. The response carries `text` and `language_code`, which keeps the
  reply-in-same-language pairing for voice notes working.
- **OpenAI TTS**: `POST https://api.openai.com/v1/audio/speech` with
  `response_format: "wav"`. OGG requests are converted locally via ffmpeg.
  The endpoint caps `input` at 4096 characters; longer texts are truncated.
  Voice availability is model-dependent: `tts-1`/`tts-1-hd` accept the 9
  classic voices, `gpt-4o-mini-tts` additionally accepts `ballad`, `verse`,
  `marin`, `cedar` (OpenAI recommends `marin`/`cedar` for quality).
- **OpenAI STT**: `POST https://api.openai.com/v1/audio/transcriptions`.
  `response_format: "verbose_json"` (which carries the detected language) is
  supported by `whisper-1` only; the `gpt-4o-*-transcribe` models are called
  with plain `json` and return no language, so voice replies default to
  English with them. For the reply-in-same-language pairing, `whisper-1` is
  the recommended STT model.
- **Veyllo STT**: `POST {veyllo_base_url}/audio/transcriptions` (default
  `https://api.veyllo.app/v1`, which already includes the `/v1` suffix) with a
  Bearer `api_key_veyllo`, multipart field `file`, `model=veyllo-transcribe`,
  `response_format=verbose_json`, and a `language` field: a pinned ISO-639-1 code
  when a hint is known (see the per-speaker hint above) or `multi` otherwise
  (automatic code-switching across the supported languages). Unlike OpenAI whisper
  (which returns an English language NAME), Veyllo returns an ISO-639-1 language code
  directly, so the reply-in-same-language pairing works without a name-to-code table.
  Batch only; live-mic streaming stays on the local lane.

### Per-speaker language hint (precise call, zero overhead)

Passing a known language to a cloud STT gives a more precise, cheaper call than
auto-detect. Rather than run a local model to pre-detect the language (which would
add a heavy optional dependency and duplicate compute for something the cloud does
for free), `speech_client.transcribe` caches the language the provider ALREADY
returns and hints it on the next turn (`speech_api.transcribe(..., language=...)`,
threaded into each provider request: Veyllo/OpenAI `language`, ElevenLabs
`language_code`). The cache is keyed on a caller-supplied `cache_key` - the web mic
passes the speaker's user scope, so it is user-isolated and language is treated as a
trait of the speaker, not global state. Providers like Veyllo/Deepgram treat
`language` as a hard selection, so to catch a mid-conversation language switch the
client sends hint-free (re-detects) every few turns and always refreshes the cache
from the actually-detected language, bounding staleness. The Docker lane always
auto-detects. The web voice CALL passes both the speaker's scope as `cache_key` and the
user's PROFILE language (identity `preferred_language`) as a `default_language` seed, so
the very first (often short) clip is pinned to the known language instead of auto-detecting
a wrong one (a brief German clip misheard as French); the cache + periodic re-detect then
still catch a genuine mid-call switch. The seed fills only the cold-cache first turn - it
never overrides a detected language or the re-detect. Messaging voice notes
(Telegram/WhatsApp) currently transcribe without a cache_key (auto-detect); wiring a
per-sender key there is a follow-up.

The hint is **language-agnostic** - it is whatever the provider itself detected on a
prior turn, so it works across every language a provider supports, not a hardcoded
subset. Codes are normalized to ISO-639-1 (`_norm_iso_lang`: 2-letter passthrough,
locale like `zh-TW`/`de-CH` to its base, ISO-639-3 like `spa` mapped to `es` via
`_ISO639_3_TO_1`, unknown to None so a bad code is never cached or re-sent). When
there is no specific hint, the **Veyllo** lane auto-detects with `language=multi`
(Deepgram automatic code-switching across all its supported languages), so a
multilingual or unknown-language utterance is handled robustly; a confidently
detected single language then pins the following turns. `multi` is never cached as if
it were a language, and it is dropped for OpenAI/ElevenLabs (which have no `multi`).

### Settings catalogs (fetched vs hardcoded)

The Settings UI fetches the ElevenLabs model and voice catalogs live through
an admin-only backend proxy (`GET /api/voice/elevenlabs/models` and
`/api/voice/elevenlabs/voices` in `vaf/api/voice_routes.py`): the stored API
key never reaches the browser, responses are cached for 5 minutes per key,
and restricted ElevenLabs keys need the `voices_read`/`models_read` scopes.
The vendor call is async (`httpx.AsyncClient`) on purpose - a synchronous one
blocked the whole uvicorn event loop, i.e. every request AND the `/ws`
WebSocket for every user, for as long as the vendor took to answer. A FAILURE
is cached too (briefly): the Settings tab refetches whenever the provider or
key changes, so an exhausted or rejected key would otherwise re-hit the vendor
on every redraw. Concurrent lookups for the same catalog share one request.
When the fetch is unavailable the UI falls back to hardcoded model options
and a plain voice-ID input. OpenAI lists are hardcoded by necessity: OpenAI
has no API that enumerates TTS voices or tags audio models. ElevenLabs STT
models (`scribe_v2`) are also hardcoded because they do not appear in
`GET /v1/models`.

The backend always returns WAV to the web client regardless of the provider, so
the browser playback path is provider-agnostic. With a cloud TTS provider
selected, the Piper language manager in Settings is hidden; the per-message
Read Aloud button is the test path.

---

## Speaker identification and the confirmation flow

Voice utterances (Web UI mic and live calls) can be labeled against the owner's
enrolled voice profile (`vaf/core/speaker_id.py`, sherpa-onnx, local CPU lane):
the LLM sees transcripts prefixed `[<owner>]: `, `[<named person>]: `,
`[anderer_Sprecher]: ` or `[unsicher]: `. Enrollment is an explicit guided live
call (Settings > Voice); without a stored profile the feature is inert.

Hard rules:

- Identity comes from the VOICE, never from spoken claims; on live calls only a
  verified owner turn may trigger delegation (code guard, not just prompt). The same
  label also gates guest privacy: a non-owner (`speaker_ok=False`) reply is built
  without the owner's private context. See the voice reflex system in
  [../agents/VOICE_REFLEX.md](../agents/VOICE_REFLEX.md).
- The owner profile is written only by explicit re-enrollment or by
  OWNER-APPROVED adaptive learning (`speaker_id_adaptive_enabled`, default
  on): a YES answer to the confirmation question over an authenticated
  channel feeds that segment into the profile (`add_owner_sample`:
  similarity floor, 10-sample FIFO cap, the enrollment centroid keeps 70%
  weight, re-enrollment resets the adaptive state). The VOICE itself can
  never trigger a profile write - authorization always comes from the
  authenticated owner, not from audio.

The per-turn label is stabilized by IN-CALL HYSTERESIS (`speaker_id.resolve_label`,
per-call `last_self_ts`): once the owner is confidently verified in a call, a
following borderline/short/missing score keeps them the owner for `STICKY_WINDOW_S`,
so their own quick replies do not flicker to `[anderer_Sprecher]` (a clip below
~1.5s scores too noisily to trust a downgrade). A CLEAR stranger - a reliable-length
`other` well below the band, or a named match - flips immediately and ends the sticky.
This never lowers the impostor bar for a clearly different voice; it is an
owner-approved usability trade-off for the borderline band right after the owner spoke.

Confirmation flow (`vaf/core/speaker_confirm.py`, gated by
`speaker_id_confirmation_enabled`) has TWO trigger paths, both scoped to a
non-owner turn (`label != self`) and both throttled to max one pending question
per user with a 1 h expiry:

- **Claim (spoofing check).** When a non-owner voice (`unsure`, `other` or a named
  third party) whose transcript CLAIMS to be the owner - `claims_to_be_owner`
  matches the `owner_claim` vocab templates ("ich bin NAME", "this is NAME", ...
  with the owner's name substituted, multilingual) - the owner is asked promptly
  (short cooldown, `speaker_confirm_claim` question) so a stranger using the owner's
  name cannot pass silently. It authorizes nothing; the voice-verified label still
  gates all action.
- **Unsure (adaptive reclaim).** A borderline OWN voice with no such claim is asked
  with the plain `speaker_confirm_question`, but restrained (long cooldown) so it does
  not ask on every unsure turn - this exists mainly for the adaptive-training reclaim.

On a LIVE CALL this out-of-band confirmation is paired with an in-call recovery: an
ambiguous (`unsure`) turn that is directed at the agent triggers a spoken "did you mean
me?" and, if the next turn verifies as a real self, recovers the owner immediately, while
the confirmation above still runs to adaptively learn the voice over the authenticated
channel. The two paths together fix the owner-mislabel that blocks owner-only voice
features in noisy multi-person calls (see the speaker-recovery loop in
[../agents/VOICE_REFLEX.md](../agents/VOICE_REFLEX.md)).

A plain non-owner utterance with no claim and no "unsure" score is left alone (no
question). Delivery: main messenger first (question text + the audio segment as
attachment via `send_to_main_messenger`), else a web-chat card (audio player +
buttons; events `speaker_confirm_pending` / `speaker_confirm_reply` /
`speaker_confirm_result`, see WEBUI_WEBSOCKET_FLOW.md). Answers:

- yes: the segment was the owner; nothing is stored (profile untouched).
- no: another speaker; nothing is stored.
- "no, that's Peter": the segment embedding is stored as (or merged into) the
  NAMED third-party profile "Peter" in the per-user voice DB
  (`~/.vaf/speaker_profiles/<scope>/others/`). Future utterances by that voice
  are labeled `[Peter]: `. Named speakers are known but never authorized:
  delegation still requires the owner.

Messenger replies are consumed deterministically before any agent turn
(headless runner) - only for the owner's authenticated scope, never for
contact-relay messages; anything that does not parse as yes/no flows into the
normal chat turn. Segment audio is stored under the user's own
`VAF_Projects/<uid8>/voice_confirm/` (served by `/api/file` with ownership
enforcement) and deleted on resolve/expiry.

Recognition test (Settings > Voice, `web/components/SpeakerTest.tsx`): record
a few seconds, `POST /api/speaker/test` scores it against the user's voice DB
(read-only) and shows the detected speaker with score, threshold and band
markers; admins get a live threshold slider. The correct/wrong verdict goes to
`POST /api/speaker/feedback` into a per-user calibration store
(`speaker_id.record_test_feedback` / `feedback_stats`, capped at 100 entries)
from which a threshold suggestion is derived (midpoint of owner vs non-owner
averages, needs 2+ samples per side, clamped 0.35-0.75, and floored at
owner_mean - 0.15: the midpoint only separates SAMPLED impostors, and the
threshold gates delegation authority - the suggestion must never drift far
below the owner's own score range just because only very unlike voices were
tested). Owner-confirmed test
clips ("correct" on a self label, or the "it was me" false-reject path) also
train the owner profile adaptively via `add_owner_sample` (same guardrails
and kill switch as the confirmation flow); other calibration data never
modifies any voice profile.

---

## Web UI Voice Integration

### Architecture

```
Browser (page.tsx)          WebSocket          Backend (web_server.py)
     │                          │                        │
     ├─ MediaRecorder ──────────┼──────────────────────► │
     │  (WebM/Opus)             │                        │
     ├─ convertToWav() ─────────┼──────────────────────► │
     │  (16-bit PCM WAV)        │   process_audio        │
     │                          │                        ├─► cloud STT provider
     │ ◄────────────────────────┼────────────────────────┤   or Docker STT
     │    stt_result {text}     │                        │
     │                          │                        │
     ├─ Request TTS ────────────┼──────────────────────► │
     │                          │   speak                ├─► cloud TTS provider
     │ ◄────────────────────────┼────────────────────────┤   or Docker TTS
     │  tts_audio (base64 WAV)  │                        │
     ▼                          ▼                        ▼
```

### Browser Audio Processing

The Web UI handles audio conversion client-side for optimal STT compatibility:

**`convertToWav()` Function:**
1. Records audio via MediaRecorder (WebM/Opus format)
2. Decodes to AudioBuffer using Web Audio API
3. Resamples to 16kHz mono
4. Encodes as 16-bit PCM WAV
5. Sends to backend via WebSocket

```typescript
async function convertToWav(blob: Blob): Promise<Blob> {
  const arrayBuffer = await blob.arrayBuffer();
  const audioContext = new AudioContext({ sampleRate: 16000 });
  const audioBuffer = await audioContext.decodeAudioData(arrayBuffer);

  // Convert to 16-bit PCM WAV
  const samples = audioBuffer.getChannelData(0);
  const pcmData = new Int16Array(samples.length);
  for (let i = 0; i < samples.length; i++) {
    pcmData[i] = Math.max(-32768, Math.min(32767, samples[i] * 32768));
  }

  // Build WAV file with proper header
  return new Blob([wavData], { type: 'audio/wav' });
}
```

### WebSocket Protocol

**STT Request** (the `format` field is omitted when the client falls back to
sending the raw WebM/OGG recording):
```json
{
  "type": "process_audio",
  "audio": "<base64-encoded-wav>",
  "format": "wav"
}
```

**STT Responses:**
```json
{ "type": "stt_wait", "position": 2, "eta_ms": 1200, "waited_ms": 300 }
{ "type": "stt_result", "text": "Transcribed text here" }
{ "type": "stt_error", "error": "..." }
{ "type": "stt_error", "error": "stt is busy: ...", "code": "busy", "reason": "timeout", "waited_ms": 15000 }
```

`stt_wait` arrives while the dictation waits for the recognizer (at most once a
second; `eta_ms` is null until the queue can estimate, `position: 0` when it is its
turn); the mic button shows the place next to its spinner. An `stt_error` with
`code: "busy"` means the recognizer stayed busy for 15 s or its queue was full: the
page shows a short notice instead of the error dialog the other errors open.

**Where the dictated text goes.** `process_audio` and `stt_result` carry no chat or
room, and a transcript can arrive many seconds after the recording ended (the queue
wait above). The page therefore records, for every dictation, the view the recording
started in (the chat, and a room shown over it), not the one open when the audio is sent
after the pause, the WAV conversion and the file read. The server answers each one
exactly once and in order on the same socket, so each `stt_result` or `stt_error`
belongs to the oldest recorded view. If the view is unchanged, the text is appended to the box and sent on its own
0.5 s after the last segment, and the timer checks the view once more before it sends.
If a room was opened or closed meanwhile, the text goes into the box unsent. If another
chat is open, it goes into the kept draft of the chat it was spoken in (or is dropped
when it was spoken where no chat existed yet). Leaving the chat or opening or closing a
room cancels a pending send. A closed socket forgets the dictations still out and ends
the mic's waiting state, because nothing can answer on it any more
(`dictationLanding` in `web/components/chat/liveView.ts`).

**TTS Request:**
```json
{
  "type": "speak",
  "text": "Text to speak"
}
```

**TTS Responses** (audio is always WAV, regardless of the configured voice
provider; `tts_state` drives the loading/playing indicators):
```json
{ "type": "tts_audio", "audio": "<base64-encoded-wav>", "format": "wav" }
{ "type": "tts_state", "status": "loading|playing|stopped" }
{ "type": "tts_state", "status": "stopped", "reason": "busy" }
```

`reason: "busy"` means the read-aloud got no TTS slot within 15 s; the page shows a
short notice.

**Stop playback:**
```json
{ "type": "stop_speech" }
```

The page stops its own sound itself; this frame stops the machine's player, which only the terminal
starts. It is an administrator's, and ignored from any other account.

---

## Telegram Voice Messages

### Overview

VAF supports bidirectional voice communication on Telegram:
1. **Incoming:** User sends voice message → the speech client transcribes (provider first, Whisper on the Full profile) → Agent processes
2. **Outgoing:** Agent response → the speech client synthesizes (provider first, the TTS container on the Full profile) → Sent as voice message

### Voice Message Flow

```
User Voice Message (OGA/Opus)
         │
         ▼
┌─────────────────────┐
│ telegram_bridge.py  │
│ handle_voice()      │
└─────────────────────┘
         │
         ▼
┌─────────────────────┐
│ _transcribe_voice() │
│ - Download from TG  │
│ - speech_client     │
│ - Get text+language │
└─────────────────────┘
         │
         ▼
┌─────────────────────┐
│ Agent Processing    │
│ (with voice_lang    │
│  context)           │
└─────────────────────┘
         │
         ▼
┌─────────────────────┐
│ send_voice()        │
│ - TTS with language │
│ - OGG output        │
│ - Send as voice msg │
└─────────────────────┘
```

### Implementation Details

**Voice Transcription (`_transcribe_voice`):**

```python
# Excerpt: the download, the known-bad check and the cleanup are left out.
async def _transcribe_voice(bot_token: str, file_id: str,
                            user_scope_id: Optional[str] = None) -> tuple[Optional[str], Optional[str]]:
    ...  # download the voice note to temp_path
    from vaf.core import speech_client
    # Off the bridge's event loop: the transcription and its wait for an STT slot
    # would otherwise stall every other Telegram message.
    text, language = await asyncio.to_thread(
        speech_client.transcribe, temp_path, mime="audio/ogg", filename="voice.ogg",
        user_key=user_scope_id, deadline_s=speech_client.WAIT_BACKGROUND_S,
        busy_raises=True)
    return (text, language or "en") if text else (None, None)
```

A voice note the STT queue turned away (no slot within 180 s, or a full queue) is
answered with the vocabulary line `speech_busy_text` in the sender's language ("speech
recognition is busy, send it again in a few minutes, or type"), not with "could not
understand" (`_voice_note_text`).

**Voice Reply (`vaf.core.telegram_send.send_voice`):**

The send half lives in the engine; the bridge's sender thread calls it with the sender's
scope it remembered when the voice note came in (`_voice_reply_scope` in the bridge), and the
language comes from the pending voice reply table in `vaf.core.channel_reply`.

```python
# Excerpt: the send through the Bot API and the error handling are left out.
async def send_voice(bot_token: str, chat_id: str, text: str, language: str, *,
                     user_key: Optional[str] = None) -> bool:
    from vaf.core import speech_client
    audio_data = speech_client.synthesize(text, language, want_format="ogg", user_key=user_key,
                                          deadline_s=speech_client.WAIT_LIVE_S)
    ...  # send audio_data as a voice note; no audio (failed or busy) and the bridge sends the text
```

### Language Detection

The speech-to-text lane (the provider, or Whisper on the Full profile) returns the detected language. VAF uses this to:
1. Route the agent response to the correct TTS voice
2. Maintain conversation language consistency
3. Enable multilingual voice conversations

### WhatsApp Voice Messages

WhatsApp supports the same bidirectional voice flow as Telegram:

1. **Incoming:** User sends voice message → Node bridge downloads via Baileys → Python transcribes through the speech client (provider first, Whisper on the Full profile) → Agent processes text
2. **Outgoing:** Agent response → the speech client synthesizes → Sent as a voice note via Node bridge (`ptt`, for an `.ogg`)
3. **Proactive voice:** The agent can explicitly send voice via `send_whatsapp(voice_lang="de")` or `send_telegram(voice_lang="de")` when the user requests it (e.g. "send as voice via WhatsApp")

Both directions wait in the speech queues under the account's scope, like Telegram. A voice note the STT queue turned away reaches the agent as the `<media:audio>` marker, as an untranscribable one always did, and the log says `busy`; a reply whose voice got no TTS slot goes out as text.

Needs a speech provider set in Settings, or on the Full profile the containers at `speech_stt_docker_url` (port 5003) and `speech_tts_docker_url` (port 5002). See [CONNECTIONS.md](../integrations/CONNECTIONS.md) for WhatsApp setup.

---

## Configuration

### Config File (`~/.vaf/config.json`)

```json
{
  "speech_tts_enabled": true,
  "speech_tts_engine": "docker",
  "speech_tts_docker_url": "http://localhost:5002",
  "speech_tts_docker_url_de": "http://localhost:5002",
  "speech_tts_docker_url_en": "http://localhost:5004",
  "speech_tts_docker_url_fr": "http://localhost:5006",
  "speech_tts_provider": "",
  "speech_tts_api_model": "",
  "speech_tts_api_voice": "",

  "speech_stt_enabled": true,
  "speech_stt_engine": "docker",
  "speech_stt_docker_url": "http://localhost:5003",
  "speech_stt_provider": "",
  "speech_stt_api_model": "",

  "speech_language": "de-DE",
  "speech_mic_index": 0
}
```

`speech_language` and `speech_mic_index` are runtime keys written by the CLI
wizard (not part of `Config.DEFAULTS`).

### Configuration Options

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `speech_tts_enabled` | bool | `false` | Enable TTS output |
| `speech_tts_engine` | string | `"docker"` | TTS engine: `docker`, `chatterbox`, `piper`, `system` |
| `tts_auto_speak` | bool | `false` | Read replies aloud in the browser. Each account's own choice; the stored value is the default of an account that has not chosen |
| `speech_tts_docker_url` | string | `http://localhost:5002` | Default Docker TTS URL |
| `speech_tts_docker_url_de` | string | `http://localhost:5002` | German TTS URL (optional) |
| `speech_tts_docker_url_en` | string | `http://localhost:5004` | English TTS URL (optional) |
| `speech_tts_docker_url_fr` | string | `http://localhost:5006` | French TTS URL (optional) |
| `speech_tts_chatterbox_url` | string | `http://localhost:4123` | Chatterbox-style HTTP TTS server |
| `speech_tts_provider` | string | `""` | Cloud TTS provider: `""`, `elevenlabs`, `openai` |
| `speech_tts_api_model` | string | `""` | Cloud TTS model (`""` = provider default) |
| `speech_tts_api_voice` | string | `""` | Cloud TTS voice (`""` = provider default) |
| `speech_stt_enabled` | bool | `false` | Enable STT input (canonical; legacy `stt_enabled` is ORed in) |
| `speech_stt_engine` | string | `"docker"` | STT engine: `docker`, `local` |
| `speech_stt_docker_url` | string | `http://localhost:5003` | Docker STT URL |
| `speech_stt_provider` | string | `""` | Cloud STT provider: `""`, `elevenlabs`, `openai` |
| `speech_stt_api_model` | string | `""` | Cloud STT model (`""` = provider default) |
| `api_key_elevenlabs` | string | `""` | ElevenLabs API key (speech only) |
| `speech_language` | string | `"de-DE"` | Default language (CLI wizard runtime key) |
| `speech_mic_index` | int | `0` | Microphone device index (CLI wizard runtime key) |

---

## Starting Docker Services

### Start the Services

```bash
vaf repair
```

It starts the services the installation profile needs: the speech containers on the Full
profile, none on the Lean profile (there speech goes through the providers). The same by
hand is in [DOCKER_SERVICES.md](../setup/DOCKER_SERVICES.md#start-the-services).

### Verify Services

```bash
docker ps --filter "name=vaf-"
```

Expected containers on the Full profile (the Lean profile runs neither):
- `vaf-tts` (port 5002)
- `vaf-stt` (port 5003)

### Test TTS

```bash
curl -X POST http://localhost:5002/synthesize \
  -H "Content-Type: application/json" \
  -d '{"text": "Hello, this is a test.", "language": "en"}' \
  --output test.wav
```

### Test STT

```bash
curl -X POST "http://localhost:5003/asr?encode=true&output=json" \
  -F "audio_file=@test.wav"
```

---

## Troubleshooting

### TTS Not Working

1. **Check Docker containers are running:**
   ```bash
   docker ps --filter "name=vaf-tts"
   ```

2. **Verify config setting:**
   ```json
   "speech_tts_engine": "docker"
   ```
   (Not `"chatterbox"` or `"piper"`)

3. **Test TTS endpoint directly:**
   ```bash
   curl -X POST http://localhost:5002/synthesize \
     -H "Content-Type: application/json" \
     -d '{"text": "Test"}' -o /dev/null -w "%{http_code}"
   ```

4. **TTS over LAN (Web UI):** Playback is **proxied** via the backend: the browser sends `speak` over WebSocket and receives audio as base64 (`tts_audio`). The client never calls the TTS URL directly. If TTS only “loads” and no sound plays from a LAN device, the backend may be failing to reach the TTS service. Ensure `speech_tts_docker_url` is reachable from where the backend runs (e.g. if the backend runs inside Docker, use the Docker service name like `http://vaf-tts:5000` instead of `http://localhost:5002`). Check server logs for TTS synthesis errors or timeouts.

### STT Returns 422 Error

1. **Check audio format:** STT expects proper audio files. Web UI converts to WAV automatically.

2. **Verify field name:** API expects `audio_file`, not `file`.

3. **Check container logs:**
   ```bash
   docker logs vaf-stt
   ```

### Web UI Microphone Issues

1. **Browser permissions:** Ensure microphone access is granted.

2. **Device selection:** Check `speech_mic_index` in config.

3. **Console errors:** Open browser DevTools → Console for detailed errors.

4. **macOS desktop window:** "Microphone access is not supported by this browser" means the
   host Python.app lost its `NSMicrophoneUsageDescription` (typically after a
   `brew upgrade python@X.Y`) - re-run `bash scripts/macos_mic_plist.sh ./venv/bin/python`.
   The startup log warns about this state.

### Telegram Voice Not Working

1. **Verify STT container:**
   ```bash
   docker logs vaf-stt
   ```

2. **Check TTS OGG support:**
   ```bash
   curl -X POST http://localhost:5002/synthesize \
     -H "Content-Type: application/json" \
     -d '{"text": "Test", "format": "ogg"}' -o test.ogg
   ```

3. **Verify Telegram bot token and permissions.**

---

## CLI Commands

| Command | Description |
|---------|-------------|
| `l` or `/listen` | Start speech-to-text input |
| `/halt`, `/stop`, `/quiet` | Stop TTS playback |

---

## Supported Languages

### TTS (Piper Neural Voices)

- **Piper on your computer:** English, German, French, Spanish, Italian, Icelandic, Swedish,
  Ukrainian, Kazakh, Greek, Dutch; any other language is read by the English voice.
- **The speech container:** German, English, French, Spanish, Italian, Dutch, Polish,
  Portuguese, Russian, Ukrainian, Chinese.

Why these: [Which voices VAF offers](#which-voices-vaf-offers).

### STT (Whisper)

100+ languages with automatic detection.

### Filler Words

Configured in `vaf/core/speech_fillers.py`:
- German (de), English (en), Turkish (tr), Spanish (es), French (fr)
- Italian (it), Portuguese (pt), Russian (ru), Chinese (zh), Arabic (ar)

---

## Building the TTS Container

To rebuild the multi-language TTS container:

```bash
cd docker/tts-multilang
docker build -t vaf-tts-multilang:latest .
```

The container includes:
- Piper TTS with ONNX runtime
- No voice models: each language is installed on demand, checked against its pinned SHA-256
- ffmpeg for OGG/Opus conversion
- Flask API server

---

## API Reference

### TTS API

**Endpoint:** `POST /synthesize`

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `text` | string | Yes | Text to synthesize |
| `language` | string | No | Language code (default: `de`) |
| `format` | string | No | Output format: `wav` or `ogg` (default: `wav`) |

**Response:** Binary audio data

### STT API

**Endpoint:** `POST /asr`

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `audio_file` | file | Yes | Audio file (WAV, MP3, OGG, WebM) |
| `encode` | string | No | Set to `true` |
| `output` | string | No | Set to `json` for JSON response |

**Response:**
```json
{
  "text": "Transcribed text",
  "language": "en"
}
```
