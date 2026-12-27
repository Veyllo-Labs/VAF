#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Measure how fast the chat's message box answers while somebody types.

The real page (a finished export, ``web/out``), a stub of the server behind it (a sign-in, one
long chat of synthetic text, the word suggestion, optional live frames) and a headless
Chromium. Nothing of an installed VAF is touched and no model is asked.

    (cd web && npm run build)
    venv/bin/python scripts/typing_latency_probe.py                      # the idle chat
    venv/bin/python scripts/typing_latency_probe.py --lengths 0,300,1500,5000
    venv/bin/python scripts/typing_latency_probe.py --rate 10 --seconds 30
    venv/bin/python scripts/typing_latency_probe.py --noise stats --noise-hz 12.5

Every run prints one JSON line. Two ways of typing:

* one key at a time (the default): the next key waits until the letter is on screen.
  ``ms_per_key`` is the time from one key to the next, ``latency_ms`` from the key press to the
  start of the frame that shows the letter, ``script_ms`` / ``layout_ms`` / ``task_ms`` the main thread's
  work for one key.
* at a fixed rate (``--rate``, keys a second), the way a person types: the next key does not
  wait. ``trail_ms`` is how far the letters on screen are behind the keys, over the run. It
  grows when a key costs more than the pause between two keys.

``latency_ms`` and ``trail_ms`` stop when the browser begins that frame, before it lays the page
out and paints it: a letter is on the glass later by that much. ``layout_ms`` and ``task_ms`` hold
that part of the work.

Do not run it beside anything heavy: it measures time.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import socket
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Tool cards in each of the last eight turns, the shape measured in a long agentic chat: the
# page draws the last eight turns, so these set what a render costs.
WINDOW_TOOLS = (7, 25, 141, 41, 70, 11, 8, 2)
SENTENCE = "Bitte pruefe das noch einmal genau"
WORDS = ("bericht ordner datei termin woche liste text punkt seite kunde projekt antwort frage "
         "ergebnis pruefung tabelle abschnitt plan notiz stand").split()
CHAT = "chat-long"

# older turns with three tools each, characters of a tool result, of an answer, pictures
FIXTURES = {
    "small": {"older": 0, "window": (3, 3), "tool": 700, "answer": 1500, "pictures": 0},
    "real": {"older": 25, "window": WINDOW_TOOLS, "tool": 700, "answer": 5000, "pictures": 0},
    "large": {"older": 100, "window": WINDOW_TOOLS, "tool": 7000, "answer": 9000, "pictures": 2},
}


def _prose(rng: random.Random, length: int) -> str:
    out, size = [], 0
    while size < length:
        word = rng.choice(WORDS)
        out.append(word)
        size += len(word) + 1
    return " ".join(out)[:length]


def _markdown(rng: random.Random, length: int) -> str:
    """An answer as agents write them: headings, lists, a table, links, code."""
    parts, size, n = [], 0, 0
    while size < length:
        n += 1
        part = (f"## Abschnitt {n}\n\n{_prose(rng, 220)} **{rng.choice(WORDS)}** "
                f"[{rng.choice(WORDS)}](https://example.com/{n}).\n\n"
                f"- {_prose(rng, 50)}\n- `{rng.choice(WORDS)}` {_prose(rng, 40)}\n\n"
                f"| Name | Stand |\n|---|---|\n| {rng.choice(WORDS)} | {n} |\n\n"
                f"```python\nprint('{rng.choice(WORDS)}')\n```\n\n")
        parts.append(part)
        size += len(part)
    return "".join(parts)[:length]


def _picture(rng: random.Random, side: int = 420) -> str:
    """A noise picture as a data address, the way a chat carries one (uncompressible, ~700 KB)."""
    import base64
    import struct
    import zlib
    raw = b"".join(b"\0" + rng.randbytes(side * 3) for _ in range(side))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 1)) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def fixture_messages(name: str = "real", seed: int = 622) -> list[dict]:
    """The chat as the server's ``history_update`` carries it: synthetic text only."""
    spec = FIXTURES[name]
    rng = random.Random(seed)
    tools_of_turn = [3] * spec["older"] + list(spec["window"])
    messages: list[dict] = []
    clock = 1_790_000_000_000

    def add(**fields) -> None:
        nonlocal clock
        clock += 1000
        messages.append({"timestamp": clock, **fields})

    for turn, tools in enumerate(tools_of_turn):
        add(role="user", content=f"Frage {turn + 1}: {_prose(rng, 120)}")
        if turn >= len(tools_of_turn) - spec["pictures"]:
            messages[-1]["images"] = [{"name": f"bild-{turn}.png", "url": _picture(rng)}]
        for step in range(tools):
            add(role="assistant", content=f"<think>{_prose(rng, 600)}</think>{_prose(rng, 60)}")
            add(role="tool", content=_prose(rng, spec["tool"]), toolId=f"t{turn}-{step}",
                toolName="host_bash", toolStatus="completed")
        add(role="assistant", content=_markdown(rng, spec["answer"]))
    return messages


