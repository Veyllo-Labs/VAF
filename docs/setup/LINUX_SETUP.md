# VAF on Linux: Setup & Usage Guide

Supported distributions: **Ubuntu / Debian / Mint / Pop!_OS**, **Fedora / RHEL / Rocky / Alma**, **Arch / Manjaro**, and **openSUSE**. Immutable/transactional distributions (openSUSE MicroOS, Leap Micro) are not supported yet; the installer detects them and stops early. Support is planned.

---

## Installation

The automated installer ([install.sh](../../install.sh)) is the recommended path. It installs the
build/audio/desktop system packages (step 1; a server install, `--server`, leaves the audio and
desktop ones out, see [SERVER_MODE.md](SERVER_MODE.md#what-a-server-install-leaves-out)),
provisions Python via [uv](https://docs.astral.sh/uv/)
(no system Python required), provisions **Node** (portable download, falling back to your package
manager / NodeSource), and **auto-installs and starts Docker** (distro package + `systemctl enable
--now docker` + adds you to the `docker` group) when it is missing - parity with the macOS and
Windows installers. The package lists below are for the manual path, or if you prefer to install
things ahead of time.

### 1. System Packages

The PortAudio packages (`portaudio*`, `alsa-devel`) serve the terminal microphone, and the
`# Desktop only` command in each block serves the tray icon. A server needs neither: `./install.sh
--server` leaves them out. Installing a server by hand on Ubuntu, leave out `portaudio19-dev`
and the desktop line, and install ffmpeg with `sudo apt-get install --no-install-recommends
ffmpeg`.

**OpenSUSE (zypper):**
```bash
sudo zypper install portaudio-devel alsa-devel python3-devel gcc git nodejs-default npm-default docker docker-compose
# Desktop only: tray icon (Gtk/AppIndicator) and pywebview's GTK fallback (WebKitGTK):
sudo zypper install typelib-1_0-WebKit2-4_1 libwebkit2gtk-4_1-0 gobject-introspection-devel cairo-devel
```

**Fedora (dnf):**
```bash
sudo dnf install portaudio-devel alsa-devel python3-devel gcc git nodejs npm docker docker-compose
# Desktop only: tray icon (Gtk/AppIndicator) and pywebview's GTK fallback (WebKitGTK):
sudo dnf install python3-gobject3 webkit2gtk4.1 gobject-introspection-devel cairo-devel
```

**Ubuntu / Debian (apt):**
```bash
sudo apt-get install portaudio19-dev python3-dev python3-venv build-essential git nodejs npm ffmpeg
# Desktop only: tray icon (Gtk/AppIndicator) and pywebview's GTK fallback (WebKitGTK):
sudo apt-get install python3-gi gir1.2-webkit2-4.1 libgirepository1.0-dev libcairo2-dev   # Ubuntu 22.04: gir1.2-webkit2-4.0
```

**Arch:**
```bash
sudo pacman -S portaudio python git nodejs npm docker docker-compose base-devel
# Desktop only: tray icon (Gtk/AppIndicator) and pywebview's GTK fallback (WebKitGTK):
sudo pacman -S python-gobject webkit2gtk gobject-introspection cairo
```

> **Note:** The app window on Linux is Qt (PySide6), not GTK ([LINUX.md](../platform/LINUX.md#runtime-stack-on-linux)), so these GTK packages decide the tray icon, not the window. If they are missing, the tray icon may not appear; the window is unaffected.

### 2. Container runtime *(handled automatically)*

VAF keeps users, auth, setup and memory in a PostgreSQL/pgvector container, so a runtime is required
to finish setup and sign in. **The installer now installs and starts Docker for you** (distro
package + systemd + `docker` group). The manual steps below are only needed if you'd rather set it
up yourself, or to enable an already-installed Docker:

```bash
sudo systemctl enable --now docker
sudo usermod -aG docker $USER
newgrp docker   # or log out and back in
```

### 3. Automated Installation

```bash
chmod +x install.sh
./install.sh
```

The script auto-detects the distribution and installs all dependencies.

### 4. Manual Installation

```bash
# Remove old Windows venv if present
rm -rf venv

# Create new Linux venv. VAF needs Python 3.10 to 3.13: if `python3 --version` shows another
# one, install one of these and use its name here, for example python3.13
python3 -m venv venv
source venv/bin/activate

# Python packages and VAF itself, exactly the versions of this VAF release, every file
# checked against its checksum (add --set headless on a server)
python -I scripts/install_lock.py
# The tray icon (desktop only): built here, needs the gobject-introspection and cairo headers
python -I scripts/install_lock.py --set tray

# Web UI
cd web && npm ci && cd ..
```

> **Note:** If a Windows venv exists (identified by `venv/Scripts/` instead of `venv/bin/`), it must be recreated. `install.sh` detects this automatically.

---

## Start, Stop, Restart

Use `vaf.sh` in the project root:

```bash
./vaf.sh start    # Start VAF (it starts its Docker services)
./vaf.sh stop     # Stop VAF cleanly
./vaf.sh restart  # Restart VAF
./vaf.sh status   # Show what is running
```

The `vaf` command offers the same lifecycle with a live view attached: in a
terminal `vaf start` and `vaf tray` open the dashboard (`vaf top`) after
starting, showing state, utilization, containers and the service log. Ctrl+C
there stops VAF only in the `vaf tray` lane; from `vaf start` it just closes the
view, and `vaf stop` ends the service. Add `--no-watch` / `--no-top` for the
plain behavior, and note that these commands and `vaf.sh` track the running
instance differently (`~/.vaf/service.pid` versus `.vaf.pid` in the checkout),
so pick one lane per machine rather than mixing them.

### What `vaf.sh` does

**start:**
- Checks if Docker containers are running, starts them if not
- If VAF is already running - including an instance started via the tray, which writes no `.vaf.pid` - reports it and exits without starting a second instance
- Otherwise starts VAF in the background (PID stored in `.vaf.pid`)
- Log: `logs/vaf_run.log`

**stop:**
- Sends SIGTERM to VAF process, waits up to 10 seconds
- Stops llama-server cleanly, and a `next dev` development server if one runs
- Releases ports 8001, 8005 and 8080 (not 3000: nothing of VAF listens there)
- Stops all Docker containers (`docker compose down`)
- Fallback: SIGKILL if process does not respond

**status:**
- Reports whether VAF is running by probing the backend health endpoint, so it is correct no matter how VAF was started - directly, via the tray, or via `vaf.sh start` - even when no `.vaf.pid` file exists
- Works in both plain-HTTP and TLS mode (`local_network_tls_enabled`); the `.vaf.pid` file is only used as secondary detail
- Shows whether llama-server is running
- Shows status of all Docker containers, warning with `[!!]` if any container is `unhealthy`

> If VAF was started outside `vaf.sh` (the tray writes no `.vaf.pid`), `status` still detects it via the backend and notes `started outside vaf.sh`. Override the probed port with `VAF_BACKEND_PORT` if you changed `local_network_port` in `config.json`.

### Docker containers (standalone)

```bash
# Start (the services the installation profile needs, with VAF's secrets;
# by hand see DOCKER_SERVICES.md "Start the Services")
vaf repair

# Stop (data is preserved)
/usr/bin/docker compose -f docker-compose.memory.yml down

# Status
/usr/bin/docker ps --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"
```

> **Important:** The project contains a `docker/` subdirectory. Always use the full path `/usr/bin/docker` when running docker commands from within the project directory to avoid a shell conflict.

---

## Wayland / Headless Mode

`vaf.sh start` runs VAF in **headless mode** (`VAF_NATIVE_WRAPPER=1 vaf tray`). In this mode `pystray` is not imported at the start, so no X11 display is required. This works on Wayland, pure server sessions, and any environment without a desktop.

The backend (which also serves the web interface) and the agent loop start as daemon threads inside the same process - no tray icon is shown.

If VAF was started from a desktop session, `vaf tray` opens the window and the tray icon later in the
running VAF, without a restart ([SYSTEM_TRAY.md](../platform/SYSTEM_TRAY.md#a-window-for-a-vaf-that-runs-without-one)).

If you want the X11 tray icon from the start (XWayland required):
```bash
export DISPLAY=:0
export XAUTHORITY=$(ls /run/user/$(id -u)/xauth_* 2>/dev/null | head -1)
./run_vaf.sh tray   # must NOT set VAF_NATIVE_WRAPPER=1
```

---

## GPU Acceleration

VAF uses GPU acceleration in two places:

### 1. Local model inference (llama-server)

Uses **Vulkan** - works with NVIDIA, AMD, and Intel GPUs without the CUDA toolkit (only the GPU driver is needed).

On first start, VAF automatically downloads the Vulkan build for your architecture (`llama-b*-bin-ubuntu-vulkan-x64.tar.gz` or `llama-b*-bin-ubuntu-vulkan-arm64.tar.gz`) if a compatible GPU is detected, the CPU build (`llama-b*-bin-ubuntu-x64.tar.gz` or `-arm64`) otherwise, checks its SHA-256 against the build pinned with the release before anything is unpacked, and installs it into `bin/llama-cpp/`. After an update that pins a newer build, the first start downloads it while the old server still runs, then stops a llama-server that is still running and replaces only `bin/llama-cpp/` (the vLLM environment in `bin/vllm/` and Piper in `bin/piper/` stay). An install from before `bin/llama-cpp/` existed, with the files straight in `bin/`, is moved there the same way, and the old files at the top of `bin/` are removed once the new build runs.

To verify GPU is active, check the server output for:
```
load_backend: loaded Vulkan backend from .../libggml-vulkan.so
```

### 2. Desktop window (Qt WebEngine / Chromium)

VAF enables Chromium GPU rasterization for smooth rendering but deliberately keeps
vsync ON: QtWebEngine runs the GPU in-process, and uncapped repaints
(`--disable-frame-rate-limit` / `--disable-gpu-vsync`) leaked tile/texture RAM into
the renderer process (RSS measured at ~7 GB). `desktop_window.py` therefore avoids
those flags and `--enable-accelerated-2d-canvas`, and instead sets
`--enable-gpu-rasterization`, `--aggressive-cache-discard`,
`--renderer-process-limit=1`, a disk-cache size and a V8 heap cap; the frontend
animates only `transform`/`opacity`. Full detail in
[docs/platform/LINUX.md](../platform/LINUX.md) and the Anti-Leak Notes of
[SYSTEM_TRAY.md](../platform/SYSTEM_TRAY.md).

No manual configuration needed - these are applied automatically.

---

## Known Issues

### llama-server crashes on startup (ABRT / Signal 6)

**Cause:** llama-server build `b4320` crashed in `common_chat_templates_support_enable_thinking` when processing the model's embedded Jinja chat template with `--jinja` enabled. Jinja was enabled by default in that build even without the flag.

**Status:** Fixed - VAF installs the llama.cpp build pinned with its release (`vaf/core/llama_server_pin.json`, the Vulkan build on Linux), which handles the native template correctly, and on the next start after an update replaces an older build in `bin/llama-cpp/` (or, for an install that kept its files straight in `bin/`, moves llama.cpp into `bin/llama-cpp/`). The `--jinja` flag is kept (required for tool calling); `--chat-template chatml` is NOT used so the model's native tool-call format is preserved.

### Docker permission error

```
permission denied while trying to connect to the docker API
```

**Fix:**
```bash
sudo usermod -aG docker $USER
newgrp docker
```

### venv not working after migration from Windows

The Windows venv (`venv/Scripts/`) is not usable on Linux. Recreate it:
```bash
rm -rf venv
python3 -m venv venv
source venv/bin/activate
python -I scripts/install_lock.py
```
