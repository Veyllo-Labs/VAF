# VAF Docker Services

VAF uses **one** Docker Compose file for auxiliary services: **`docker-compose.memory.yml`** (in the project root).

VAF uses only the file of its own installation, the source checkout it runs from. A file of that name in the folder you start VAF in is never used, because a compose file decides which containers run and what of the machine they can read. Changes you make to the file in VAF's checkout count as before.

A pip install carries no compose file, so VAF manages no stack there. To have VAF start the services of its own source checkout, install it from there with `pip install -e .`. Starting them by hand beside a pip install gives VAF its database; leave out `--env-file` in the commands below when `~/.vaf/compose.env` does not exist, because only a stack start by VAF writes that file. Without it Redis runs without the password VAF sends and the browser without its stream credential, so the cache and the live browser view stay unavailable (see the note on the secrets below).

## Service Overview

| Service | Container | Port(s) | Description |
|---------|-----------|---------|-------------|
| PostgreSQL | `vaf-memory-db` | 5432 | Database (pgvector) for Memory/RAG and Auth/User DB |
| Redis | `vaf-redis` | 6379 | Cache (embeddings, sessions) |
| Gotenberg | `vaf-gotenberg` | 5005 | LibreOffice-based Office→PDF (DOCX, XLSX, PPTX, ODT, ODS, ODP) |
| TTS Multi-Lang | `vaf-tts` | 5002 | Piper TTS (single container, multi-language, on-demand model install; local speech lane only) |
| STT | `vaf-stt` | 5003 | Whisper ASR for speech-to-text (local speech lane only) |
| **Browser** | `vaf-browser` | 9222, 6901 | Headed Chromium under KasmVNC's X server (CDP on 9222, anti-bot hardened) for the `browser_agent` tool, plus the KasmVNC WebSocket stream of the display on 6901 for the web UI's interactive browser, which requires a credential VAF holds (`VAF_BROWSER_VNC_SECRET`, minted into the keyring and delivered through `compose.env`) - see [BROWSER_AGENT.md](../agents/BROWSER_AGENT.md) |