class Stub:
    """The answers the page needs to draw a signed-in chat, and the frames of a busy one."""

    def __init__(self, out: Path, fixture: str, suggest_delay: float, theme: str) -> None:
        self.out = out
        self.messages = fixture_messages(fixture)
        self.suggest_delay = suggest_delay
        self.theme = theme
        self.suggestion = "stub"
        self.asks: list[str] = []
        self.sockets: list = []
        self.port = 0
        self.protocol = int(next(
            line.split("=")[1].split()[0]
            for line in (ROOT / "web/lib/wsProtocol.ts").read_text(encoding="utf-8").splitlines()
            if "WS_PROTOCOL_VERSION =" in line))

    async def send(self, frame: dict) -> None:
        text = json.dumps(frame)
        for ws in list(self.sockets):
            await ws.send_text(text)

    async def _api(self, request):
        from starlette.responses import JSONResponse
        path = request.path_params["path"]
        if path == "auth/me":
            return JSONResponse({"id": "u1", "username": "alice", "role": "user", "display_name": "Alice"})
        if path == "network/ws-config":
            return JSONResponse({"useWss": False, "port": self.port})
        return JSONResponse({}, status_code=404)

    async def _socket(self, ws):
        from starlette.websockets import WebSocketDisconnect
        await ws.accept()
        self.sockets.append(ws)
        late: set = set()

        async def suggest(text: str) -> None:
            await asyncio.sleep(self.suggest_delay)
            await ws.send_json({"type": "autosuggest_result", "text": text, "suggestion": self.suggestion})

        try:
            await ws.send_json({"type": "auth_state", "protocolVersion": self.protocol, "accountId": "u1"})
            while True:
                frame = json.loads(await ws.receive_text())
                kind = frame.get("type")
                if kind == "get_sessions":
                    await ws.send_json({"type": "session_list", "sessions": [
                        {"id": CHAT, "title": "Langer Chat", "messageCount": len(self.messages)}]})
                elif kind == "load_session":
                    await ws.send_json({"type": "history_update", "sessionId": CHAT, "isActive": False,
                                        "currentStatus": "idle", "chatWait": None, "live": False,
                                        "messages": self.messages})
                elif kind == "get_autosuggest":
                    self.asks.append(frame.get("text", ""))
                    task = asyncio.create_task(suggest(frame.get("text", "")))
                    late.add(task)
                    task.add_done_callback(late.discard)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            for task in late:
                task.cancel()
            if ws in self.sockets:
                self.sockets.remove(ws)

    async def start(self):
        import uvicorn
        from starlette.applications import Starlette
        from starlette.routing import Mount, Route, WebSocketRoute
        from starlette.staticfiles import StaticFiles
        app = Starlette(routes=[
            Route("/api/{path:path}", self._api, methods=["GET", "POST", "PUT", "DELETE"]),
            WebSocketRoute("/ws", self._socket),
            Mount("/", StaticFiles(directory=self.out, html=True)),
        ])
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        self.port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws_max_size=2 ** 26))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        while not server.started:
            await asyncio.sleep(0.05)
        return server, task

    async def noise(self, kind: str, hz: float) -> None:
        """What a busy agent sends while the person writes, `hz` frames a second."""
        n = 0
        text = ""
        rng = random.Random(1)
        if kind == "stream":
            # A specialist at work keeps the box open for writing while the answer streams.
            await self.send({"type": "subagent_update", "sessionId": CHAT, "agentName": "Coder Agent",
                             "status": "working", "presence": "working",
                             "steps": [{"id": "s1", "title": "Step", "status": "running"}]})
        while True:
            n += 1
            if kind == "stats":
                await self.send({"type": "stats", "sessionId": CHAT,
                                 "stats": {"used": 1000 + n, "total": 128000, "percent": 1.0, "api": True}})
            else:
                text += _prose(rng, 60) + ("\n\n" if n % 8 == 0 else " ")
                await self.send({"type": "agent_message_update", "sessionId": CHAT, "content": text})
            await asyncio.sleep(1 / hz)


# Runs in the page: for every key the time it was pressed, and the time of the first frame that
# was drawn after the letter stood in the box.
RECORDER = """
(() => {
  const keys = [];
  window.__typing = { keys, shown: 0 };
  let pressed = null;
  addEventListener('keydown', e => { if (e.target.tagName === 'TEXTAREA') pressed = e.timeStamp; }, true);
  addEventListener('input', e => {
    if (e.target.tagName !== 'TEXTAREA' || pressed === null) return;
    const row = { pressed, shown: null };
    keys.push(row);
    // The frame, not a message posted from it: while keys queue up, the browser serves them before
    // any posted message, and the letters would look seconds later than they were drawn.
    requestAnimationFrame(() => { row.shown = performance.now(); window.__typing.shown += 1; });
  }, true);
})();
"""


