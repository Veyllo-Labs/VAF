# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""render_check - one rendered look at a page, for the build-run-inspect-fix loop.

The thin tool face over vaf.core.browser_render.render_page(). Two callers,
one class: the main agent gets it through tool auto-discovery (default
constructor), the coder registers RenderCheckTool(base_dir=...) in its
local_tools so relative file targets resolve against the project being built.

What the caller gets back is deliberately a DEVELOPER's report, not prose:
final URL and title, page errors, console output, failed network requests,
requests to other hosts, and the rendered text - the things that answer "did
my page actually work". Requests to other hosts are a report, never a failure:
a task may ask for a CDN library or an embed, and the main agent renders
public sites that always load from other servers. Every address in the report
passes through the shared credential scrubber, and the report is fitted to the
coder's history cut, the long lists giving up lines before the rendered text.
The screenshot lands in the chat session's workspace (when there is one), so
a vision-capable setup can inspect it with analyze_image; without a session
or without vision the text report already carries the loop. That degradation
is the design, not a fallback: the tool must be useful with nothing but text.
"""

from __future__ import annotations

import base64
import os
import re
from typing import Optional

from vaf.core.arg_preview import TRUNCATION_MARK, neutralize, redact
from vaf.core.browser_render import REMOTE_REQUESTS_MAX
from vaf.tools.base import BaseTool

# The coder keeps the first 8000 characters of a render_check result in its task history
# (coder.py, _result_char_limit): a longer report loses its end there, which is the
# rendered text. The report is fitted to that size here instead, so nothing is cut blind.
_REPORT_MAX = 8000
_TEXT_CUT = "\n[... rendered text cut to fit the report ...]"
_HEAD_CUT = "\n[... report cut to fit ...]"
# The head's fixed fields, so no single one can take the budget: a target is the caller's
# input and is never cut in the answer itself, only in this line.
_URL_LINE_MAX = 2048
_TITLE_MAX = 300
# Beyond arg_preview.HIDDEN_CHARS (shared with the approval preview, so not widened for
# a report): the Unicode line and paragraph separators, which splitlines() and some
# renderers break on, the Mongolian vowel separator, and the invisible tag characters.
_ALSO_MARKED = frozenset({0x2028, 0x2029, 0x180E, *range(0xE0000, 0xE0080)})
# One entry of the four lists (page errors, failed requests, requests to other hosts,
# console), after marking: the probe's own raw cap, so marking (up to 9 characters per
# character) never makes an entry longer than an unmarked one may be. _ENTRY_TIGHT is the
# second tier, taken only when the head at the list floors fits neither beside the text
# nor beside its cut: with it the worst head measures about 6100 characters against a
# room of about 7950.
_ENTRY_MAX = 500
_ENTRY_TIGHT = 200
# The start of a [U+XXXX] mark left open at the end of a cut line (a mark is at most nine
# characters, so only the last eight of the kept part are searched).
_OPEN_MARK = re.compile(r"\[(?:U(?:\+[0-9A-F]{0,5})?)?\Z")


def _one_line(s: str) -> str:
    """Every entry of the report is one printable line: a newline, a control character,
    a line separator or a direction override in text the page controls would let it
    start or forge a line of its own. Each is shown as a [U+XXXX] mark, like neutralize
    shows its own. The phrase "Page errors: none" may still stand inside an entry; the
    green check (report_has_no_page_errors) reads only the report's own line."""
    s = neutralize(s)[0]
    return "".join(f"[U+{ord(c):04X}]" if (ord(c) < 0x20 or 0x7F <= ord(c) <= 0x9F
                                          or ord(c) in _ALSO_MARKED) else c for c in s)


def report_has_no_page_errors(report: str) -> bool:
    """True when a render_check report says the page threw nothing: the report opens with
    `Rendered:` and its FIRST line starting with `Page errors` is exactly
    `Page errors: none`. No such line, a failure answer (`render_check failed:`,
    `Browser busy:`) or anything else is False.

    The first such line is the report's own. The lines above it start with fixed labels
    (`Rendered: `, the rewrite note, `Title: `, an empty line), and every entry above the
    rendered text is one line (_one_line), so a page cannot start a line of its own there.
    The head cut never reaches it either: with every field at its cap that line ends near
    character 2500, and the last-resort cut keeps about 7900. So the phrase in the title,
    the address, an entry or the rendered text (which closes the report with its line
    breaks intact) never counts.

    Named boundary: this reads text, as BaseTool.failure_openers does. Only one loop has
    a verify-before-done gate (the coder's); when a second one needs this verdict, it
    becomes a BaseTool declaration beside failure_openers instead of a text reader."""
    if not isinstance(report, str) or not report.startswith("Rendered:"):
        return False
    for line in report.split("\n"):
        if line.startswith("Page errors"):
            return line == "Page errors: none"
    return False


