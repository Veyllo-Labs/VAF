# Scripts

This directory contains utility scripts for development, maintenance, and deployment of VAF.

## Main Installation Scripts

> **Note**: The recommended installation method is to use the root-level install scripts.
> See [Installation Guide](#installation-guide) below.

| Script | Platform | Description |
|--------|----------|-------------|
| `../install.sh` | macOS/Linux | Complete auto-installer with Docker detection |
| `../install.ps1` | Windows | Complete auto-installer with Docker detection |
| `../install.bat` | Windows | Wrapper for install.ps1 (double-click to run) |

## Helper Scripts

| Script | Description |
|--------|-------------|
| `setup_mac.sh` | Legacy macOS/Linux setup (use install.sh instead) |
| `setup_win.ps1` | Legacy Windows setup (use install.ps1 instead) |
| `bump_version.py` | Updates the project version across files |
| `create_app_shortcut.py` | Creates desktop shortcuts for VAF |
| `fix_venv.py` | Repairs Windows venv COM registration |
| `update_icons.py` | Regenerates app and tray icons |
| `typing_latency_probe.py` | Measures how fast the chat's message box answers while somebody types: the built web interface (`web/out`), a stub of the server with one long synthetic chat, and a headless Chromium (Playwright, or `--chromium <path>`). One key at a time, or on a clock (`--rate 10`) to see whether the letters fall behind; prints one JSON line per run. See Performance in [WEB_UI.md](../docs/web-ui/WEB_UI.md#performance) |
| `build_readme_banner.py` | Rebuilds the README hero banner (`docs/assets/banner.png` and `banner.gif`) from `terminal.png` and `desktop.png`. Run it after replacing either screenshot; the banner is generated, so editing the images by hand is lost on the next run. Needs Roboto installed to reproduce the committed files byte for byte - without it the script still runs and says which typeface it substituted. Takes a few minutes: the animation renders 52 frames at 2x and maps each to the palette exactly. |
| `generate_vocab.py` | Dev/build-time tooling that expands the backend Vocabulary Book into many languages via the configured LLM (never called at runtime) |
| `wire_contract.py` | Regenerates the snapshot of the web server's wire in `tests/fixtures/wire_contract/` (the OpenAPI spec and the `/ws` message types, with the protocol version and error codes of the registry `vaf/harness/ws_protocol.py`) and the registry's generated TypeScript `web/lib/wsProtocol.ts` with `--write`, and prints the digest the `CHANGELOG.md` line must name; without it, checks and exits 1 on drift. A new `/ws` message type is registered in `vaf/harness/ws_protocol.py` and documented in [WEBUI_WEBSOCKET_FLOW.md](../docs/web-ui/WEBUI_WEBSOCKET_FLOW.md#message-types) first. The snapshot is generated on a scratch home, so your own config does not end up in it. See "When you change an HTTP route or a WebSocket message" in `.github/CONTRIBUTING.md` |

## CI / Lint Gates

These run in CI and can be run locally before pushing. Each fails (exit 1) on a violation.

| Script | Description |
|--------|-------------|
| `ci_check.sh` | Runs the same checks as CI locally (lint gates plus tests, listing the skipped tests grouped by location and reason, with a count), in a venv of its own built from `requirements.lock`, one per checkout (cached under `~/.cache/vaf-ci/`, 1.7 GB each; a run removes the ones of removed checkouts and those no run has used for three days; `VAF_CI_USE_RUNTIME_VENV=1` uses the runtime venv instead, with an advisory verdict) |
| `check_requirements_lock.py` | Checks `requirements.lock` (or, with `--requirements`, another lock: the server's or a tool lock under `.github/requirements/`) for every OS and Python of the CI matrices and the systems users run that no runner stands for, from PyPI metadata, every hash both ways (network); `--drift [--report]` compares the running interpreter's packages with the lock (offline) and refuses a Python that is not an isolated venv |
| `ci_venv.py` | Creates the fresh venv a CI lane installs the lock into (pip and nothing else, never the runner's own packages) and puts its scripts directory on `GITHUB_PATH`; `--check` tells whether the running Python is such an isolated venv (standard library only) |
| `install_lock.py` | Installs the locked packages (`--set desktop` or `headless`) and VAF itself into the Python that runs it, or with `--set tray` those of the tray icon on Linux, with every file hash-checked (pip by hash, the locked setuptools for source builds, no cached built wheels); `--check` only downloads and checks, `--force` reinstalls everything. The installers, every gating CI lane and `ci_check.sh` use it; its docstring lists the exit codes |
| `check_doc_links.py` | Verifies that every relative link in the project's Markdown resolves |
| `check_license_headers.py` | Ensures every first-party source file carries the AGPL SPDX header |
| `check_soul_prompt.py` | Verifies Soul/identity loading and system-prompt building, writing to `logs/` |

## Memory / Database Utilities

| Script | Description |
|--------|-------------|
| `init-memory-db.sql` | PostgreSQL initialization for the Memory System |
| `reembed_memories.py` | Re-embeds all memories and chunks with the current embedding model (run after changing the model) |
| `migrate_users_to_scopes.py` | One-time migration of user data from `users/<username>/` to `scopes/<user_scope_id>/` |

### Row-Level Security (RLS) SQL

SQL for the per-user Row-Level Security hardening of the Memory database. Run as the `vaf` owner role against the `vaf-memory-db` container.

| File | Description |
|------|-------------|
| `rls_app_role.sql` | Creates the non-superuser application role (`vaf_app`) and grants DML |
| `rls_enforce.sql` | Cutover: enables fail-closed, forced Row-Level Security on `memories` |
| `rls_disable.sql` | Rollback that removes RLS enforcement at the database level |

## Dev / Diagnostics

Ad-hoc tooling for local development and troubleshooting (not part of normal install/run).

| Script | Description |
|--------|-------------|
| `check_users.py` | Lists the local users in the auth database |
| `clear_user_data.py` | Wipes user and RAG data for a clean slate |
| `list_mics.py` | Lists available input microphones (voice setup) |
| `repro_stream.py` | Reproduces/inspects streaming-response parsing |
| `attachment_rag_stage_test.py` | Memory profiling harness for attachment-RAG indexing/search |
| `attachment_rag_vector_ramp_test.py` | Memory profiling harness ramping attachment-RAG vector load |

## macOS Tray (`macos/`)

Native macOS menu-bar tray app and its bundler.

| File | Description |
|------|-------------|
| `macos/VAFTray.swift` | Swift source for the native macOS status-bar tray |
| `macos/VAFTray` | Compiled tray binary (built from `VAFTray.swift`) |
| `macos/build_app.sh` | Builds `VAF.app` around the native tray binary |

## Installation Guide

### Quick Install (Recommended)

**Windows:**
```powershell
# Option 1: Double-click install.bat

# Option 2: PowerShell
.\install.ps1
```

**macOS/Linux:**
```bash
chmod +x install.sh
./install.sh
```

### What the Installer Does

1. **System Detection**
   - OS type (Windows/macOS/Linux distribution)
   - CPU architecture (x64/ARM64)
   - GPU type (NVIDIA/AMD/Apple Silicon/Intel)

2. **Dependency Checks**
   - Python 3.10-3.13 (required)
   - Node.js 20+ (for Web UI and WhatsApp)
   - Git (for version control features)
   - Docker (for Memory System)

3. **Installation**
   - Creates Python virtual environment
   - Installs all pip dependencies
   - Installs npm packages for Web UI
   - Configures GPU acceleration if available

4. **Docker Setup (Optional)**
   - Detects Docker Desktop/Engine
   - Starts PostgreSQL + pgvector container
   - Initializes Memory System database

5. **Shortcuts**
   - Windows: Desktop + Start Menu shortcuts
   - macOS: Application bundle in ~/Applications
   - Linux: Desktop entry in ~/.local/share/applications
   - Shell alias: `vaf` command

### Installation Options

```bash
# Skip Docker setup
./install.sh --skip-docker

# Windows equivalent
.\install.ps1 -SkipDocker

# Force recreate virtual environment
.\install.ps1 -Force

# Show help
./install.sh --help
```

### Requirements

| Requirement | Status | Notes |
|-------------|--------|-------|
| Python 3.10-3.13 | Required | Core runtime |
| pip | Required | Package manager |
| Node.js 20+ | Optional | For Web UI and WhatsApp |
| Docker | Optional | For Memory System |
| Git | Optional | For coding features |
| NVIDIA CUDA | Optional | GPU acceleration |

### Memory System (Docker)

The Memory System requires PostgreSQL with pgvector for vector similarity search.

**Start Memory Database:**
```bash
docker compose -f docker-compose.memory.yml up -d
```

**Stop Memory Database:**
```bash
docker compose -f docker-compose.memory.yml down
```

**Connection URL:**
```
postgresql://vaf:vaf_dev_secret@localhost:5432/vaf_memory
```

## Development Scripts

### Version Bumping

```bash
python scripts/bump_version.py
python scripts/bump_version.py --check   # only says whether the model catalog needs a look
```

### Fix Windows venv

```bash
python scripts/fix_venv.py
```

## Conventions

- Scripts should be self-contained or use project-level dependencies defined in `requirements.txt`
- Bash scripts should include appropriate error handling and platform checks
- Python scripts should follow the project's coding standards and include docstrings
- All scripts should support `--help` flag for documentation