async def _metrics(cdp) -> dict[str, float]:
    got = await cdp.send("Performance.getMetrics")
    return {m["name"]: m["value"] for m in got["metrics"]}


def _key_params(char: str) -> list[dict]:
    """The key press of one character. Only a letter from a to z, a digit and the blank name a
    key every keyboard has; for any other the text is what counts."""
    base = {"key": char}
    if char == " ":
        base.update(code="Space", windowsVirtualKeyCode=32)
    elif char.isascii() and char.isalnum():
        base.update(code=f"Digit{char}" if char.isdigit() else f"Key{char.upper()}",
                    windowsVirtualKeyCode=ord(char.upper()))
    return [{"type": "keyDown", "text": char, "unmodifiedText": char, **base}, {"type": "keyUp", **base}]


def _spread(values: list[float]) -> dict[str, float] | None:
    if not values:  # one key has no gap to a next one
        return None
    ordered = sorted(values)
    return {"median": round(statistics.median(ordered), 1),
            "p95": round(ordered[min(len(ordered) - 1, math.ceil(len(ordered) * 0.95) - 1)], 1),
            "max": round(ordered[-1], 1)}


async def _fill(page, length: int) -> None:
    """`length` characters already in the box, set the way the browser sets typed text."""
    text = _prose(random.Random(9), length)
    if text:
        text = text[:-1] + " "
    await page.evaluate(
        """t => { const b = document.querySelector('textarea'); b.focus();
              Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(b, t);
              b.setSelectionRange(t.length, t.length);
              b.dispatchEvent(new Event('input', { bubbles: true })); }""", text)
    await page.wait_for_timeout(1500)
    if length:
        await page.keyboard.press("End")


async def type_one_by_one(page, cdp, text: str) -> dict:
    await page.evaluate("window.__typing.keys.length = 0; window.__typing.shown = 0")
    before = await _metrics(cdp)
    gaps, last = [], None
    loop = asyncio.get_running_loop()
    for n, char in enumerate(text):
        now = loop.time()
        if last is not None:
            gaps.append((now - last) * 1000)
        last = now
        for params in _key_params(char):
            await cdp.send("Input.dispatchKeyEvent", params)
        await page.wait_for_function("n => window.__typing.shown >= n", arg=n + 1, polling="raf")
    after = await _metrics(cdp)
    rows = await page.evaluate("window.__typing.keys")
    per_key = {f"{label}_ms": round((after[name] - before[name]) * 1000 / len(text), 1)
               for label, name in (("script", "ScriptDuration"), ("layout", "LayoutDuration"),
                                   ("style", "RecalcStyleDuration"), ("task", "TaskDuration"))}
    return {"keys": len(text), "ms_per_key": _spread(gaps),
            "latency_ms": _spread([r["shown"] - r["pressed"] for r in rows]), **per_key}


async def type_at_rate(page, cdp, rate: float, seconds: float) -> dict:
    """Keys on a clock. How long after its key each letter is on screen, second by second."""
    await page.evaluate("window.__typing.keys.length = 0; window.__typing.shown = 0")
    count = max(1, int(rate * seconds))
    text = (_prose(random.Random(3), count) + " " * count)[:count]
    loop = asyncio.get_running_loop()
    start = loop.time()
    pending = []
    for n, char in enumerate(text):
        await asyncio.sleep(max(0.0, start + n / rate - loop.time()))
        # Not awaited: a person does not wait for the letter either.
        pending += [asyncio.ensure_future(cdp.send("Input.dispatchKeyEvent", p)) for p in _key_params(char)]
    typed_for = loop.time() - start
    await asyncio.gather(*pending)
    await page.wait_for_function("n => window.__typing.shown >= n", arg=count, timeout=600_000)
    done_after = loop.time() - start
    rows = await page.evaluate("window.__typing.keys")
    trail = [r["shown"] - r["pressed"] for r in rows]
    step = max(1, int(rate * 5))
    return {"keys": count, "rate": rate, "typed_for_s": round(typed_for, 1),
            "caught_up_after_s": round(done_after - typed_for, 1), "trail_ms": _spread(trail),
            "trail_ms_per_5s": [round(statistics.median(trail[i:i + step])) for i in range(0, count, step)]}


