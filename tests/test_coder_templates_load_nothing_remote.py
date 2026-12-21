# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The scaffolds VAF writes into a user's project load nothing from another host.

The coder copies its templates (``vaf/tools/coder_templates``) into the project folder when a
local model starts a new project, and ``vaf scaffold`` / ``vaf generate`` write HTML and CSS from
fixed text. A web font, stylesheet, script or image fetched from another host makes every
visitor's browser hand its address to that host's operator each time the page opens (a GDPR
problem for exactly the sites the website scaffold is written for), and the page renders
differently, or not at all, without internet. Local mode is the lane chosen to stay off the
internet, so the scaffold must not reach out on its own. The website scaffold used to link the
Inter font from Google Fonts; it now uses the system font stack.

What is scanned: every file under ``vaf/tools/coder_templates`` (bytecode excepted) plus
``vaf/cli/cmd/scaffold.py`` and ``vaf/cli/cmd/generate.py``, as raw text. Comments are NOT
stripped: a template's comments are copied into the user's project, and a commented-out link is
one edit away from loading. The scanners are the two the web UI's guards already use, a load
sink with an absolute or protocol-relative URL (``_absolute_sinks``) and the public CDN hosts
(``_CDN_HOSTS``); this guard defines no pattern of its own.

Named boundary: in API mode, and in a run without a template, the model writes the site itself.
VAF cannot keep a model from writing a CDN link into a page, and the coder's prompts never ask
for one. This guard covers what VAF writes from fixed text, not what a model writes; the
website scaffold's header comment tells the model that edits it to keep it that way.

Mutations that turn these tests red, one each:
- the Google Fonts ``<link>`` back in ``index.html`` (also red in the generated copy);
- an ``@import url("https://fonts.googleapis.com/...")`` in ``styles.css``;
- a ``<script src="https://cdn.jsdelivr.net/...">`` in ``index.html``;
- a protocol-relative ``<link href="//unpkg.com/x.css">`` inside the HTML header comment;
- the Google Fonts link in an HTML string in ``scaffold.py``;
- ``'Inter'`` back at the head of the font stack in ``styles.css``;
- the walk root narrowed to ``coder_templates/python``, or a registered template path that
  does not exist;
- the scan function returning nothing.
"""
from pathlib import Path

from test_monaco_served_locally import _CDN_HOSTS
from test_qr_drawn_on_this_machine import _absolute_sinks

from vaf.tools.coder_templates import TEMPLATE_DIR, TemplateManager

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "vaf" / "tools" / "coder_templates"
CLI_SCAFFOLDS = (ROOT / "vaf" / "cli" / "cmd" / "scaffold.py", ROOT / "vaf" / "cli" / "cmd" / "generate.py")
WEBSITE = TEMPLATES / "websites" / "basic_website"
SYSTEM_STACK = ("font-family: system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, "
                "'Helvetica Neue', Arial, sans-serif;")
HEADER_SENTENCE = "Load nothing from another host: fonts, styles, scripts and images stay in this folder."
# Today's tree holds 24 template files plus the two CLI scaffolds; the floor keeps a moved or
# emptied tree from passing over nothing.
SCAN_FLOOR = 20


def _scanned_files() -> list:
    files = [path for path in sorted(TEMPLATES.rglob("*"))
             if path.is_file() and "__pycache__" not in path.parts
             and path.suffix not in (".pyc", ".pyo")]
    return files + list(CLI_SCAFFOLDS)


def _text(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def _remote_loads(text: str) -> list:
    return _absolute_sinks(text) + _CDN_HOSTS.findall(text)


def test_no_scaffold_loads_from_another_host():
    offences = []
    for path in _scanned_files():
        for value in _remote_loads(_text(path)):
            offences.append(f"{path.relative_to(ROOT).as_posix()}: {value}")
    assert not offences, (
        "a scaffold VAF writes into a user's project loads from another host; ship the asset "
        "in the template or use what the visitor's device has:\n" + "\n".join(offences))


def test_the_website_scaffold_uses_the_system_font_and_says_why():
    styles = _text(WEBSITE / "styles.css")
    assert SYSTEM_STACK in styles
    for path in _scanned_files():
        text = _text(path)
        assert "'Inter'" not in text and '"Inter"' not in text, path.relative_to(ROOT).as_posix()
    header = _text(WEBSITE / "index.html").split("-->", 1)[0]
    assert HEADER_SENTENCE in header
    assert not _remote_loads(HEADER_SENTENCE) and "://" not in HEADER_SENTENCE


def test_the_guard_reads_every_registered_template():
    scanned = {path.resolve() for path in _scanned_files()}
    assert len(scanned) >= SCAN_FLOOR, f"only {len(scanned)} files scanned"
    assert TEMPLATE_DIR.resolve() == TEMPLATES.resolve()
    registered = [entry["template"] for info in TemplateManager.TEMPLATES.values()
                  for entry in info["files"]]
    assert registered
    for rel in registered:
        path = (TEMPLATE_DIR / rel).resolve()
        assert path.is_file(), f"registered template {rel} does not exist"
        assert path in scanned, f"registered template {rel} is not scanned"


def test_the_scanners_see_the_old_link():
    for offender in (
        '<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700'
        '&display=swap" rel="stylesheet">',
        '<script src="https://cdn.jsdelivr.net/npm/x.js"></script>',
        '@import url("https://fonts.googleapis.com/css2?family=Inter");',
        '<!-- <link rel="stylesheet" href="//unpkg.com/x.css"> -->',
    ):
        assert _remote_loads(offender), offender


def test_the_generated_website_loads_nothing_remote(tmp_path):
    written = TemplateManager.generate_files("website", str(tmp_path), {})
    names = sorted(Path(path).name for path in written)
    assert names == ["index.html", "script.js", "styles.css"]
    for name in names:
        assert not _remote_loads(_text(tmp_path / name)), name
