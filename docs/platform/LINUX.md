# VAF on Linux

This document explains how VAF **runs** on Linux - the runtime stack and the
platform-specific behavior and fixes that are unique to it. For step-by-step
installation, see [LINUX_SETUP.md](../setup/LINUX_SETUP.md); this page does not
duplicate the install steps.

## Runtime stack on Linux

- **Python.** VAF runs from a project-local virtualenv at `venv/`, launched as
  `venv/bin/python <checkout>/vaf` ([SANDBOXING.md](../security/SANDBOXING.md#the-folder-vaf-is-started-in)).
  The installer requires Python 3.10-3.13 (the
  CI-tested range; newer interpreters are rejected because brand-new releases
  lack prebuilt wheels for key packages) and provisions one via
  [uv](https://docs.astral.sh/uv/) when the system Python is missing or outside
  that range (no system Python needed). It also passes over an in-range Python
  whose `tarfile` has no data filter (3.10 before 3.10.12, 3.11 before 3.11.4;
  Debian 12 and Raspberry Pi OS bookworm ship 3.11.2), because VAF unpacks the
  local engine and Piper only through that filter, and provisions Python 3.12 via
  uv instead; an existing `venv/` built on such a Python is recreated. `PyGObject` stays below 3.52 in the venv because 3.52+
  needs `girepository-2.0`, which older distros (e.g. Ubuntu 24.04) do not ship. It has no wheel
  for Linux: `scripts/install_lock.py --set tray` builds it and pycairo from the sources
  `requirements-tray.lock` names, with build tools from the same lock, every file checked against
  its checksum. `vaf update` leaves it as it is.
- **Desktop window / web-view backend.** The native window is **pywebview on the
  Qt / QtWebEngine (Chromium) backend** - it is a Qt window, **not** GTK.
  `requirements.txt` pins `PySide6>=6.7.0` and `qtpy>=2.0.0` for
  `sys_platform == "linux"` (see also the `desktop` extra in
  [pyproject.toml](../../pyproject.toml)). PySide6 (LGPLv3) is chosen over PyQt6 (GPLv3) so
  the Qt binding stays dynamically linked / user-replaceable;
  `vaf/harness/desktop_window.py` sets `QT_API=pyside6` so both VAF and pywebview's
  Qt backend select PySide6. PySide6 bundles Qt WebEngine, so no separate
  Chromium is required.
- **System tray.** The tray icon uses `pystray` (same library as Windows/macOS),
  which draws through GTK/AppIndicator on Linux. `pystray` runs detached in a
  background thread while pywebview owns the main thread. The tray needs the
  AppIndicator + WebKitGTK typelibs (installed by the installer); if they are
  missing the tray icon may not appear, but the Qt app window is unaffected. See
  [SYSTEM_TRAY.md](./SYSTEM_TRAY.md). A server install (`./install.sh --server`)
  installs neither the tray nor the window packages: its service runs headless
  (`VAF_NATIVE_WRAPPER=1`), see
  [SERVER_MODE.md](../setup/SERVER_MODE.md#what-a-server-install-leaves-out).
- **Docker services.** The database (PostgreSQL/pgvector), cache, STT,
  document engine, TTS and browser containers run from `docker-compose.memory.yml`
  (STT and TTS only on the Full installation profile). VAF starts them itself when a lane
  that needs them starts (`vaf/core/service_stack.py`: the tray, `vaf start`, the terminal
  app and `vaf run`), never for a plain command such as `vaf --version` or `vaf stop`. Code runs in sandbox environments VAF starts itself, one per person, outside compose ([SANDBOXING.md](../security/SANDBOXING.md#sandbox-environments)). See
  [DOCKER_SERVICES.md](../setup/DOCKER_SERVICES.md).
- **Launcher / entry point.** [run_vaf.sh](../../run_vaf.sh) activates `venv/`
  and `exec`s `venv/bin/python <checkout>/vaf tray` (or
  passes through any `vaf` subcommand). The installer also creates a freedesktop
  launcher at `~/.local/share/applications/vaf.desktop` (Exec = `run_vaf.sh`,
  `Terminal=false`) and a `vaf` shell alias.

## Installing & launching

Install via [install.sh](../../install.sh) (details in
[LINUX_SETUP.md](../setup/LINUX_SETUP.md) and the general
[INSTALLATION_GUIDE.md](../setup/INSTALLATION_GUIDE.md)). Once installed you can
launch VAF three ways: type `vaf` in a terminal (the alias added to your shell
rc), run `./run_vaf.sh` directly, or start it from your application menu / desktop
via the generated **VAF** launcher. Any of these starts the tray plus the native
Qt desktop window; a bare `vaf` / `run_vaf.sh` with no arguments defaults to the
`tray` subcommand. Individual CLI subcommands work too, e.g. `vaf run` (a chat in
the terminal, with the running VAF or, when none runs or it cannot be reached, with an
agent of its own) or `vaf server on`.

## Platform-specific behavior & fixes

- **Qt window forced onto X11/XWayland.** Both `vaf/tray.py` and
  `vaf/harness/desktop_window.py` call `vaf/harness/display_platform.py` `force_x11()`,
  which sets `GDK_BACKEND=x11` (GTK/pystray) and `QT_QPA_PLATFORM=xcb` (Qt
  WebEngine) - always as a PAIR, since a mismatch is itself a GLX/EGL conflict.
  Native Wayland causes GTK protocol errors and an EGL/GLX conflict that makes
  `QWebEngineProfile` `qFatal()` on startup; with the GPU in-process it can also
  deadlock Chromium's compositor against the Qt scene graph (SIGABRT, incident
  2026-07-20).
  - It **overrides** a value the session exported. This is deliberate: KDE and
    GNOME Wayland sessions export `QT_QPA_PLATFORM=wayland`, and the earlier
    `os.environ.setdefault()` therefore did nothing on exactly the systems the
    guard protects.
  - It stands down when **XWayland is not actually reachable** - no `DISPLAY`, or a
    `DISPLAY` whose local X socket (`/tmp/.X11-unix/X<n>`) does not exist (a stale
    value, a partially imported service environment). Qt's xcb plugin `qFatal()`s on
    a failed X connection, so forcing it there would turn a session that at least
    started into one with no window at all.
  - An **explicit non-Wayland** `QT_QPA_PLATFORM`/`GDK_BACKEND` (`offscreen`,
    `minimal`, `eglfs`, `vnc`, `broadway`) is always honored: a headless or CI run
    opted out deliberately, and a session-type hint must not beat an explicit request.
  - Wayland is detected from `QT_QPA_PLATFORM`/`GDK_BACKEND`, `XDG_SESSION_TYPE` or
    `WAYLAND_DISPLAY` (the last one covers compositors started by hand from a TTY).
  - Opt out with **`VAF_ALLOW_WAYLAND=1`** to keep the session's display server
    (native Wayland is fine on some GPUs). The decision is written to the tray
    startup log as `display platform: ...`.
- **`WEBKIT_DISABLE_DMABUF_RENDERER=1`.** Set on Linux to avoid GBM buffer errors
  under XWayland with many GPU drivers, while keeping compositing on.
- **`GI_TYPELIB_PATH` injected.** The system typelib path
  (`/usr/lib64/girepository-1.0:/usr/lib/girepository-1.0`) is prepended so the
  venv's PyGObject can find the AppIndicator/WebKitGTK typelibs used by the tray.
- **In-process-GPU anti-leak rules.** QtWebEngine runs the GPU in-process, so a
  continuously *repainting* UI animation leaks tile/texture RAM into the renderer
  process (RSS once climbed to ~7 GB). `desktop_window.py` therefore keeps vsync
  on (no `--disable-frame-rate-limit` / `--disable-gpu-vsync`), avoids
  `--enable-accelerated-2d-canvas`, and sets `--aggressive-cache-discard`,
  `--renderer-process-limit=1`, `--disk-cache-size` and a V8 heap cap; the
  frontend animates only `transform`/`opacity`. Full detail in the Anti-Leak
  Notes of [SYSTEM_TRAY.md](./SYSTEM_TRAY.md).
- **Renderer crash auto-recovery.** If the QtWebEngine render process dies,
  `renderProcessTerminated` fires and the window reloads to respawn the renderer
  (with a crash-loop guard), instead of leaving a blank window.
- **Host-process crash supervision.** `renderProcessTerminated` only covers the
  renderer child; an abort in the host process itself (e.g. a GPU-driver
  assertion during a resize, live incident 2026-07-22) kills the whole tray.
  The shell launchers (`run_vaf.sh`, `start_vaf.sh`) therefore run the windowed
  tray under `scripts/tray_supervisor.sh`: restart only on abnormal exit (never
  on exit 0/130/143), at most 3 restarts per 10 minutes, waiting for the
  singleton port to free first. The supervisor passes `--no-top` so it watches
  the tray itself rather than the terminal dashboard wrapper that `vaf tray`
  otherwise starts (see [SYSTEM_TRAY.md](./SYSTEM_TRAY.md)). On NVIDIA hosts the driver's threaded
  optimizations are additionally disabled for the process
  (`__GL_THREADED_OPTIMIZATIONS=0`, opt-out by exporting the variable; applied
  via `nvidia_gl_workarounds()` in `vaf/harness/display_platform.py` and logged in
  the `display platform: ...` line). Details in the Host-Process Crash Notes of
  [SYSTEM_TRAY.md](./SYSTEM_TRAY.md).
- **Native Save/Print dialogs parented to the window.** On X11 a parentless
  `QFileDialog` can open *behind* the webview (looks like "nothing happens"), so
  VAF wires Qt6-correct `downloadRequested` / print handlers parented to the main
  window (`desktop_window.py`).
- **Startup splash.** The window opens on a self-contained splash screen and only
  switches to the Web UI once the backend answers `GET /api/version`. See
  [STARTUP_SPLASH.md](./STARTUP_SPLASH.md).
- **Autostart is freedesktop-native.** Tray login-autostart writes
  `~/.config/autostart/vaf-tray.desktop` (`Platform.set_tray_autostart`). Note
  that this entry execs the Python module directly and is NOT covered by the
  crash supervisor above; the installer's application desktop entry
  (`Exec=run_vaf.sh`) is. Server
  mode instead installs a systemd **user** service (`systemctl --user enable vaf`)
  with `loginctl enable-linger` so it starts at boot without a login session.

### Sub-agent terminal windows

In CLI mode a sub-agent or workflow gets its own terminal window. The emulator is probed in
order (`gnome-terminal`, `xterm`, `konsole`, `x-terminal-emulator`) and runs the child itself,
with **no shell in front of it or after it**.

The child, not the shell, decides what happens to the window (`vaf/cli/autoclose.py`):
a successful run shows a short countdown and closes it, a failed run and `--no-auto-close`
hold it open until you press Enter, and a piped WebUI child exits immediately because there
is no window to hold. The child is Python, so all three platforms behave the same. This
replaced an appended `; exec bash`, which re-execed an interactive shell over the finished
child so the window could never close: the countdown printed "Terminal closing." and the
window stayed on a prompt (live incident 2026-07-20). Emulator hold flags were not used
instead, because support varies between them and versions, and `x-terminal-emulator` is a
Debian alternatives symlink to an unknown emulator.

Per-spawn values (`VAF_SESSION_ID`, `VAF_TASK_ID`, `VAF_AGENT_TYPE`) are embedded into the
command as `env K=V ... <program>` rather than passed via `Popen(env=...)`, because
`gnome-terminal` is a thin D-Bus client of a long-lived `gnome-terminal-server` and whether
the client's environment reaches the new window is version dependent. When the path of the Python
interpreter contains a `=`, which `env` would read as one more value, `nice -n 0` stands between the
two; it starts the program unchanged.

Whether a spawn opens a window at all is decided per spawn: an explicit `VAF_SPAWN_MODE` in
the spawn's own environment wins, otherwise `VAF_WEBUI_ACTIVE`. That flag means "this process
serves a web UI" and is set once when the server starts. It used to be set on WebSocket
connect and cleared when the last browser disconnected, so a transient socket drop silently
changed spawn behaviour process-wide and a host terminal window appeared for a sub-agent that
had been launched from the browser.

## Known limitations / gotchas

- **Wayland is not used directly.** VAF runs the Qt window and tray through
  XWayland (`QT_QPA_PLATFORM=xcb`) for stability, overriding a Wayland session's own
  setting. Two exceptions: with `VAF_ALLOW_WAYLAND=1` the session's choice is kept,
  and on a Wayland session **without XWayland** (no `DISPLAY`) VAF leaves the
  display server alone rather than forcing a platform with no X server behind it.
- **Tray icon depends on typelibs.** Without the AppIndicator + WebKitGTK
  GObject-introspection typelibs (or if `PyGObject` failed to build), the tray
  icon may be missing. The app window and Web UI still work; open the UI from the
  menu launcher or `http://localhost:8001`.
- **High-refresh displays are capped.** True 120/240 Hz rendering is only
  reachable via the framerate flag that leaks on this engine, so the window
  intentionally runs vsync-capped (~60 fps).
- **Wayland-native screen capture / some GPU drivers.** Because rendering goes via
  XWayland, behavior can vary by GPU driver; the DMA-buf renderer is disabled to
  work around the most common buffer errors.
- **Optional system tools.** `tesseract-ocr` (+ `tesseract-ocr-deu`) is the free
  local OCR engine for scanned PDFs; `install.sh` installs it on every supported
  distro. Without it, `ocr_engine=auto` falls back to the configured vision model
  (one model call per page), and if neither can run the app names both remedies
  instead of degrading silently. Poppler is NOT needed any more - page images
  come from the PDF's embedded streams or a `pypdfium2` render (a pip wheel).
  `ffmpeg` and `portaudio` support the speech features.
- **The containers can lose the internet behind Docker's back.** Docker switches
  `net.ipv4.ip_forward` on at daemon start; a firewalld reload or a system update
  that re-applies `/etc/sysctl.d` switches it off again (openSUSE's `70-yast.conf`
  carries `net.ipv4.ip_forward = 0`). Every container then runs and none can reach
  the internet; the browser is the first to show it. `vaf repair` (or the Repair
  button) switches it back on, asking for the password once, and writes
  `/etc/sysctl.d/99-vaf-docker-ip-forward.conf` so it stays on. See the
  troubleshooting section in [DOCKER_SERVICES.md](../setup/DOCKER_SERVICES.md).

## See also

- [LINUX_SETUP.md](../setup/LINUX_SETUP.md) - Linux install & usage guide
- [INSTALLATION_GUIDE.md](../setup/INSTALLATION_GUIDE.md) - cross-platform install overview
- [DOCKER_SERVICES.md](../setup/DOCKER_SERVICES.md) - the container stack VAF depends on
- [SYSTEM_TRAY.md](./SYSTEM_TRAY.md) - tray + desktop window + Qt anti-leak notes
- [STARTUP_SPLASH.md](./STARTUP_SPLASH.md) - the desktop startup splash
- [run_vaf.sh](../../run_vaf.sh) - the venv launcher
- [install.sh](../../install.sh) - the Linux/macOS installer