async def run(args: argparse.Namespace) -> int:
    from playwright.async_api import async_playwright
    stub = Stub(args.out, args.fixture, args.suggest_delay, args.theme)
    server, serving = await stub.start()
    noise = None
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True, args=["--mute-audio"],
                                              executable_path=args.chromium)
            width, height = (int(v) for v in args.viewport.split("x"))
            context = await browser.new_context(viewport={"width": width, "height": height},
                                                color_scheme=args.theme)
            await context.add_init_script(
                f"try {{ localStorage.setItem('vaf_theme', '{args.theme}') }} catch {{}}")
            await context.add_init_script(RECORDER)
            page = await context.new_page()
            await page.goto(f"http://localhost:{stub.port}/", wait_until="load")
            await page.wait_for_selector("[data-msg-idx]", timeout=60_000)
            await page.wait_for_timeout(2500)
            cdp = await context.new_cdp_session(page)
            await cdp.send("Performance.enable")
            if args.throttle > 1:
                await cdp.send("Emulation.setCPUThrottlingRate", {"rate": args.throttle})
            nodes = await page.evaluate("document.querySelectorAll('*').length")
            if args.dump_composer:
                await dump_composer(page, args.dump_composer, stub, f"{args.viewport}-{args.theme}")
                return 0
            if args.noise:
                noise = asyncio.create_task(stub.noise(args.noise, args.noise_hz))
                await page.wait_for_timeout(1000)
            head = {"fixture": args.fixture, "messages": len(stub.messages),
                    "chat_mb": round(len(json.dumps(stub.messages)) / 1e6, 1), "dom_nodes": nodes,
                    "throttle": args.throttle, "noise": args.noise and f"{args.noise}@{args.noise_hz}",
                    "suggest_delay": args.suggest_delay}
            for length in args.lengths:
                for n in range(args.runs):
                    await _fill(page, length)
                    result = (await type_at_rate(page, cdp, args.rate, args.seconds) if args.rate
                              else await type_one_by_one(page, cdp, args.text))
                    print(json.dumps({**head, "length": length, "run": n + 1, **result}), flush=True)
            await browser.close()
    finally:
        if noise is not None:
            noise.cancel()
        server.should_exit = True
        await serving
    return 0


async def dump_composer(page, target: Path, stub: Stub, name: str) -> None:
    """The message box as markup and as pictures, to compare two versions of the page."""
    target.mkdir(parents=True, exist_ok=True)
    # The box's own words, not the live page around it: no caret, no motion.
    await page.add_style_tag(content="* { caret-color: transparent !important; animation: none !important; "
                                     "transition: none !important }")
    box = page.locator("form:has(textarea)")

    async def shoot(state: str) -> None:
        await page.wait_for_timeout(700)
        (target / f"{name}-{state}.html").write_bytes(
            (await box.evaluate("e => e.outerHTML")).encode("utf-8"))
        await page.screenshot(path=str(target / f"{name}-{state}.png"))

    await page.locator("textarea").click()
    await shoot("empty")
    stub.suggestion = ""
    await page.keyboard.type("Hallo")
    await shoot("hallo")
    stub.suggestion = "stub"
    await page.keyboard.type(" du")
    await shoot("suggestion")
    await _fill(page, 0)
    await page.keyboard.type("/")
    await shoot("commands")
    await _fill(page, 1200)
    await shoot("long")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--out", type=Path, default=ROOT / "web" / "out", help="the exported web interface")
    parser.add_argument("--fixture", choices=sorted(FIXTURES), default="real")
    parser.add_argument("--lengths", type=lambda v: [int(x) for x in v.split(",")], default=[0],
                        help="characters already in the box, comma separated")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--text", default=SENTENCE.lower())
    parser.add_argument("--rate", type=float, default=0, help="keys a second, on a clock")
    parser.add_argument("--seconds", type=float, default=30)
    parser.add_argument("--throttle", type=float, default=1, help="slow the browser's processor down")
    parser.add_argument("--noise", choices=("stats", "stream"))
    parser.add_argument("--noise-hz", type=float, default=12.5)
    parser.add_argument("--suggest-delay", type=float, default=0.002)
    parser.add_argument("--chromium", help="path of the browser, when Playwright's own is not installed")
    parser.add_argument("--viewport", default="1440x900")
    parser.add_argument("--theme", choices=("light", "dark"), default="light")
    parser.add_argument("--dump-composer", type=Path, help="write the box's markup and pictures here, then stop")
    args = parser.parse_args(argv)
    if not args.text or args.rate < 0 or args.seconds <= 0 or args.runs < 1:
        parser.error("--text needs a character, --seconds and --runs a number above 0, --rate no negative one")
    if not (args.out / "index.html").is_file():
        print(f"No exported web interface in {args.out}. Build it: (cd web && npm run build)", file=sys.stderr)
        return 2
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
