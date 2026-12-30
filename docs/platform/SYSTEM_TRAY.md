# System Tray & Desktop Window

VAF includes a persistent background service managed by a system tray application and a native desktop window. This allows for instant agent availability, dynamic resource management, and a native desktop experience - without requiring the user to open a browser manually.

## Features

- **Native Desktop Window**: VAF opens in its own dedicated window (no browser tab needed), powered by a `pywebview` WebView.
    - Windows: Edge/WebView2 (Chromium-based)
    - macOS: WKWebView (Safari engine)
    - Linux: **PySide6 / Qt WebEngine (Chromium)** - VAF forces `QT_QPA_PLATFORM=xcb` and the Qt backend (not WebKitGTK) and tunes Chromium via `QTWEBENGINE_CHROMIUM_FLAGS` in `vaf/harness/desktop_window.py`. See the rendering/memory note below.
- **Persistent Tray Icon**: A system tray icon on all platforms indicates the server state.
    - **Green / Active**: Server is running, model is loaded into RAM.
    - **Yellow / Idle**: Server is standing by, model is unloaded (saves RAM).
    - **Blue / Persistent**: Model is pinned in RAM (Persistent Mode).
- **Window Minimize to Tray**: Closing the window hides it - the app stays running in the system tray. Click "Open VAF" to bring the window back.
- **Dynamic Resource Management**: Automatically unloads the LLM from RAM after 15 seconds (default) of inactivity to free up system resources. **Never while work is in flight**: the idle check also asks whether the machine is currently busy on the user's behalf (a chat turn running or queued, a sub-agent working, an open voice call), and that term is independent of user activity. Its other inputs describe the USER, not the machine - "is a browser attached" and "has the user typed lately" - and on 2026-07-20 a long tool call was unloaded out from under itself because the user had simply been quiet for a while. The probe fails towards KEEPING the model: a needlessly warm model costs VRAM until the next check, a wrong unload destroys work in progress.
- **WebUI-Aware Idle**: The local model unloads after 15 seconds with no active WebUI WebSocket connections (unless persistence is enabled).
- **Instant Wake-on-Demand**: The server wakes up instantly when you run a CLI command (`vaf run`) or open the Web UI.
- **Graceful Shutdown**: Checks for active CLI sessions before quitting to prevent data loss.
- **Single HTTP Backend**: The tray manages a single `llama-server` on `127.0.0.1:8080`. Other components reuse it instead of spawning duplicates.
- **Hot-Reload Settings**: Changing `n_ctx` (context size) or `gpu_layers` in the Web UI settings automatically restarts the `llama-server` with the new values - no full app restart required.
- **Provider Switch**: Switching provider triggers backend config reload (`RELOAD_CONFIG`) and updates local/API execution mode. The tray's activity loop also reads the provider live and manages the local model: switching to a cloud/API provider **unloads** the local model immediately (frees RAM/VRAM), switching back to local **(re)loads** it - no waiting for the idle window.

## Usage

### Starting the Tray App

**macOS (Recommended):**
1. Open **Spotlight** (Cmd + Space).
2. Type `VAF` and press Enter.
3. VAF will appear in your **Dock** and **Menu Bar**.

**CLI (All Platforms):**
```bash
vaf tray
```

