# Desktop Startup Splash (Loading Screen)

When the VAF desktop app launches, the native window opens on a small,
self-contained **splash / loading screen** - a sleeping agent on a screen that
powers up, and only switches to the real Web UI once the backend answers. The
backend serves the web interface itself, so the same splash also stands in for
every page while VAF builds its own web interface (a fresh checkout, the first
start after an update).

## The problem it fixed (the `:3000` flash edge case)

The window used to be created pointing at a hardcoded startup URL,
`http://127.0.0.1:3000`, while a Next.js server process booted in a background
thread and picked the first *free* port from 3000 on. Until that server was
ready the window showed whatever answered on `:3000`. Concrete repro: with
another dev server running on `:3000`, launching VAF made the window flash that
site's landing page before snapping to VAF's frontend on `:3001`.

There is no such process or port any more: the backend serves the pages on its
own port (`http://127.0.0.1:8001`, or the internal plain channel
`http://127.0.0.1:8005` while TLS is on; `frontend_port()` in
`vaf/network/binding.py`). The splash still matters, because the backend takes a
moment to start and the window must never show anything but VAF.

## Why a splash (UX rationale)

- **Startup is not instant**, especially first run (dependency install +
  production build + optional model download). A blank window, a white flash, or
  a stray foreign page all read as "the app is broken."
- A branded loading screen communicates **"VAF is starting"** and keeps the
  first impression on-brand (the agent, not a random page).
- The window shows local, self-owned content until the backend answers, so no
  other process can leak into VAF's window during boot.
- The splash covers the **backend** boot only. On a fresh machine the
  **database** may still be starting after the UI appears - the login page then
  shows "Starting the database..." and switches to the first-run setup wizard on
  its own once PostgreSQL is ready.

## How it works

1. On startup, `vaf/tray.py` reads `vaf/media/splash.html` and passes it to the
   window as an HTML string:
   ```python
   _splash_html = (Path(__file__).parent / "media" / "splash.html").read_text("utf-8")
   _dw.init(_startup_url, title="VAF", html=_splash_html)
   ```
2. `desktop_window.init()` gained an optional `html` parameter. When present it
   creates the window with pywebview's `html=` instead of a `url=`, so the
   splash renders **immediately, with no server**:
   ```python
   if html is not None:
       _window = _wv.create_window(title, html=html, **_create_kwargs)
   else:
       _window = _wv.create_window(title, url, **_create_kwargs)
   ```
3. A thread (`_open_window_when_served` in `vaf/tray.py`) waits until the
   backend answers `GET /api/version` on the web interface's local address, then
   calls `desktop_window.navigate("http://127.0.0.1:<8001 or 8005>")` and the
   window swaps from the splash to the live Web UI. A network settings restart
   does the same after the backend is back, because switching TLS moves the
   address between 8001 and 8005.
4. While VAF's own web interface is being built (`web/out` missing), the backend
   answers every page with this same file, status 503, plus
   `<meta http-equiv="refresh" content="5">`, so the window and every browser
   reload on their own until the build is done (`vaf/harness/ui_bundle.py`).

There is **no artificial minimum display time** - the splash is visible exactly
as long as boot takes. On a warm start that can be a fraction of a second; on a
first run it stays up for the whole build/download. (Adding a forced minimum was
considered and rejected: it would delay the app for no functional reason.)

## The animation

The splash reuses VAF's own agent identity (dark rounded square = body, white
dot = eye) in a **sleeping** pose, so the loading screen is "the agent taking a
nap while it wakes up":

- Screen **powers on**: black → light (`bgOn`), the agent blooms in (`stageIn`).
- The agent **sleeps**: gentle breathing (`bodyNap`) with the eye held shut as a
  thin slit (`eyeSleep`) - adapted from the canonical `nap` scene in
  `animations/agent_avatar/agent-all-animations.html`, except the eye does **not
  reopen** each cycle (the file's `eyeNap` blinks back to fully open; a loading
  screen should stay asleep).
- Rising **`z z z`** (`awayZzz`, three staggered sizes), taken 1:1 from the same
  nap scene.
- A `prefers-reduced-motion` fallback renders the lit screen + closed-eye agent
  statically, with no motion and no `z`'s.

The agent (body + eye) is built as **siblings** (not eye-nested-in-body) exactly
like the source scene, so the eye keeps its own transform origin and stays
centred instead of being dragged by the body's breathing transform.

## Files

| File | Change |
|---|---|
| `vaf/media/splash.html` | **new** - self-contained splash (inline CSS only, no external assets, no JS) |
| `vaf/harness/desktop_window.py` | `init()` gains an optional `html` param; `create_window` uses `html=` when provided |
| `vaf/tray.py` | loads `splash.html` and passes it to `init(..., html=...)` on startup |
| `vaf/harness/ui_bundle.py` | answers every page with `splash.html` (503, reload every 5 s) while `web/out` is built |

## Constraints / notes

- **The splash must stay fully self-contained.** pywebview's `html=` has no base
  URL, so relative asset references (`/logo.png`, external fonts, …) will not
  resolve. Keep everything inline: pure CSS / shape-based art, no `<img src>`,
  no external `<link>`/`<script>`.
- The window's exposed native bridges (`save_file_as`, etc.) persist across the
  splash → web interface navigation, since they are bound to the window, not the page.

## Future ideas

- Rotating status text ("Waking the agent…", "Loading model…") if a longer,
  more informative boot screen is wanted - would require reading boot state into
  the splash (currently intentionally text-free per design).
- Reuse the same splash HTML on the network-restart navigation for consistency.