VAF starts the services its **inference profile** needs (`service_stack.needed_services`): every one under `local`, all but the two speech containers (`vaf-stt`, `vaf-tts`) under `api`, the installation without local models ([INSTALL_PROFILES.md](INSTALL_PROFILES.md)). A bare `docker compose up -d` does not know the profile and starts every service in the file, so let VAF start the stack, or name the services as in the Quick Start below. Code execution is not a compose service: VAF creates a sandbox environment per person itself (see [Sandbox environments](#sandbox-environments)).

---

## Quick Start

### Start the Services

VAF starts the stack itself with the tray, `vaf start` and `vaf run` (one attached to the running service leaves it to the service).
To start it on its own, or after Docker was down:

```bash
vaf repair            # Windows: .\run_vaf.bat repair
```

It starts the container engine where it can, then the services the inference profile
needs, with the secrets below. By hand, the same in two steps: the services
`vaf profile --services` names, the locally built ones with `--build`:

```bash
docker compose --env-file ~/.vaf/compose.env -f docker-compose.memory.yml up -d $(vaf profile --services core)
docker compose --env-file ~/.vaf/compose.env -f docker-compose.memory.yml up -d --build $(vaf profile --services optional)
```

On the Full profile that is every service; on the Lean profile the speech containers
are left out. A compose command without the service names starts them anyway, and on a
Lean installation that pulls the 7.5 GB speech-to-text image the profile exists to avoid.

On an engine that uses the containerd image store, a hand-run `--build` without
`BUILDX_NO_DEFAULT_ATTESTATIONS=1` in the environment gives the built images a new ID
even when nothing in them changed, so VAF's next start recreates their containers and
every per-user browser once (VAF's own start sets the variable; see the `--build` notes
under [Auto-Start & Smart Update](#auto-start--smart-update)).

> **Redis and the browser need their secrets.** The compose file starts Redis with
> `--requirepass` only when `REDIS_PASSWORD` is set, while VAF's client always sends the
> password it keeps in the data keyring; the browser's stream takes
> `VAF_BROWSER_VNC_SECRET` the same way. VAF writes both into the owner-only
> `~/.vaf/compose.env` (`compose_env_file` in `vaf/core/service_stack.py`) before every
> `compose up` it drives and passes the file with `--env-file`; compose does not find it
> on its own. A hand-run `up` without `--env-file` therefore recreates Redis with no
> password (every cache call then fails to authenticate) and the browser without its
> stream credential. On a machine that has never run VAF the file does not exist yet:
> let VAF start the stack once.

### Verify Running Containers

```bash
docker ps --filter "name=vaf-"
```

Expected output (on the Full profile; the Lean profile runs no `vaf-tts` and `vaf-stt`; the
browser image is named after the compose project, here `vaf`):
```
CONTAINER ID   IMAGE                      PORTS                                              NAMES
...            vaf-tts-multilang:latest   127.0.0.1:5002->5000/tcp                           vaf-tts
...            whisper-asr-webservice     127.0.0.1:5003->9000/tcp                           vaf-stt
...            pgvector/pgvector:pg16     127.0.0.1:5432->5432/tcp                           vaf-memory-db
...            redis:7-alpine             127.0.0.1:6379->6379/tcp                           vaf-redis
...            gotenberg/gotenberg:8      127.0.0.1:5005->3000/tcp                           vaf-gotenberg
...            vaf-vaf-browser            127.0.0.1:6901->6901/tcp, 127.0.0.1:9222->9222/tcp vaf-browser
```

> **Security:** All ports are bound to `127.0.0.1` - reachable only locally, not on the LAN or the internet. If `0.0.0.0` is shown, the ports are open on all network interfaces; in that case check `docker-compose.memory.yml` and make sure every port mapping uses the `127.0.0.1:PORT:PORT` format.
>
> **Network isolation:** Each container joins only the Docker network it needs:
> - `vaf-network`: postgres, redis, tts, stt, gotenberg
> - one network per sandbox environment (`vaf-env-net-<id>`; no access to postgres/redis)
> - `vaf-browser-network`: vaf-browser (no access to postgres/redis - SSRF protection)

### Stop Services

```bash
docker compose -f docker-compose.memory.yml stop
```

`stop` is what VAF's own quit runs: containers and volumes stay for a fast restart.
`down` also removes the containers (the volumes survive); the next start recreates them.

---

## Speech Services (TTS & STT)

### Text-to-Speech (TTS)

VAF provides multi-language TTS via Docker containers using Piper neural voices.

#### Multi-Language Container (`vaf-tts`)

The primary TTS container supports multiple languages with automatic voice selection. Its
languages and voices, pinned in `docker/tts-multilang/models.json`, are listed in one place:
[SPEECH_FEATURES.md, Multi-Language Docker TTS](../web-ui/SPEECH_FEATURES.md#multi-language-docker-tts)
(and why these voices: [Which voices VAF offers](../web-ui/SPEECH_FEATURES.md#which-voices-vaf-offers)).

**API Endpoint:** `POST http://localhost:5002/synthesize`

```bash
# Test German TTS
curl -X POST http://localhost:5002/synthesize \
  -H "Content-Type: application/json" \
  -d '{"text": "Hallo, das ist ein Test.", "language": "de"}' \
  --output test_de.wav

# Test English TTS
curl -X POST http://localhost:5002/synthesize \
  -H "Content-Type: application/json" \
  -d '{"text": "Hello, this is a test.", "language": "en"}' \
  --output test_en.wav
```

**Parameters:**
- `text` (required): Text to synthesize
- `language` (optional): `de`, `en`, or `fr` (default: `de`)
- `format` (optional): `wav` or `ogg` (default: `wav`)

#### OGG/Opus Output for Telegram

The TTS container supports OGG/Opus output for Telegram voice messages:

```bash
curl -X POST http://localhost:5002/synthesize \
  -H "Content-Type: application/json" \
  -d '{"text": "Hello!", "language": "en", "format": "ogg"}' \
  --output test.ogg
```

The conversion uses ffmpeg built into the container - no local installation required.

#### Language Handling

The current compose stack uses one TTS container (`tts`) and installs language voices on demand.

### Speech-to-Text (STT)

VAF uses the `onerahmet/openai-whisper-asr-webservice` container for Whisper-based transcription.

**API Endpoint:** `POST http://localhost:5003/asr`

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

**Supported Input Formats:** WAV, MP3, OGG, WebM, OGA

**Key Feature:** Automatic language detection via `language` field in response.

### Queues

Neither speech container runs two requests in parallel: three at once took 3.0 times as
long each (STT 1.84-1.94 s against 0.54-0.61 s alone, TTS 3.11-3.19 s against 1.05 s,
measured on a 16-core machine) and finished together. VAF therefore sends them one at a
time through a fair queue per resource (`vaf/core/fair_queue.py`): the next slot goes to
the person served least recently, a live caller (voice call, dictation, read-aloud)
waits at most 15 s and then hears "busy", channels and the CLI wait up to 180 s (a
Telegram voice reply 15 s, since one thread sends every chat), and at most 12 requests
wait per queue, at most 3 of them from one person. The table of queues is in
[SPEECH_FEATURES.md](../web-ui/SPEECH_FEATURES.md#waiting-in-line-the-speech-queues);
their numbers are the `queues` row of `vaf health` (below).

Where VAF deliberately does not queue, each with the measurement behind it:

- **Across processes.** The queue lives in each process. A CLI dictation and the web
  server share a container by processor sharing, as before (3.0x per request at three
  at once); the server process carries every web user, the voice call and the channel
  bridges, which is where contention arises.
- **Scale-out and overflow.** No second speech container and no switch to a cloud
  provider when a queue is long: both wait for a server pilot that measures the need.
  The cloud speech lanes are not gated (no local capacity), only measured.
- **The admin's "test voice" button** (`/api/tts/synthesize`): one click by an admin,
  not a lane people use.
- **Embeddings and speaker ID**: in-process models that answer in milliseconds, with a
  lock around the model load only.
- **llama.cpp slots across processes** (sub-agents, the coder): llama-server queues
  internally, and no cross-process primitive exists; the server's own chat turns wait in
  its chat queue, fair per person too ([TOOL_SUPERVISION.md](../agents/TOOL_SUPERVISION.md),
  Worker and queue model). vLLM batches with its own scheduler, and its waiting count is
  shown in the `queues` row.
- **Gotenberg** converts one document at a time (one LibreOffice: 0.20, 0.39 and 0.59 s
  for three previews at once against 0.21 s alone), so the document preview now waits in
  the `gotenberg` fair queue in front of it, with one slot: turns by person, at most 12
  previews waiting and 3 of them from one person, at most 15 s (a person is watching the
  viewer). A preview that waits longer than half a second shows its place in the viewer's
  header; one the queue refuses opens at once in the simpler layout (below) without the
  host's own LibreOffice, since a second converter on the same CPU is what the queue
  avoids. The browser agent's runs on one Chromium wait in a fair queue of their own
  ([BROWSER_AGENT.md](../agents/BROWSER_AGENT.md), Concurrency / Multi-user).
- **Excel workbooks** are not a container but a worker process each, with a memory and
  time limit, and they wait in the `workbook` fair queue: as many side by side as free
  memory allows (at most 8), at most 12 waiting and 3 of them from one person, at most
  15 s. Its row in `vaf health` counts waits and busy refusals only; a workbook refused for
  memory or time is in the log, not in the row. See
  [EXCEL_WORKBOOK.md](../documents/EXCEL_WORKBOOK.md#isolation-the-worker-process).
- **The preview upload is not cancelled by a disconnect.** It awaits inline in the
  socket's loop, as it did around the 60 s HTTP call; the 15 s wait bounds it now. Each
  add re-sends every document of the viewer and converts the Office ones again, one after
  another, so one socket has at most one preview waiting; that re-send belongs to the
  upload protocol, not to the queue.
- **Browser pool start, sandbox environments, admin jobs, mail and calendar sync**: the
  pool admits or falls back and never waits, environments are per-person containers, a
  second repair, backup or update is refused on purpose, and sync runs in the
  background where nobody waits live.

---

## Database & Cache Services

### PostgreSQL (`vaf-memory-db`)

- **Port:** 5432
- **Purpose:** Memory/RAG storage and Auth/User database
- **Extension:** pgvector for vector similarity search
- **Volume:** `vaf_memory_pgdata`

**Connection String:**
```
postgresql://vaf:vaf_dev_secret@localhost:5432/vaf_memory
```

> **Warning:** Do not delete `vaf_memory_pgdata` volume - it contains user accounts and memories.

### Redis (`vaf-redis`)

- **Port:** 6379
- **Purpose:** Cache for embeddings and sessions
- **Volume:** `vaf_redis_data`

**Connection URL:**
```
redis://localhost:6379/0
```

The password is **not** part of `redis_url`: it lives in the data keyring and is spliced
into the URL at connect time (`vaf/memory/cache.py`), and handed to the container through
`REDIS_PASSWORD` in `~/.vaf/compose.env`. A password written into `redis_url` by hand wins
and is left alone.

---

## Document Conversion (Gotenberg)

The `vaf-gotenberg` container converts Office documents (DOCX, XLSX, PPTX, ODT, ODS, ODP) to PDF using LibreOffice. This enables the Document Viewer to display the original layout with full design fidelity (fonts, colors, images).

**API Endpoint:** `POST http://localhost:5005/forms/libreoffice/convert`  
**Form field:** `files` (multipart file upload)

```bash
# Test DOCX → PDF
curl -X POST http://localhost:5005/forms/libreoffice/convert \
  -F "files=@document.docx" \
  -o result.pdf
```

**Configuration:** `document_conversion_docker_url` in `~/.vaf/config.json` (default: `http://localhost:5005`)

When Gotenberg is running, uploaded Office documents in the Document Viewer are converted to PDF and displayed in their original design. Without Gotenberg, VAF falls back to HTML rendering (python-docx, openpyxl, python-pptx). The PDF is not stored: when the chat is opened again after a reload or on another device, the viewer has it made again (`GET /api/file/as-pdf`) for the documents that come on screen, one after the other. Such a request waits in a queue of its own first (`attachment-page`, the same numbers), before the file is read, and then for the converter like an upload. Measured with generated text documents: 2 pages 0.26 s, 26 pages 0.4 s, 127 pages 1.1 s; documents with many pictures were not measured.

The conversions wait their turn in the `gotenberg` queue (see Queues above). When the queue is too busy (no turn within 15 s, or the queue or the person's share of it full), the viewer shows a notice and the document in the same simpler layout: DOCX, XLSX and PPTX as HTML, ODT, ODS and ODP as their extracted text. The host's own LibreOffice is tried only when Gotenberg failed for another reason: through VAF's contained runner (a fresh profile and temporary files in a private folder, the environment allowlist, a process group or Windows job ended on its 60 s timeout), for a DOCX of at most 100 MB giving at most 200 MB of PDF, and sharing the two LibreOffice turns the workbook recalculation uses; without a turn within 10 s, or when that conversion fails, the viewer shows the simpler layout without a notice (the document is still shown; only the queue refusing a turn has one).

**Workbook recalculation uses the same image, not the service.** After VAF saves an Excel workbook it recalculates the formulas with the LibreOffice in `gotenberg/gotenberg:8`, as a throwaway container of its own per recalculation (`docker run --rm`, `--network none`, its own memory cap, one CPU, read-only, every capability dropped, a copy of the workbook that VAF rebuilt with openpyxl on stdin and the result on stdout), at most two at once. It never calls the running `vaf-gotenberg` service, shares no memory or network with it, and works while the stack is stopped as long as the image is present; it never pulls the image. The setting `workbook_recalc` chooses the lane. See [EXCEL_WORKBOOK.md](../documents/EXCEL_WORKBOOK.md#recalculation-recalculate_workbook).

Important: Gotenberg is a **preview/rendering** service, not the mutable editing engine for the native DOCX editor. The native DOCX editor uses VAF's own DOCX-first document model and dedicated load/save endpoints; Gotenberg remains responsible for high-fidelity Office-to-PDF rendering.

**License:** Gotenberg is MIT; LibreOffice is MPL 2.0 – both are permissive/weak-copyleft and compatible with an AGPL-3.0 project like VAF.

---

## Sandbox environments

Code runs in sandbox environments VAF starts itself with `docker run`, not through compose:
one scratch environment per person for `python_sandbox` and `run_tests`, plus the temporary
and project environments a person creates. Their image (`vaf-sandbox-env`) is built from the
Dockerfile inside the package, in the background the first time the stack starts. They carry
the label `org.veyllo.vaf.env`:

```bash
docker ps -a --filter label=org.veyllo.vaf.env=1
```

How many exist and run is also shown next to the services: `vaf repair --check` prints them
as `vaf-env-*`, and Settings, Advanced, Update and Repair draws a Sandbox node (see
[Status and Repair](#status-and-repair) below).

The model, the network profiles and the limits are in
[SANDBOXING.md](../security/SANDBOXING.md#sandbox-environments).

Earlier versions ran one shared container, `vaf-sandbox`, with the volume
`vaf_sandbox_workspace` and the networks `vaf-sandbox-network` and `vaf-sandbox-ephemeral`.
The stack start removes all four on an existing install.

---

## Volume Management

All data is preserved across container restarts:

| Volume | Purpose | Can Delete? |
|--------|---------|-------------|
| `vaf_memory_pgdata` | PostgreSQL data (users, memories) | **NO** |
| `vaf_redis_data` | Redis cache | Yes |
| `vaf_tts_models` | TTS model cache (all languages) | Yes |
| `vaf_tts_config` | TTS runtime/config cache | Yes |
| `vaf_stt_models` | STT model cache | Yes |
| `vaf-browser-profile-<hash>` | One person's own browser: its cookies, logins and saved site data (created by VAF, not by the compose file) | **NO** - every site that browser is signed in to signs out |
| `vaf-env-vol-<id>` | The files of a sandbox environment (`vaf env`, created by VAF) | **NO** - `vaf env delete` removes one with its environment |

The last two are not in `docker-compose.memory.yml`, so `docker compose ... down -v` leaves
them where they are; `vaf backup create` takes them, and `vaf env prune` removes the volumes
of environments that no longer exist.

**Stop containers without removing data:**
```bash
docker compose -f docker-compose.memory.yml stop
```

**Remove the containers but keep the data (volumes):**
```bash
docker compose -f docker-compose.memory.yml down
```

**Remove containers AND volumes (data loss):**
```bash
docker compose -f docker-compose.memory.yml down -v
```

This deletes the memory database with every account, and after `vaf secure rotate-db`
the next database starts with the published passwords while `config.json` names the
rotated ones: see "Reset Database" in [MEMORY_SYSTEM.md](../memory/MEMORY_SYSTEM.md).

---

## Selective Service Management

### Stop Only Speech Services

```bash
docker compose -f docker-compose.memory.yml stop tts stt
```

### Start Only Database and Redis

```bash
docker compose --env-file ~/.vaf/compose.env -f docker-compose.memory.yml up -d postgres redis
```

### Restart TTS After Configuration Change

```bash
docker compose -f docker-compose.memory.yml restart tts
```

---

## Auto-Start & Smart Update

### During Installation (`install.sh` / `install.ps1`)

A runtime is **required**: VAF keeps users, auth, setup and memory in a PostgreSQL/pgvector container, so it
is needed to finish setup and sign in. The installer uses whatever engine you already have and otherwise
sets up a free one for you - no Docker Desktop licence needed:

- **Windows**: auto-installs **Rancher Desktop** (engine `moby`).
- **macOS**: uses **Docker Desktop** if installed, otherwise **auto-installs and starts Colima** via Homebrew.
- **Linux**: auto-installs the distro Docker package, enables it via systemd, and adds you to the `docker` group (uses an existing Docker if already present).

When a runtime is present (or has just been set up), the installer manages the stack:

1. **Change Detection**: After a `git pull`, the installer checks whether `docker-compose.memory.yml` has changed (via `git diff HEAD~1 HEAD`).
2. **Auto-Start the Engine**: If the engine is installed but not running, the installer starts it automatically:
   - **macOS**: starts Docker Desktop if present, otherwise `colima start`
   - **Linux**: `sudo systemctl enable --now docker` (or `sudo service docker start`); a server-mode install additionally runs `sudo systemctl enable docker` unconditionally, because the bootstrap path is skipped when the daemon is already running and the memory stack must survive a reboot
   - **Windows**: starts Rancher Desktop (and does **not** restart it if it is already running)
3. **Wait for Readiness**: The installer polls until the daemon is responsive (up to ~60–120s on a first Colima boot).
4. **Apply Changes - two-phase**: it brings up the core registry-image services first
   (`postgres redis stt gotenberg`) so a slow local build of `tts`/`vaf-browser` can never block the
   database the app needs to boot, then starts those optional services best-effort with a plain
   `up -d`, which builds an image only when it is missing (VAF's own start adds `--build`, see
   below). The installer does not keep this list itself: it asks `vaf profile --services core` and
   `--services optional`, so the `api` profile leaves `stt` and `tts` out here as well
   (`tests/test_inference_profile_cli.py` refuses a service list written into an installer). Every
   one of these calls passes `--env-file ~/.vaf/compose.env` when the file exists, so an upgrade
   keeps the Redis password and the browser's stream credential (the same test refuses a call
   without it); a first install has no file yet, and VAF's first start writes it and recreates the
   two containers.
   `up -d`:
   - Starts new services (e.g., Gotenberg after an update that adds it)
   - Recreates services whose configuration changed
   - Leaves unchanged, running services untouched
   - Does NOT rebuild local images on its own, which is why VAF's own start runs `tts` and
     `vaf-browser` with `--build`: they are built from this repository rather than pulled, so without it a
     checkout that moves ahead of its images keeps running the old ones and nothing says so.
     An unchanged build context is a cache hit and costs seconds. Note that `vaf update` never
     builds an image either, so an image cannot be repaired by updating.
   - A cache hit also keeps the image's ID, because every build of VAF's start (the
     `--build` and the age gate below) runs with buildx's default attestations off
     (`BUILDX_NO_DEFAULT_ATTESTATIONS=1`, set in `_compose_env` in
     `vaf/core/service_stack.py`). With them, on an engine that uses the containerd image
     store, every build is stored as an index whose provenance attestation differs per
     build, so a full cache hit still got a new image ID: compose recreated `vaf-browser`
     and `vaf-tts` at every start although nothing in them had changed, and the browser
     pool, which compares image IDs, recreated every per-user browser the first time it
     was opened afterwards. `docker info --format '{{range .DriverStatus}}{{.}} {{end}}'`
     prints `driver-type io.containerd.snapshotter.v1` on such an engine; on the classic
     image store builds carry no such index, and nothing changes. The first start after
     the update that brought this switch still recreates the two containers and each
     per-user browser one last time (the images built before it carry the attestation);
     from the next start on they are left alone until their content changes. A value of
     `BUILDX_NO_DEFAULT_ATTESTATIONS` already in VAF's environment is kept, so a value that
     turns the attestations back on (such as `0`) brings the per-start recreation back.
     The installers' first build and a hand-run `--build` from these docs attach the
     attestation, which costs one recreation at the next VAF start. The sandbox
     environments' image is built separately (`docker build` in
     `vaf/core/environment_image.py`, with the attestation) and has no such churn: it is
     built only when it is missing or older than its age budget, so its ID changes only
     with a real rebuild.
   - The cache hit has a second face for the browser: its apt layer installs an UNPINNED
     Debian Chromium, and a cached `--build` never re-runs that layer, so the browser engine
     would age forever while `--build` reports success. The age gate closes that class: once
     the `vaf-browser` image is older than `browser_image_max_age_days` (default 14, admin-only,
     `0` = off), the start first pulls the Dockerfile's base images into their local tags and
     then runs one `build --no-cache vaf-browser`, so the base image and Chromium are actually
     refreshed - and stay refreshed: `build --pull` alone used a fresh base for that one build
     and left the local tag on the old one, so the cached `--build` right after it put the old
     engine back (measured: Chromium 154 built, 151 back seconds later, the gate firing at every
     start). A failed fresh build never blocks the start; it is recorded as a
     `browser_image_stale` security event and the old image keeps serving.

> **Note:** Data in named volumes (e.g., `vaf_memory_pgdata`) is never lost during `up -d`. Only container images and configuration are updated.

### When VAF Starts (`vaf tray` or `vaf run`)

When you start VAF (Desktop shortcut, `vaf tray`, or the terminal app `vaf run` with an agent of its own), it brings up the Docker stack if Docker is available. A terminal attached to the running service starts no containers: the service did. The lifecycle lives in one place, `vaf/core/service_stack.py`: engine bootstrap (macOS starts Docker Desktop or Colima, Windows starts Rancher/Docker Desktop), then a two-phase compose up - core registry-image services first (postgres, redis, stt, gotenberg), the locally built ones (tts, vaf-browser) best-effort afterwards, so a failed local build can never take the database down with it. Every step uses the compose file of the checkout the running code belongs to (`find_stack_root`), whatever folder VAF was started in. Under the `api` inference profile both phases leave the speech containers out. `vaf run` starts the stack in the background so booting the model never waits on a compose up.

Note that quitting the TRAY stops the stack (containers and data survive for a fast restart) - and the terminal app starts it as well (see below).

**How the quit stops it** (`quit_app` in `vaf/tray.py`, `stop_service_stack` in `vaf/core/service_stack.py`):

- The quit first cancels its own stack start (`cancel_start`). A start still running used to race the stop: `compose stop` picks its containers when it begins, and the start's `up --build` then created tts and vaf-browser behind it, which nothing stopped again. Now every later start phase is skipped, and a compose `up`/`build` this process is still running is ended - found by parentage (our own children naming this compose file), never by name. The flag check and the launch of a step are two moments, so the stop keeps cancelling until the start has returned (up to 8 s): a step launched just after its first scan is ended on the next one. When one was cut short, the stop makes a second pass two seconds later, unless another VAF instance holds the service port by then.
- The per-user browser containers (`vaf-browser-u-*`, created with `docker run`, so `compose stop` never sees them) are stopped too, in parallel with the stack stop: the ones this process's pool started or adopted (healthy or not), never every container by name, and not one another VAF process is connected to, since a `vaf run` session can use the same container. NAMED BOUNDARY: one orphaned by a crash keeps running until its scope uses the browser again and it idles out.
- The sandbox environments (created with `docker run`, so `compose stop` never sees them either) are stopped in a thread of their own, in parallel with the browsers: every running one that is not busy, and the registries proxy with them unless a busy registries environment still needs it. A busy one (a `vaf env exec` or a coder in another process) is left running. Stopped, not removed: the next use starts them again.
- tts and stt run behind docker-init (`init: true`), like vaf-browser. As PID 1, `sleep` and the Flask server had no SIGTERM handler, the kernel applies no default action to PID 1, and every stop waited out the grace and ended in SIGKILL (exit 137); stt has a handler only once its server runs, so a quit during its model load did the same. The rule is pinned for every service: one without `init: true` must be listed in `tests/test_stack_quit_during_start.py` with the reason its own PID 1 handles SIGTERM (postgres and redis exec their server, gotenberg ships tini).
- The quit waits for this stop, bounded inside its 25 s force exit; a `compose stop` still running at the bound carries on as its own process. NAMED BOUNDARY: nothing else is handed to a process that outlives the quit on purpose - a stop running after VAF exits would race a new instance starting the stack right after.

Why the terminal app starts it too: a terminal-only session after a tray quit used to run against a dead memory database. Without a compose file of its own (a pip install ships none, and one in the current folder does not count) or without Docker, the start is skipped and the memory tools name the unreachable database instead of pretending the memory is empty.

### If Docker Wasn't Running During Install

Start VAF, or run `vaf repair`: both start the services the inference profile needs (see
[Start the Services](#start-the-services) for the same by hand).

---

## Status and Repair

```bash
vaf repair --check     # report the status, change nothing
vaf repair             # start what is stopped, restart what does not answer
vaf repair --json      # the same result as machine-readable JSON
```

The same run is available as `/repair` inside the terminal app and under
**Settings -> Advanced -> Update and Repair** in the Web UI.

`vaf/core/service_health.py` answers the two questions that come after starting the
stack: what state is each service in, and what can be done about a broken one. It is
the single implementation behind every surface that asks (the terminal, the TUI, and
the admin dialog in the web UI), and it needs no Docker to be tested because every
probe is injectable.

**What a status snapshot reports** (`collect_service_status()`), per service from
the registry (`SERVICES` in `vaf/core/service_stack.py`, one entry per compose
service):

| Field | Meaning |
|---|---|
| `exists` / `running` | from a single `docker inspect` over all containers |
| `health` | the container's own compose health check (`healthy`, `unhealthy`, `starting`, `none`) |
| `host_ports` | what the container actually publishes |
| `configured_port` / `port_mismatch` | the port VAF is configured to reach it on, and whether the two disagree |
| `probe_ok` | whether the service ANSWERED (TCP connect, HTTP GET, or `SELECT 1` for the database) |
| `starting` / `starting_seconds_left` | the container is inside its own start window: booting, not broken |
| `state` | `ok`, `warn`, `error`, `absent`, `off` (the inference profile leaves it out), or `unknown` when the daemon is down |
| `needed` | false for a service the inference profile leaves out; such a row is never an issue, never started by a repair, and `vaf top` shows it grey |
| `reason` | one sentence, the same text the dialog and the terminal print |

The terminal views (`vaf repair`, `vaf top`) colour a row by its `state` from one map:
`ok` green, `warn` yellow (a container still starting, a service that answers while its own
health check reports unhealthy, or an optional service that needs attention), `error` red,
the rest grey.

The snapshot also carries one **host** row, `host: {ip_forward, forwarding_ok, reason}`:
the Linux kernel's `net.ipv4.ip_forward` switch, read from `/proc` (no command, no
privilege). With it off every container runs and none can reach the internet: the
browser never brings its CDP port up, nothing can be pulled, and the service rows look
like that many separate failures. Docker switches it on when it starts; a firewall
reload or a system update that re-applies `/etc/sysctl.d` (openSUSE's `70-yast.conf`
carries `net.ipv4.ip_forward = 0`) switches it back off behind Docker's back. Measured
twice on one host. `forwarding_ok` is `null` on macOS and Windows, where the engine runs
in a VM that forwards for itself. The terminal prints the row as `Host: IP forwarding
OFF`, and the dialog lists it as `host` above the containers.

And one **sandbox** row, `sandbox: {state, environments, running, image_built, reason}`
(`derive_sandbox_status`, from `EnvironmentManager.summary()`): how many sandbox
environments exist and run, everybody's, counted and nobody named, and whether their image
is built. It sits next to `services`, not among them, because the environments are no
compose service: VAF starts them itself, on demand, so a repair has nothing to start for
them, and none existing is the normal state of a machine nobody has run code on yet.
`state` is `ok` while one runs, `idle` otherwise (none created, or all stopped), and
`unknown` when docker does not list them. The terminal prints it as `vaf-env-*` after the
services (`vaf repair --check`, the TUI, and `sandbox` in `vaf top`), and the dialog draws
it as a Sandbox node below the containers, green while one runs and grey otherwise. It is
never one of the issues and never fails a check.

And one **browser_pool** row, `browser_pool: {state, mode, running, ceiling, room, free_mb,
reason}` (`derive_browser_pool_status`, from `browser_pool.pool_status()`): the per-user
browsers, counted and nobody named. `mode` is `auto`, `fixed` or `off`; `room` is how many
more may start right now, computed by the same rule the next admission uses
(`admission_room`), so the row and the decision cannot disagree; the reason spells it out,
for example "Automatic: 2 running, room for 0 more (6.7 GB free, 2.4 GB kept free, 2 GB
reserved per browser)." `state` is `ok` while one runs, `idle` when none runs, `off` when
`browser_pool_max` is `0`, and `unknown` when docker is not reachable or does not list the
running browsers (the pool then starts none until it does). Like the sandbox it
sits next to `services` and not among them: the pool starts one browser per person on
demand and the idle reaper stops it, and a full pool sends people to the shared browser,
the designed fallback. So it is never one of the issues and never fails a check (not in
`stack_problems`, so not in `vaf health` either). The terminal prints it as
`vaf-browser-u-*` after the sandbox line (`vaf repair --check`, the TUI, and `browser_pool`
in `vaf top`), and the dialog draws it as a Personal browsers node below the Sandbox node.

**Still starting is not broken.** Right after a start a database does not answer
yet, so a status that called that "does not answer" would send someone to a
repair button for something that needs a few more seconds. Docker's own health
status decides wherever it exists (`_counts_as_starting`): `starting` always counts,
inside the `start_period` from the compose file and past it. Inside the start period
a container counts as starting until it is seen up: `healthy` and answering VAF's
probe ends the window at once, and `unhealthy` is never "starting", because Docker
reports it only after a check succeeded and then failed. `healthy` alone is not
enough, because the STT check ends in `|| exit 0` and so always passes, and the STT
webservice loads its model before it listens: for that long Docker calls it healthy
and it refuses connections, and the window is what keeps a repair from restarting it
mid-load. A container with no health check has no start period and is never
"starting" on that account. The window's numbers come from the container:
the start periods differ per service (30s for the database, 120s for the speech
containers), so any single figure VAF invented would be wrong for most of them.
A container the stack start has not reached yet counts as starting too: the start brings the optional containers up after a `--build`, so for that long they exist and are stopped, and a status that called that a fault sent people to Repair. `start_in_progress()` in `vaf/core/service_stack.py` answers from this process's own start and from the process table (a compose `up` or `build` of this stack in any process, so `vaf repair --check` in a terminal sees the tray's start), and a crashed start leaves nothing behind. A container that crashed is not counted as on its way up: stopped by a stop ends in 0, 143 or 137 (`compose stop` leaves the speech containers at 143), any other exit code stays the error it is. The snapshot repeats this at the top level as `starting` and
`starting_seconds_left` so a caller does not have to re-derive it, which is what
lets the Repair button wait and count down instead of offering to fix a stack
that is already on its way up.

A running container is not a reachable one: the probe is what catches a firewall
dropping loopback traffic, a service still loading, and a port published somewhere
other than where VAF looks. When the Docker daemon is unreachable, nothing else is
attempted - no inspect, no probes - so a status call costs one `docker info` instead
of a timeout per service.

**What a repair run does** (`repair_service_stack()`), in order, reporting every step
as it finishes:

1. **Daemon.** Reachable? If not, why: no docker CLI at all, a socket this user may
   not read (the Linux `docker` group case), or a daemon that is simply down. Only
   the last one is started automatically (macOS Docker Desktop or Colima, Windows
   Rancher or Docker Desktop, never restarting a runtime that is already running);
   it then waits up to 120 seconds for readiness.
2. **Compose file.** The one of the running installation; the step names its folder.
   None means a pip install, which manages no stack. That is reported honestly, not as
   a failure to fix, and a compose file in the current folder is not used instead.
3. **The host's forwarding switch**, before any container is touched. With
   `net.ipv4.ip_forward = 0` the run switches it on (`sysctl -w`) and writes
   `/etc/sysctl.d/99-vaf-docker-ip-forward.conf` so the next `sysctl --system` keeps it
   on (`99-` sorts after the distribution's files, so it has the last word). This is the
   one elevated step of a repair, through the lane the firewall setup already uses
   (`vaf.network.firewall.elevation_argv`): a native polkit password dialog on a
   desktop, non-interactive `sudo -n` headless, never a hanging terminal prompt. A
   refused or dismissed dialog fails the step with the two commands to run by hand. A
   process that cannot gain root at all (a repair started from the web UI of a server
   runs inside its systemd service: `vaf.network.firewall.elevation_unavailable()`)
   does not try; the step names why, with the same two commands.
   First, because every restart below would succeed and change nothing while the
   switch is off.
4. **Missing or stopped containers.** One idempotent `compose up` for the whole
   stack, not one command per container.
5. **Running but unreachable, or unhealthy.** `docker restart -t 5 <container>` -
   unless the container is still starting, which is left alone: restarting
   something that is booting throws away the progress it has made and begins
   the wait again.
6. **Port mismatch.** Reported with both numbers and the config key that carries the
   expectation. Never corrected: which port VAF talks to is a configuration decision,
   and a restart cannot make two different numbers agree anyway.
7. **Still unreachable afterwards.** The OS firewall hint for this platform (the
   `DOCKER-USER` chain on Linux, Defender on Windows, the application firewall on
   macOS). Detection only. When step 3 has just switched forwarding on, a container
   that does not answer yet is reported as recovering from that ("check again in a
   minute") instead, because a firewall hint would point the wrong way.

**What repair never does:** no `compose down`, no volume or image removal, no config
writes, no restart of a container runtime that is already running, no restart of a
container that is still inside its start window, and no privilege escalation for the
engine - a daemon needing `sudo systemctl start docker` gets a named instruction
instead of a sudo attempt. The forwarding switch in step 3 is the one exception, and
it is a switch, not a service: one kernel setting and one drop-in file, both named in
the step's message, both reversible by hand.

## Health

```bash
vaf health             # the checks and the verdict; exit 0 ok, 1 degraded, 2 down
vaf health --json      # the same as JSON
curl -sk https://<address>:<port>/api/health   # a monitor: {"status": "ok"}, 503 when down
```

The repair answers for the containers. Whether the installation works is a wider question,
and two failures leave every container healthy while VAF stops working: the disk filling up
(the database stops writing, a backup cannot be written) and the server's agent loop dying
(the page loads, every request but the chat is answered, and no chat gets an answer again).
`vaf/core/health.py` asks all three, whether the scheduled backups run, under vLLM the local engine, how the server's queues are doing (and whether a fair queue turned somebody away), and how often the model got stuck in a chat:

| Check | What it reads | Down when | Degraded when |
|---|---|---|---|
| `services` | `stack_problems()` over one status snapshot, the same reading `vaf repair --check` exits on | a required service is unusable, or Docker is unreachable where VAF runs a stack | an optional service is broken or starting, or the host's IP forwarding is off |
| `disk` | free space on the fullest disk among the data folders, the backup folder and Docker's root directory (named in `docker info`, when it is a path on this machine) | less than 1 GB free | less than 5 GB free |
| `backup` | the scheduled backups (`backup_schedule.backup_check`) | never | the last scheduled run failed, or the newest backup is older than its interval and a day |
| `agent` | the agent loops of the server process (`headless_runner.worker_status`) | none is left | some have stopped |
| `queues` | only where there is a queue to show: the fair queues the process registered (the server's speech lanes, the document preview's `gotenberg`, the Excel workers' `workbook` once a workbook was opened in that process, and the shared browser's `browser:vaf-browser`; a per-user browser instance's queue is unlisted and never shown, its name is a scope hash), the chat-turn queue in the process that runs the agent loops (`chat`: waiting turns, served, wait p50/p95 and service p50), and, while vLLM is the local engine and its server runs, vLLM's own scheduler read from its `/metrics` (`vllm: <n> waiting, <n> running, queue time mean <t> since start`); per queue the length, the requests served, wait p50/p95 and service p50 over the last 15 minutes, and the refusals; `--json` and `/api/system/health` carry the numbers as `metrics` (counts, never who) | never | a queue turned somebody away (`timeout` or `full`) in the last 15 minutes; a hang-up (`cancelled`) does not count, and the chat queue and vLLM never turn anybody away |
| `engine` | only while vLLM is the local engine (`local_engine = vllm`): the platform verdict, the managed install, the model, whether its server runs, read from `local_engine.status_row`, the row Update and Repair draws ([VLLM_ENGINE.md](../llm/VLLM_ENGINE.md)), without asking vLLM's `/health`; under the `api` inference profile: ok, `Not used: this installation runs without local models (profile "api").` (no local engine runs there; the same sentence as a container the profile leaves out) | never | vLLM cannot run on this machine, it is not installed, its environment was set up by an earlier VAF and a start refuses it (`outdated`), or its last start failed and is remembered (`vllm_failed`) |
| `model` | only in the process that runs the agent loops, and only when a chat turn was scored in the last 60 minutes: the model-health counts of `vaf/core/model_health.py` (`In the last 60 minutes: 14 turns scored, 2 health retries (1 forced), 0 stuck notes.`): a scored turn is one of a person's own turns the stuck-model check read, a health retry is the one time the model was asked again, and "forced" counts the retries in which the model had to call a tool instead of answering in text; `--json` and `/api/system/health` carry them as `metrics` (counts, never who) | never | never: a stuck model is a condition of one chat, which that chat already tells its person, and a new chat fixes it |

The verdict is the worst check. `vaf health` asks the running VAF, because the agent loop
can only be seen inside it; when nothing answers, "VAF is not running" is the first finding
and the services and the disk are checked from the terminal. `GET /api/health` needs no
account and answers only the word, from a snapshot at most 15 seconds old, so a poller
cannot make every request run Docker; the network admission still applies, so on a server
reached over a VPN only the VPN's peers can ask. The checks themselves are at
`GET /api/system/health`, for an admin. `GET /api/heartbeat` stays what it was: the process
answers, nothing more.

Not in the web UI, deliberately: the Update and Repair dialog shows what a repair can act
on, and neither a full disk nor a stopped agent loop is something it can repair; they are
reported where an operator watches a server, the monitor and the terminal.

## Configuration

VAF configuration for Docker services (`~/.vaf/config.json`):

```json
{
  "speech_tts_enabled": true,
  "speech_tts_engine": "docker",
  "speech_tts_docker_url": "http://localhost:5002",
  "speech_tts_docker_url_de": "http://localhost:5002",
  "speech_tts_docker_url_en": "http://localhost:5002",
  "speech_tts_docker_url_fr": "http://localhost:5002",

  "speech_stt_enabled": true,
  "speech_stt_engine": "docker",
  "speech_stt_docker_url": "http://localhost:5003",

  "document_conversion_docker_url": "http://localhost:5005",

  "memory_db_url": "postgresql://vaf:vaf_dev_secret@localhost:5432/vaf_memory",
  "redis_url": "redis://localhost:6379/0",
  "redis_enabled": true
}
```

The `vaf-tts` and `vaf-stt` containers are required only for the local speech lane
(`speech_tts_provider` / `speech_stt_provider` empty). When a cloud voice provider is
selected in Settings > Voice (TTS: ElevenLabs or OpenAI; STT: Veyllo, ElevenLabs, or
OpenAI), speech works without the matching container. See
[SPEECH_FEATURES.md](../web-ui/SPEECH_FEATURES.md).

---

## Building Custom Containers

### Rebuild TTS Multi-Language Container

```bash
cd docker/tts-multilang
docker build -t vaf-tts-multilang:latest .
```

Its Python packages come from `docker/tts-multilang/requirements.lock`, every file checked against
its hash. To change one, edit `requirements.in` beside it and regenerate the lock with the command
in its header.

The container includes:
- Piper TTS with ONNX runtime
- Pre-downloaded voice models (DE, EN, FR)
- ffmpeg for OGG/Opus conversion
- Flask API server

---

## Troubleshooting

### Containers Not Starting

```bash
# Check Docker status
docker info

# View container logs
docker logs vaf-tts
docker logs vaf-stt
docker logs vaf-memory-db
```

### Containers Run but Have No Internet (Linux)

The browser container relaunches Chromium every 30 seconds and its log says
`Chromium did not become ready in time`, `vaf repair --check` lists the browser as
"runs but does not answer", DNS fails inside every container:

```bash
cat /proc/sys/net/ipv4/ip_forward        # 0 = the cause
docker exec vaf-browser getent hosts www.google.com   # empty = no egress
```

The host has IP forwarding switched off, so the kernel does not route the containers'
packets out. Docker switches it on at daemon start; a firewall reload or a system update
that re-applies `/etc/sysctl.d` switches it back off (openSUSE: `70-yast.conf` carries
`net.ipv4.ip_forward = 0`). `vaf repair` (or the Repair button) switches it on again and
writes `/etc/sysctl.d/99-vaf-docker-ip-forward.conf`, asking for the password once. By
hand:

```bash
sudo sysctl -w net.ipv4.ip_forward=1
echo 'net.ipv4.ip_forward = 1' | sudo tee /etc/sysctl.d/99-vaf-docker-ip-forward.conf
```

The browser container heals itself afterwards; nothing needs a restart.

### TTS Not Responding

```bash
# Test TTS health
curl -X POST http://localhost:5002/synthesize \
  -H "Content-Type: application/json" \
  -d '{"text": "Test"}' -o /dev/null -w "%{http_code}"
# Should return: 200
```

### STT Returns 422 Error

- Ensure audio file is valid (WAV, MP3, OGG)
- Check field name is `audio_file` (not `file`)
- View STT logs: `docker logs vaf-stt`

### Database Connection Issues

```bash
# Test PostgreSQL
docker exec -it vaf-memory-db psql -U vaf -d vaf_memory -c "SELECT 1;"

# Test Redis (the container knows its own password via $REDIS_PASSWORD)
docker exec -it vaf-redis sh -c 'redis-cli ${REDIS_PASSWORD:+-a "$REDIS_PASSWORD"} ping'
# Should return: PONG
```

A bare `redis-cli ping` answers `NOAUTH Authentication required` whenever the container
was started with a password.

---

## Related Documentation

- [SPEECH_FEATURES.md](../web-ui/SPEECH_FEATURES.md) - Detailed speech integration documentation
- [MEMORY_SYSTEM.md](../memory/MEMORY_SYSTEM.md) - Memory and RAG documentation
- [SANDBOXING.md](../security/SANDBOXING.md) - Sandbox security documentation