In an interactive terminal this splits in two: the tray itself runs as a
detached child writing the service log, and the terminal shows the live
dashboard (`vaf top`) following that log. Ctrl+C on the dashboard stops VAF -
the contract the foreground tray always had - while closing the terminal window
leaves VAF running (`vaf stop` ends it). With a VAF already running, `vaf tray`
has it show its window, or open one if it was started without
([below](#a-window-for-a-vaf-that-runs-without-one)), says in one line what
happened, and opens the dashboard, which stops nothing on exit. "Already running" means the
singleton port answers (`instance.find_service()`), never that some process runs
`vaf tray`: a dashboard left open by an earlier start has exactly that command
line, and counting it made every later start attach to it and start nothing.

Every non-interactive lane keeps the classic direct run: no TTY (the shell
launchers, `vaf start`, the crash supervisor), an explicit `vaf tray --no-top`,
the macOS native wrapper, or the systemd unit (which declares the journal as
its log). The child is spawned with `--no-top`, so the wrapper can never
recurse into itself.

### Menu Options

- **Open VAF**: Shows the VAF desktop window (brings it to the front if already open).
- **Persistent Server**: Toggle this to keep the model loaded in RAM even when idle (useful for frequent interaction).
- **Quit**: Stops the server, closes the window, and exits the application.

### CLI Integration

While the tray (or `vaf start`) runs, `vaf run` in a terminal is a client of it: the tray's process
runs the agent and holds the model, and the terminal shows the chat
([TUI.md](TUI.md#attached-to-the-vaf-service)). `vaf run --local` and the prompt interfaces run an
agent of their own in the terminal beside it. `vaf run --web` starts the headless service (no tray
icon, no window) when nothing runs, and chats with it.

### A window for a VAF that runs without one

`vaf start`, `vaf run --web` and a service unit start VAF headless: no window and no tray icon.
`vaf tray` opens both later **in that running process**. Nothing restarts: chats, runs and
connections go on. From then on it is a VAF with a window like any other: closing the window hides
it, the menu works, the model is unloaded when idle, and an update or `vaf restart` brings the
window back (the instance record says `tray`). The window costs that VAF about 550 MB of memory
(measured on Linux: 52 MB before, 604 MB after, without a model).

In a terminal, `vaf tray` then opens the dashboard. A start without one (the application icon, the
shell launchers, `--no-top`) opens the browser if there is no window, or none after 25 seconds. A second **headless** start asks
for nothing and opens nothing. What `vaf tray` says when there is no window, always with the address
of the web interface:

| Why | What helps |
| :--- | :--- |
| VAF was started without access to a screen: no display, only one forwarded by `ssh -X`, a session nobody sees (a Windows service, an SSH login on macOS) | start it from the desktop, or see below for a `systemd --user` unit |
| the installation has no window packages (a server install) | the browser |
| the macOS menu-bar app started it, which has an icon of its own | the browser |
| it belongs to another account of the computer (only root gets this far) | the browser |
| trying to open one failed, or takes longer than 25 seconds | try again; the log says why |
| the window it had failed | `vaf stop`, then `vaf tray` |
| an older version runs without a window | `vaf stop`, then `vaf tray` |

A `systemd --user` unit has no display unless it was given one. In a terminal on the desktop, run
`systemctl --user import-environment DISPLAY WAYLAND_DISPLAY XAUTHORITY`, then `vaf restart`.

How it works (`vaf/tray.py`, `vaf/core/instance.py`):

- **The request** is exactly the word `ACTIVATE` on the singleton port, 127.0.0.1:8002. Every account
  of the computer can connect to that port, and so can a web page in the person's browser, so
  anything else is no request: not an HTTP request that holds the word, and no environment value,
  path or command is read from it. The answer is lines of one word (the `WINDOW_*` constants): `wait`
  at once, then the outcome. A caller waits 3 seconds for the first word, so an older VAF, which
  never answers, holds nobody up. An older caller, which hangs up after asking, still gets a window
  that exists to the front; it cannot open one, since nobody can tell any more which account it was.
  The caller closes the connection first, or it is reset: a side that closes in the ordinary way
  first keeps the port busy for a minute, and the singleton check, which must fail on a busy port,
  would refuse the next start.
- **Who may ask.** A window that exists comes to the front for anybody on this computer, as before.
  Opening one in a headless VAF takes a process of the same account, because it changes that VAF
  for good and puts a window on its account's screen. The account comes from the kernel's table
  of connections on Linux and from the process that owns the socket elsewhere, by both addresses of
  the connection. It is judged first for every request, in every phase: a caller of another account
  never gets a thread or a place among those that wait. One worker thread shows or opens the window,
  and up to eight callers hear its outcome together; more are told at once that it is being opened.
  NAMED BOUNDARY: on Windows and macOS the account takes a look at the processes, which is slower
  than the kernel's table; how much a flood slows the answers there was not measured.
- **The display is tried in a process of its own first** (`desktop_window.why_no_window`). Qt ends
  the whole process when it cannot reach the display or misses a system library, and macOS does the
  same outside a desktop session; that must not happen to a VAF with work in flight. NAMED
  BOUNDARY: a VAF that was started without a display does not learn about one that appears
  later (a unit started at boot, before the login).
- **The main thread** of a headless VAF only waits, so it can run the window's loop, which has to
  own it. Icon and window come from the same function as in a normal `vaf tray`
  (`_run_icon_and_window`), and the X11 choice below was made when the process started.
- **The second start** (`service.join_running`) never imports `vaf/tray.py`: that module arranges
  for the end of a VAF (its exit and signal handlers stop the model server and the services). A
  start that loses the port to another one at the same moment takes those handlers back.
- **When the window fails**, VAF puts the icon away, records itself as headless and goes on. A
  second window in the same process is not tried: a second Qt loop opened a window that never loaded
  a page (measured with Qt 6.11). NAMED BOUNDARIES: when the X server goes away (a logout), either
  Qt notices first and VAF goes on, or GTK, which draws the icon, does and ends the process; a VAF
  with a window should be expected to end with its desktop session. An AppIndicator icon whose
  window failed can stay on the panel, without function, until VAF ends. And a VAF whose record
  was lost counts as headless although it opened a window later (its environment says so).
  A VAF started as a frozen macOS bundle, which no installer builds, is not recognised by its command
  line: a second start then says that the port is taken.

## Configuration

Settings are managed in `~/.vaf/config.json`:

| Setting | Default | Description |
| :--- | :--- | :--- |
| `server_idle_timeout` | `15` | Seconds to wait before unloading model |
| `persist_server` | `false` | If true, model stays loaded (same as checkbox) |
| `tray_autostart` | `false` | Auto-start tray app on OS login |
| `n_ctx` | `8192` | Context window size (tokens). **Hot-reloaded**: changing this in Settings auto-restarts the `llama-server`. |
| `gpu_layers` | `-1` | Number of layers offloaded to GPU (`-1` = all). **Hot-reloaded**: changing this in Settings auto-restarts the `llama-server`. |
| `llama_cache_ram` | `4096` | Prompt cache size in MB for the local llama-server. Set to `0` to disable caching; set to `-1` to use 40% of free system RAM (capped at 8192 MB). Takes effect after the next server start. |

### Hot-Reload Behavior

Certain settings trigger an automatic server restart when changed in the Web UI:

| Setting | Effect |
| :--- | :--- |
| `model`, `n_ctx`, `gpu_layers` | Stops and restarts `llama-server` with new values (local provider only). For `model` the running agents move to the new file as well, see [MODEL_AND_PROVIDER_SWITCHING.md](../llm/MODEL_AND_PROVIDER_SWITCHING.md). |
| `local_network_enabled`, `local_network_port`, `local_network_port_frontend` | Restarts the uvicorn backend (which serves the web interface too) with the new network binding, then sends the desktop window to the web interface's local address (8005 with TLS on, else 8001). |
| `provider`, any `api_key_*` | `on_config_changed` re-applies the backend to **every** agent in the process (`reload_all_api_backends`), forcing the reload for a key change because that leaves the provider equal. A provider change additionally marks config refresh (`requires_refresh`) and triggers backend `RELOAD_CONFIG`; a key-only change does neither, so it produces no UI signal. What the activity loop (not `on_config_changed`) handles is the local model's memory: unload on a cloud/API provider, (re)load on switch back to local. |

You can also toggle local network hosting and SSL from the CLI (no UI needed):

| Command | Effect |
| :--- | :--- |
| `vaf server on` | Enable local network + TLS/HTTPS entrypoint. Tray restarts the backend automatically. |
| `vaf server off` | Disable local network (back to 127.0.0.1) and SSL. Tray restarts with localhost-only binding. |
| `vaf server status` | Show whether hosting is enabled, SSL state, backend port, and the network URLs (e.g. https://192.168.x.x:8443) for other devices. |

This is implemented via the Config observer pattern: `Config.save()` detects changes to critical keys and notifies `on_config_changed()` in `tray.py`, which performs the restart in a background thread.

## Architecture

The system uses a shared `TrayContext` to manage state between the Uvicorn web server and the UI loop.

- **All platforms**: Uses `pystray` for the system tray icon (runs in a background thread via `icon.run_detached()`).
- **Desktop window**: `pywebview` (`vaf/harness/desktop_window.py`) creates a native WebView window that owns the main thread (`webview.start()` blocks). Closing the window hides it; Quit destroys it and exits. Login sessions and localStorage are **persisted** across restarts (`private_mode=False`, storage in `.vaf_webview/`).
- **Native download/print dialogs** (Qt backend): `_install_download_print_handlers()` wires the embedded QtWebEngine view so WebUI actions get native dialogs - `downloadRequested` opens a save dialog (file downloads and blob exports like Save-as-PDF), `printRequested`/`printRequestedByFrame` open a save-as-PDF dialog and render via `printToPdf()`. The frame variant matters: `window.print()` inside an iframe (Document Editor, research report print) prints the frame's content, not the app shell. pywebview's own download handler is not used - it calls the Qt5-only `download.setPath()`, which does not exist on PySide6/Qt6.
- **Thread model**:
  - Main thread → `webview.start()` (pywebview GUI loop)
  - Background threads → pystray tray icon, uvicorn backend (which serves the web interface: no Node.js process), agent loop
- **HTTP Backend**: The tray starts and unloads the local backend; health checks reuse an existing backend to avoid multiple processes.

### Linux system dependencies

The desktop window on Linux uses **Qt WebEngine (Chromium-based)** via **PySide6** (LGPLv3, installed automatically via `requirements.txt` on Linux; PySide6 bundles Qt WebEngine). `vaf/harness/desktop_window.py` sets `QT_API=pyside6`. This gives smooth, Chrome-like rendering with GPU acceleration.

System packages required:

```bash
# OpenSUSE
sudo zypper install typelib-1_0-AyatanaAppIndicator3-0_1 typelib-1_0-WebKit2-4_1 libwebkit2gtk-4_1-0

# Debian / Ubuntu
sudo apt install python3-gi gir1.2-webkit2-4.0 gir1.2-ayatanaappindicator3-0.1

# Fedora
sudo dnf install python3-gobject webkit2gtk4.0

# Arch
sudo pacman -S python-gobject webkit2gtk
```

VAF sets the following environment variables automatically on startup:
- `GDK_BACKEND=x11` - forces GTK (pystray) to use X11/XWayland
- `QT_QPA_PLATFORM=xcb` - forces Qt WebEngine to use X11/XWayland (avoids EGL/GLX conflict)
- `WEBKIT_DISABLE_DMABUF_RENDERER=1` - avoids GBM buffer errors under XWayland
- `__GL_THREADED_OPTIMIZATIONS=0` - NVIDIA hosts only: disables the proprietary
  driver's CPU-offload worker threads for this process. A live incident (2026-07-22)
  aborted the whole tray process from inside the NVIDIA GL library while presenting
  a frame during a window resize; the driver's extra GL threads are implicated in
  that abort class. GPU acceleration and vsync are unaffected. Exporting the
  variable yourself (any non-empty value) opts out.

The first two are set together by `force_x11()` in `vaf/harness/display_platform.py` and
**override** a Wayland session's own `QT_QPA_PLATFORM` (KDE/GNOME export it, so the earlier
`setdefault` never applied). They are skipped when XWayland is missing (no `DISPLAY`) or
when `VAF_ALLOW_WAYLAND=1` is set; the choice is logged as `display platform: ...`.
The NVIDIA workaround is applied by `nvidia_gl_workarounds()` from the same choke point,
so its decision appears in the same log line. See [LINUX.md](LINUX.md).

**GPU acceleration** is on (Chromium-based Qt WebEngine). The exact
`QTWEBENGINE_CHROMIUM_FLAGS` live in `vaf/harness/desktop_window.py` and are tuned to
avoid the in-process-GPU memory leak: vsync deliberately stays **on**
(`--disable-frame-rate-limit` / `--disable-gpu-vsync` are **not** set) and
`--enable-accelerated-2d-canvas` is avoided. See the Anti-Leak Notes below for the
rationale and the full flag list.

Without pywebview VAF falls back to browser-only mode (the tray icon still works); with pywebview
but no toolkit (PySide6 or GTK with WebKitGTK) it goes on headless and opens the browser.

## Platform Implementation Notes

When modifying the tray or adding platform-specific logic, observe these differences:

### Windows

| Aspect | Requirement |
|--------|-------------|
| **Icon display** | Do not set `icon.visible = True` before `icon.run()`. Use `icon.run(setup=lambda i: setattr(i, "visible", True))` so the icon is shown only after the event loop is ready. |
| **Icon size** | Taskbar expects 16×16 or 32×32; larger icons may render poorly or not appear. |
| **Subprocesses** | Use `getattr(subprocess, "CREATE_NO_WINDOW", 0)` for background processes (pythonw has no console). |
| **Open URL** | Prefer `os.startfile(url)`; fall back to `cmd /c start`. |
| **Singleton** | Do not use `SO_REUSEADDR` for the singleton socket; bind must fail if another instance runs. |

### macOS

| Aspect | Requirement |
|--------|-------------|
| **Tray library** | `pystray` (same as Windows/Linux). `rumps` was removed - it conflicts with pywebview for main-thread ownership. |
| **Initialization** | pystray runs detached; pywebview owns the main thread. This is exactly why the menu-bar icon fails when VAF is launched as an `.app` bundle - see *Menu-bar tray & bundle launch* below. |
| **Signals** | Handle `SIGTERM`, `SIGINT`, `SIGHUP` for clean shutdown (Dock Quit, Cmd+Q). |
| **Icon** | 44×44 recommended for Retina; macOS downscales as needed. |

#### Menu-bar tray & bundle launch (Spotlight / Dock)

**`pystray`'s menu-bar icon only appears reliably when VAF is launched from a
terminal - NOT when launched as an `.app` bundle** (Spotlight / Dock / `open`).
Symptom: bundle-launched VAF has a window but no tray icon, so there is no way to
quit it from the UI.

Root cause: on macOS the status item (`NSStatusItem`) must be created on the
**main thread**. Since commit `d4e8dbd` (which added the native desktop window)
pywebview owns the main thread, so pystray runs **detached** (background thread).
A detached status item still registers when the process is a plain terminal
child, but a **bundle**-launched process binds to the `.app`'s NSApplication
(pywebview's) and the detached icon never shows. Before `d4e8dbd`, VAF was
browser-only and pystray ran on the main thread via `icon.run()`, so the bundled
app worked - this is a regression introduced by the desktop window.

The fundamental constraint: **one Python process cannot give the macOS main
thread to BOTH the native window (pywebview) AND the menu-bar tray (pystray).**

**Fix in use - Terminal hand-off:** `VAF.app` does not run VAF directly. Its
launcher (generated by `scripts/create_app_shortcut.py`) hands the run off to
**Terminal** via `osascript` (`do script "cd <vaf> && ./run_vaf.sh tray"`),
minimises the Terminal window, and the `.app` exits. VAF then runs in the
working terminal context → menu-bar tray **+ native window + splash + working
Quit**, all via Spotlight. Notes:
- First launch shows a one-time macOS prompt: *"VAF" wants to control "Terminal"*
  (Automation) - the user must approve it once.
- The minimised Terminal window keeps VAF alive; closing it hard-kills VAF. The
  clean way to quit is the tray **Quit**.
- A self-update (Update now in the web UI, or `vaf update` in another terminal)
  stops this VAF and starts it again detached, window and menu-bar icon
  included. The dashboard in the minimised Terminal window ends with the old
  process: on quit the tray closes the dashboard that started it (its own
  parent, never a dashboard merely attached from elsewhere); reattach with
  `vaf top` or close that window. Quit keeps working from the tray. A dashboard can also
  outlive its service (measured: a day and a half after the service had exited);
  it then shows the service as not running, and the next start from the icon
  starts VAF instead of attaching to the dashboard.

**Alternative (built, not wired into the installer):** the native Swift menu-bar
app `scripts/macos/VAFTray` (+ `scripts/macos/build_app.sh`) owns the main thread
for a real `NSStatusBar` tray and runs VAF headless (`VAF_NATIVE_WRAPPER=1`).
Trade-off: it opens the Web UI in the **browser** - no pywebview window / splash.
`setup_mac.sh` currently calls `create_app_shortcut.py` (the Terminal hand-off),
not `build_app.sh`.

### Cross-platform

- **The instance record.** Once its singleton check passes, the running VAF
  records itself in `~/.vaf/instance.json` (pid, mode `tray` or `headless`,
  interpreter, working directory; `vaf/core/instance.py`) and removes the record
  on Quit. The mode changes when a headless VAF opens a window later, and back when
  that window fails. `vaf restart` and `vaf update` bring a VAF with a window back
  headless, and say so, when they run without a display (Linux, over SSH), where a
  VAF with a window would end at once. It complements the service pid file a launcher writes
  (`~/.vaf/service.pid`: `vaf start`, the tray dashboard, the updater's relaunch)
  and covers the launches that write none (the app shortcut, `run_vaf.sh`,
  `vaf tray --no-top`). `vaf stop`, `vaf status`, `vaf restart` and the
  self-updater address that process and start it again in the same mode. The
  identity rule (the singleton-port owner, else a process whose argv starts
  VAF with `tray` as its first argument) lives in `vaf/core/instance.py`
  (`is_tray_entry`) and serves the CLI's finder, the record check and the
  recognition of the dashboard that started a tray; it is the wide answer for
  "what to stop". Three shapes start VAF, and only interpreter options may stand
  between the interpreter and them: the package folder
  (`python <checkout>/vaf tray`, what every launcher runs), the console script
  `vaf` (also as the program itself), and `-m vaf.main` (a VAF started by an
  older version, or an older autostart entry).
  Both words elsewhere in a command line prove nothing: `pytest` in a
  checkout named VAF with `-k tray`, `vaf run -p tray`, a sub-agent whose task
  is `tray` or `python -c <code> vaf.main tray` is not VAF, and `vaf stop`
  leaves it alone. "Is VAF up?" has a strict one, `find_service()`: only the
  singleton port accepting a connection counts (a connect, since listing a
  port's owner needs root on macOS). A process is named only with evidence
  that it is the listener: its OWN sockets (readable without root on macOS
  too) include the port, and it runs a tray entry point.
  The record, a command line or a pid alone prove nothing; another program on
  the port is not VAF, and the terminal start then says the port is taken
  instead of starting. After spawning, the start reports "started" only once
  the child holds the port, and an error when the child exits instead. The terminal start and
  `vaf top` ask that one. The listener on that port (`command_listener` in
  `vaf/tray.py`) therefore sees connections that send nothing; a reset or a
  silent client costs it that one connection, never the thread. A start that finds
  the port held by something that is no VAF of this account says so and opens no
  browser, since the web interface's port may be theirs too.
- **Quit stops what this instance started, nothing else.** After llama-server and
  the agent's background commands are stopped by name, every
  process the tray still has as a direct child (the WhatsApp bridge, sub-agent and
  workflow children, MCP servers) is stopped with its tree and process group
  (`_stop_what_we_started` in `vaf/tray.py`, via `Platform.terminate_process_tree`),
  on every platform. The list is taken when quit begins, so the Docker stop that
  runs on in the background is not on it. The quit also cancels its own stack start
  first and waits for the Docker stop, bounded inside its 25 s force exit; the stop
  covers the per-user browser containers of its pool
  ([DOCKER_SERVICES.md](../setup/DOCKER_SERVICES.md), "How the quit stops it"). This replaced `pkill -f
  "python.*vaf.main"` and `pkill -f "node.*VAF"`, which matched by name: they also
  ended a `vaf run` chat in another terminal and any shell whose command mentioned
  `vaf.main`, and missed the WhatsApp bridge on installs without an upper-case
  "VAF" in the path. The Mac menu-bar app (`scripts/macos/VAFTray.swift`) is the
  exception so far: its quit still runs `pkill -9 -f "python.*vaf"` and
  `"node.*VAF"` before it stops VAF's own listeners on 8001 and 8005 by their
  command line (`isVafProcess`). Both patterns match the whole command line,
  unanchored, so on a Mac the quit can still end unrelated processes of the user:
  any whose command line holds `python` and later `vaf` (`ruby
  /tmp/python_notes.rb vaf` too), or `node` and later `VAF`.
- Prefer `vaf.core.platform.Platform` helpers for OS checks and paths (instead of direct `platform.system()` checks in new code).
- Tray callbacks accept `(icon, item)` (pystray convention) on all platforms.
- Desktop window API: `vaf.harness.desktop_window` - `why_no_window()`, `init()`, `start()`, `show()`, `hide()`, `navigate()`, `destroy()`.

## Rendering & Memory (Linux / Qt WebEngine) - Anti-Leak Notes

On Linux the desktop window is **Qt WebEngine (Chromium)** running with the **GPU in-process**.
In that configuration a continuously *repainting* UI animation leaks GPU tile/texture memory
into the **renderer** process - the JS heap stays tiny (~10 MB) while the OS RSS of
`QtWebEngineProcess` climbs unbounded. A May-2026 investigation traced RSS from ~0.9 GB to
**7 GB** to exactly these causes; the rules below keep it bounded (~1.5 GB, self-reclaiming):

- **Chromium flags** (`QTWEBENGINE_CHROMIUM_FLAGS` in `desktop_window.py`):
  - Do **not** add `--disable-frame-rate-limit` or `--disable-gpu-vsync`. Uncapping the
    framerate (especially on a large high-Hz display, e.g. 5120×1440 @ 240 Hz) makes the
    in-process GPU pile up tiles at ~40 MB/s. Keep vsync on + the default ~60 fps cap.
  - Do **not** add `--enable-accelerated-2d-canvas` (GPU-backs `<canvas>` buffers).
  - Keep `--aggressive-cache-discard`, `--renderer-process-limit=1`, `--disk-cache-size`,
    `--js-flags=--max-old-space-size=1024` are kept for RAM containment.
- **Frontend animation rule:** continuously-running (infinite) animations may animate
  **only `transform` / `opacity`** (compositor-only). Never continuously animate
  `border-radius`, `filter`/`blur`, `box-shadow`, `width`/`height`, or paint with a
  full-screen `<canvas>`. See `web/components/CustomCursor.tsx`, `web/app/globals.css`
  (avatar keyframes), and `docs/web-ui/AgentAvatar.md`.
- **Trade-off:** true high-refresh (120/240 Hz) is only reachable via the leaking
  framerate flag on this engine, so the app intentionally runs vsync-capped.
- **Re-diagnosing:** a disabled, opt-in memory logger lives in `desktop_window.py`.
  Uncomment the `_start_mem_logger()` call, restart, and read `logs/leak_diag_<date>.log`
  (columns: total / gpu / renderer / jsHeap / domNodes RSS over time).

## Host-Process Crash Notes (Linux / NVIDIA, 2026-07)

Two SIGABRT incidents killed the whole tray process (not the renderer child) on the
host-side compositing path with Qt 6.11.1 and NVIDIA driver 580.159.03:

- 2026-07-20: mutex abort during the WebEngine-to-QtQuick scene-graph sync
  (`RenderWidgetHostViewQtDelegateItem::updatePaintNode`); matches the open
  QTBUG-145962 / QTBUG-145574 family (the QTBUG-141739 deadlock fix is already
  contained in 6.11.1).
- 2026-07-22: abort raised inside the NVIDIA GL library during the GLX present
  (`QRhi::endFrame`) of a backing-store flush while the window was being resized.

The in-app crash recovery (`renderProcessTerminated`) cannot catch these: it only
covers the renderer child dying while the host survives. Mitigations shipped:

- `__GL_THREADED_OPTIMIZATIONS=0` on NVIDIA hosts (see the env list above).
- `scripts/tray_supervisor.sh`: the Linux shell launchers run the windowed tray
  under a bounded restart supervisor (restart only on abnormal exit; never on
  exit 0/130/143; at most 3 restarts per 10 minutes; waits for the singleton
  port to free). It invokes `vaf tray --no-top` deliberately: without that
  flag an interactive terminal would give it the dashboard wrapper to watch
  instead of the tray itself, and a host-process abort in the real tray - the
  very crash this supervisor exists for - would go unnoticed. Two launch paths
  run WITHOUT this supervision: a direct
  `python <checkout>/vaf tray` invocation, and the freedesktop login-autostart
  entry written by `Platform.set_tray_autostart` (its `Exec` line calls
  Python directly; an entry written by an older version keeps
  `-m vaf.main tray`, which still works, until the switch in Settings is turned
  off and on again; do the same after going back to a version older than the
  one that wrote the entry, which cannot start it). Only the shell launchers (`run_vaf.sh`,
  `start_vaf.sh`) and the installer's application desktop entry (which execs
  `run_vaf.sh`) go through the supervisor. A future fix is to point the
  autostart `Exec` at `run_vaf.sh` as well.

Watch items: a PySide6 release above 6.11.1 that closes the QTBUG family above, and
the NVIDIA driver branch beyond 580.x (do not roll back inside 580.x; no known-good
exists there).