class RenderCheckTool(BaseTool):
    """Render a URL or workspace file in the sandbox browser and report on it."""

    identity_kwargs = ("user_scope_id", "user_role")
    name = "render_check"
    category = "web"
    permission_level = "write"
    side_effect_class = "reversible"
    # Same stance as browser_agent: the probe drives the sandbox browser and
    # can reach host services through host.docker.internal - not a surface to
    # hand to remote messenger channels.
    channel_restrictions = ("channel",)
    # What a confirmation card in the Veyllo App shows whole in its top block: the
    # target's tail is its meaning (agent_origin.card_lines).
    agent_request_confirm_whole_args = ("target",)

    description = (
        "Open a URL or an HTML file from the project workspace in the sandbox browser, "
        "wait for it to load, and report what a developer checks first: page errors, "
        "console output, failed network requests (HTTP >= 400), requests to other hosts, "
        "the final URL/title, and "
        "the rendered text. A screenshot is saved into the chat workspace (inspect it "
        "with analyze_image when layout matters). Use it after writing or changing a web "
        "page to verify it actually renders - it is a single-look probe, NOT a browser "
        "agent: no clicking, no forms; for multi-step flows use browser_agent. "
        "localhost URLs are reachable only if the dev server listens on 0.0.0.0 "
        "(e.g. `next dev -H 0.0.0.0`, `python -m http.server --bind 0.0.0.0`); a server "
        "bound to 127.0.0.1 is invisible to the sandbox browser. Never start a server on "
        "0.0.0.0 when it passes requests on to VAF: whoever reaches it would be VAF's owner "
        "without signing in."
    )

    input_examples = [
        {"target": "index.html"},
        {"target": "http://localhost:3000/"},
        {"target": "https://example.com/", "wait_ms": 3000},
    ]

    parameters = {
        "type": "object",
        "properties": {
            "target": {
                "type": "string",
                "description": (
                    "What to render: an http(s) URL, or a path to an existing file in "
                    "the project workspace (relative paths allowed)."
                ),
            },
            "wait_ms": {
                "type": "integer",
                "description": (
                    "Extra settle time after the load event, for pages that render "
                    "client-side. Default 1500, max 10000."
                ),
                "default": 1500,
            },
        },
        "required": ["target"],
    }

    def __init__(self, base_dir: Optional[str] = None, environment=None, owner_scope=None):
        # The coder passes its project directory so `index.html` means the file
        # it just wrote; the main agent's default constructor leaves targets to
        # resolve as the caller typed them (absolute, or URL).
        self.base_dir = base_dir
        # A coder run bound to a project environment renders INSIDE it: its dev server
        # lives on the environment's network, which the sandbox browser never joins.
        self.environment = environment
        self.owner_scope = owner_scope

    def run(self, **kwargs) -> str:
        from vaf.core.browser_render import render_page

        target = (kwargs.get("target") or "").strip()
        if not target:
            return "Error: target parameter is required (URL or workspace file path)."
        try:
            wait_ms = min(10000, max(0, int(kwargs.get("wait_ms") or 1500)))
        except Exception:
            wait_ms = 1500

        if self.environment is not None:
            return self._render_in_environment(target, wait_ms)

        if not target.lower().startswith(("http://", "https://")):
            if self.base_dir and not os.path.isabs(os.path.expanduser(target)):
                target = os.path.join(self.base_dir, target)
            # The shared file rule first, the core's projects-root jail second:
            # the jail decides WHERE is renderable, this screen decides WHAT -
            # a project's own .env is inside the jail and still not a page
            # anyone should render into a report.
            from vaf.tools.filesystem import is_safe_path
            ok, checked = is_safe_path(target, read_only=True)
            if not ok:
                return f"render_check refused: {checked}"
            target = checked                    # the path that was judged, not its spelling

        # 6000, not the core's 8000: the coder keeps the FIRST 8000 chars of a
        # tool result, and the rendered text closes this report - headroom for
        # the error/console lines above it keeps the text from being the part
        # that falls off.
        result = render_page(target, user_scope_id=kwargs.get("user_scope_id"),
                             user_role=kwargs.get("user_role"),
                             wait_ms=wait_ms, max_text=6000)
        return self._format(result)

    def _render_in_environment(self, target: str, wait_ms: int) -> str:
        """localhost is the environment; a project file is its path under /workspace."""
        from vaf.core.environments import EnvironmentRefused, get_environment_manager
        if not target.lower().startswith(("http://", "https://")):
            # The folder mounted at /workspace. The file itself is no base: an absolute path
            # would come out as "." and render the workspace instead of the file.
            base = self.base_dir or getattr(self.environment, "project_path", "") or ""
            if not base:
                return "render_check refused: this environment has no project folder to render files from."
            full = target if os.path.isabs(os.path.expanduser(target)) else os.path.join(base, target)
            try:
                rel = os.path.relpath(os.path.realpath(full), os.path.realpath(base))
            except ValueError:
                rel = None                      # another drive (Windows): outside by definition
            # A climb is the whole `..` component, not the prefix: `..notes.html` is a file
            # in the project.
            if (rel is None or os.path.isabs(rel) or rel == os.pardir
                    or rel.startswith(os.pardir + os.sep)):
                return "render_check refused: only files inside the project can be rendered here."
            target = "/workspace/" + rel.replace(os.sep, "/")
        try:
            result = get_environment_manager().render(self.owner_scope, self.environment.id,
                                                      target, wait_ms=wait_ms)
        except EnvironmentRefused as e:
            return f"render_check failed: {e}"
        return self._format(result)

    # ── the report ────────────────────────────────────────────────────────────

    def _format(self, r: dict) -> str:
        if not r.get("ok"):
            prefix = "Browser busy" if r.get("busy") else "render_check failed"
            return f"{prefix}: {r.get('error') or 'unknown error'}"

        # Before any budgeting: the screenshot is written once, its line is fixed text.
        shot_note = self._save_screenshot(r.get("screenshot_b64") or "", r.get("screenshot_ext") or "jpg")
        text = (r.get("text") or "").strip()
        if text:
            text_block = "\nRendered text:\n" + text
        else:
            text_block = ("\nRendered text: EMPTY - the page produced no visible text "
                          "(blank page, render failure, or purely graphical content).")

        # Prepared once: the trimming below rebuilds the head per step and must not scrub
        # every item again each time. Addresses go through the shared credential scrubber,
        # since a page signed in with the user's own browser state sends tokens in query
        # strings and this text lands in the model's context and the stored chat.
        def _scrub(s) -> str:
            return redact(str(s))[0]

        def _capped(s: str, limit: int) -> str:
            if len(s) <= limit:
                return s
            kept = s[:limit - len(TRUNCATION_MARK)]
            # A cut inside a mark goes back to the mark's start, so a line never ends in
            # half a mark (a "[" the page wrote there is dropped with it).
            tail = kept[-8:]
            m = _OPEN_MARK.search(tail)
            if m:
                kept = kept[:len(kept) - len(tail) + m.start()]
            return kept + TRUNCATION_MARK

        def _entries(items, limit: int) -> list:
            return [_capped(i, limit) for i in items]

        view = {
            "url": _capped(_one_line(_scrub(r.get("url", ""))), _URL_LINE_MAX),
            "title": _capped(_one_line(str(r.get("title") or "")), _TITLE_MAX),
            "page_errors": _entries([_one_line(str(e)) for e in (r.get("page_errors") or [])],
                                    _ENTRY_MAX),
            "failed_requests": _entries([_one_line(_scrub(f))
                                         for f in (r.get("failed_requests") or [])], _ENTRY_MAX),
            "remote_requests": (None if r.get("remote_requests") is None
                                else _entries([_one_line(_scrub(u))
                                               for u in r.get("remote_requests")], _ENTRY_MAX)),
            "console": _entries([_one_line(str(c)) for c in (r.get("console") or [])],
                                _ENTRY_MAX),
        }

        # One budget for the whole report, the coder's history cut, and a hard one: lines
        # of the long lists give way first (console, then requests to other hosts, failed
        # requests, page errors), then each entry's length, then the rendered text (the
        # proof the page shows what it should), and a head that still does not fit is cut
        # itself. Every cut is visible.
        shown = {"page_errors": 20, "failed_requests": 30, "remote_requests": 10, "console": 50}
        room = _REPORT_MAX - len(text_block) - 1          # 1: the line break between
        head_room = _REPORT_MAX - 1 - len(_TEXT_CUT)
        head = self._head(r, view, shown, shot_note)
        for key, floor in (("console", 3), ("remote_requests", 3), ("failed_requests", 3),
                           ("page_errors", 5)):
            items = view[key] or []
            while len(head) > room and shown[key] > floor and len(items) > floor:
                shown[key] = min(shown[key], len(items)) - 1
                head = self._head(r, view, shown, shot_note)
        if len(head) > max(room, head_room):
            # Neither the text nor its cut makes room: the entries give up length, so the
            # screenshot line and the text are not the part that falls off. (A text shorter
            # than its cut mark leaves more room than the cut, so room can be the larger.)
            for key in ("page_errors", "failed_requests", "remote_requests", "console"):
                if view[key] is not None:
                    view[key] = _entries(view[key], _ENTRY_TIGHT)
            head = self._head(r, view, shown, shot_note)
        if len(head) > room:
            if len(head) > head_room:
                head = head[:head_room - len(_HEAD_CUT)] + _HEAD_CUT
                text_block = _TEXT_CUT
            else:
                text_block = text_block[:head_room - len(head)] + _TEXT_CUT
        return head + "\n" + text_block

    @staticmethod
    def _listed(items, limit: int) -> list:
        lines = [f"  - {i}" for i in items[:limit]]
        if len(items) > limit:
            lines.append(f"  - ... and {len(items) - limit} more")
        return lines

    def _head(self, r: dict, view: dict, shown: dict, shot_note: str) -> str:
        lines = [f"Rendered: {view['url']}"]
        if r.get("rewritten"):
            lines.append(
                "(localhost was rewritten to host.docker.internal - the sandbox "
                "browser reached your HOST machine; the server must listen on 0.0.0.0)")
        if view["title"]:
            lines.append(f"Title: {view['title']}")

        errs = view["page_errors"]
        lines.append(f"\nPage errors ({len(errs)}):" if errs else "\nPage errors: none")
        lines.extend(self._listed(errs, shown["page_errors"]))

        failed = view["failed_requests"]
        if r.get("failed_requests") is None and "failed_requests" in r:
            lines.append("Failed requests: not measured in this mode")
        elif failed:
            lines.append(f"Failed requests ({len(failed)}):")
            lines.extend(self._listed(failed, shown["failed_requests"]))
        else:
            lines.append("Failed requests: none")

        # Absent key: a dict from elsewhere claims nothing, so nothing is printed.
        if "remote_requests" in r:
            remote = view["remote_requests"]
            if remote is None:
                lines.append("Requests to other hosts: not measured in this mode")
            elif remote:
                # A full list is where the probe stopped counting, not the page's total.
                count = (f"{len(remote)} or more" if len(remote) >= REMOTE_REQUESTS_MAX
                         else str(len(remote)))
                lines.append(f"Requests to other hosts ({count}):")
                lines.append("  Load these only if the task asks; else use system fonts and "
                             "project files.")
                lines.extend(self._listed(remote, shown["remote_requests"]))
            else:
                lines.append("Requests to other hosts: none")

        console = view["console"]
        if console:
            lines.append(f"Console ({len(console)}):")
            lines.extend(self._listed(console, shown["console"]))
        else:
            lines.append("Console: quiet")

        if shot_note:
            lines.append(shot_note)
        return "\n".join(lines)

    def _save_screenshot(self, b64: str, ext: str = "jpg") -> str:
        """Into the chat session's workspace; the report names it by its absolute path, which
        analyze_image takes in every lane (a coder child knows its chat through VAF_SESSION_ID).
        No session at all (an automation) means no file - the text report stands on its own
        there, by design."""
        if not b64:
            return ""
        try:
            from vaf.core.path_jail import PathEscape
            from vaf.core.session import chat_output_dir
            from vaf.core.subagent_ipc import get_current_session_id
            session_id = (get_current_session_id() or "").strip()
            if not session_id:
                return ""
            try:
                ws = chat_output_dir(session_id)
            except PathEscape as e:
                return f"Screenshot not saved. {e}"
            if not ws:
                return ""
            # A name of its own per look, so the chat shows each one (the UI keys its file
            # chips on the path) and a second look never overwrites the first.
            import time as _time
            stamp = _time.strftime("%Y%m%d-%H%M%S") + f"-{int(_time.time() * 1000) % 1000:03d}"
            path = os.path.join(str(ws), f"render_check_{stamp}.{ext}")
            from vaf.core.path_jail import open_for_write
            with open_for_write(path, "wb") as f:
                f.write(base64.b64decode(b64))
            try:
                from vaf.core.agent_events import announce_file
                # A check picture: the chat shows it in this step, not as an attachment.
                announce_file(session_id, path, purpose="check")
            except Exception:
                pass
            # The absolute path, so it names the same file in every lane: the coder resolves
            # a relative path against its own project, the chat against its workspace.
            return (f"Screenshot: {path} (view it with analyze_image "
                    f"image_path='{path}' if layout matters)")
        except Exception:
            return ""
