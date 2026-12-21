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

What is scanned, as raw text with comments NOT stripped (a template's comments are copied into
the user's project, and a commented-out link is one edit away from loading):

- every file under ``vaf/tools/coder_templates`` (bytecode excepted) plus
  ``vaf/cli/cmd/scaffold.py`` and ``vaf/cli/cmd/generate.py``, with the two scanners the web UI's
  guards already use: a load sink with an absolute or protocol-relative URL
  (``_absolute_sinks``) and the public CDN hosts (``_CDN_HOSTS``). This guard defines no pattern
  of its own.
- the three website scaffold files and the two CLI files, which name no URL at all, also for
  the plain substring ``://``. The scanners see quoted attributes and CSS only; a script's
  ``fetch('https://...')``, an unquoted ``<script SRC=https://...>``, a second ``srcset``
  candidate, a ``<base href>`` or a CSS ``image-set(...)`` pass them, and the substring check
  catches every one of those written with ``://``. The other templates keep only the scanners,
  because their servers print ``http://localhost`` in a console message.
- the three website scaffold files, and their copies written for the user, also for the openers
  of a protocol-relative address (``'//``, ``"//``, a backtick before ``//``, ``=//``, ``(//``), so a
  ``fetch('//host/...')`` or an unquoted ``src=//host/...`` is caught too. The CLI files are left
  out of this one: ``scaffold.py`` writes Rust and Go comments that open with ``'''//``.

Out of reach of all three checks, on purpose: backslash forms (``https:\\host``), a scheme
without slashes (``https:host``), HTML entities, CSS and JS escapes, and an address assembled by
concatenation. The guard catches an accidental regression in reviewed text, not a deliberate
evasion.

Named boundary: in API mode, and in a run without a template, the model writes the site itself,
and VAF does not enforce this for model-written pages. The coder's prompts never ask for a web
font or a CDN. This guard covers what VAF writes from fixed text; the website scaffold's header
comment tells the model that edits it to keep it that way.

Mutations that turn these tests red, one each:
- the Google Fonts ``<link>`` back in ``index.html`` (also red in the generated copy);
- an ``@import url("https://fonts.googleapis.com/...")`` in ``styles.css``;
- a ``<script src="https://cdn.jsdelivr.net/...">`` in ``index.html``;
- a protocol-relative ``<link href="//unpkg.com/x.css">`` inside the HTML header comment;
- the Google Fonts link in an HTML string in ``scaffold.py``;
- a ``fetch('https://formspree.io/...')`` in ``script.js`` (also red in the generated copy), or
  a ``https://`` address in a string of ``generate.py``;
- a ``fetch('//formspree.io/...')`` in ``script.js`` or an unquoted
  ``<script src=//plausible.io/...>`` in ``index.html`` (also red in the generated copy);
- ``'Inter'`` back at the head of the font stack in ``styles.css``;
- the header sentence removed from ``index.html``;
- the walk root narrowed to ``coder_templates/python``, or a registered template path that
  does not exist;
- the scan function, the substring check or the protocol-relative check returning nothing.
"""
from pathlib import Path

from test_monaco_served_locally import _CDN_HOSTS
from test_qr_drawn_on_this_machine import _absolute_sinks

from vaf.tools.coder_templates import TEMPLATE_DIR, TemplateManager

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "vaf" / "tools" / "coder_templates"
CLI_SCAFFOLDS = (ROOT / "vaf" / "cli" / "cmd" / "scaffold.py", ROOT / "vaf" / "cli" / "cmd" / "generate.py")
WEBSITE = TEMPLATES / "websites" / "basic_website"
WEBSITE_FILES = ("index.html", "styles.css", "script.js")
# Files that name no URL at all, so any scheme in them is a load added later.
NO_URL_FILES = tuple(WEBSITE / name for name in WEBSITE_FILES) + CLI_SCAFFOLDS
# What opens a protocol-relative address in an attribute, a string or a CSS url(): none of the
# website files contains one. scaffold.py does (comments it writes open with '''//).
PROTOCOL_RELATIVE_OPENERS = ("'//", '"//', "`//", "=//", "(//")
SYSTEM_STACK = ("font-family: system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, "
                "'Helvetica Neue', Arial, sans-serif;")
HEADER_SENTENCE = ("Load nothing from another host: use the system fonts, and link only files "
                   "that are in this folder.")
# Today's tree holds 24 template files plus the two CLI scaffolds; the floor keeps a moved or
# emptied tree from passing over nothing.
SCAN_FLOOR = 20


def _scanned_files() -> list:
    files = [path for path in sorted(TEMPLATES.rglob("*"))
             if path.is_file() and "__pycache__" not in path.parts
             and path.suffix not in (".pyc", ".pyo")]
    return files + list(CLI_SCAFFOLDS)


def _rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _text(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def _remote_loads(text: str) -> list:
    return _absolute_sinks(text) + _CDN_HOSTS.findall(text)


def _names_a_url(text: str) -> bool:
    return "://" in text


def _protocol_relative_openers(text: str) -> list:
    return [opener for opener in PROTOCOL_RELATIVE_OPENERS if opener in text]


def test_no_scaffold_loads_from_another_host():
    offences = []
    for path in _scanned_files():
        for value in _remote_loads(_text(path)):
            offences.append(f"{_rel(path)}: {value}")
    assert not offences, (
        "a scaffold VAF writes into a user's project loads from another host; ship the asset "
        "in the template or use what the visitor's device has:\n" + "\n".join(offences))


def test_the_website_and_cli_scaffolds_name_no_url():
    offenders = [_rel(path) for path in NO_URL_FILES if _names_a_url(_text(path))]
    assert not offenders, (
        "these scaffolds named no URL, and now one carries '://': a script fetch, an unquoted "
        "attribute or a srcset the sink scanner cannot see would load from another host. Remove "
        "it, or ship the asset in the template: " + ", ".join(offenders))


def test_the_website_scaffold_opens_no_protocol_relative_address():
    offenders = [f"{_rel(WEBSITE / name)}: {opener}" for name in WEBSITE_FILES
                 for opener in _protocol_relative_openers(_text(WEBSITE / name))]
    assert not offenders, (
        "the website scaffold opens a protocol-relative address ('//host/...'), which the browser "
        "loads from another host. Remove it, or ship the asset in the template:\n"
        + "\n".join(offenders))


def test_the_website_stylesheet_declares_the_system_font_stack():
    assert SYSTEM_STACK in _text(WEBSITE / "styles.css"), (
        "websites/basic_website/styles.css must declare the system font stack (SYSTEM_STACK in "
        "this test): a web font is fetched from another host or must be shipped with its licence")


def test_no_template_names_the_inter_font():
    offenders = [_rel(path) for path in _scanned_files()
                 if "'Inter'" in _text(path) or '"Inter"' in _text(path)]
    assert not offenders, (
        "the Inter web font is named again; a font the visitor's device does not have is "
        "fetched from another host or falls back unseen. Use the system font stack: "
        + ", ".join(offenders))


def test_the_website_header_tells_the_model_to_load_nothing_remote():
    header = _text(WEBSITE / "index.html").split("-->", 1)[0]
    assert HEADER_SENTENCE in header, (
        "the header comment of websites/basic_website/index.html must carry HEADER_SENTENCE: "
        "it is the only instruction the local model that edits the scaffold reads")
    assert not _remote_loads(HEADER_SENTENCE) and not _names_a_url(HEADER_SENTENCE), (
        "HEADER_SENTENCE must name no URL or host, or the guard flags its own comment")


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
        # A host on no CDN list: only the sink scanner can see these two.
        '<script src="https://assets.example.org/app.js"></script>',
        'background-image: url("https://assets.example.org/hero.png");',
    ):
        assert _remote_loads(offender), offender


def test_the_url_check_sees_what_the_scanners_miss():
    for offender in (
        "fetch('https://forms.example.org/f/abcd', { method: 'POST', body: data });",
        "<script defer SRC=https://stats.example.org/js/script.js></script>",
    ):
        assert _names_a_url(offender), offender


def test_the_protocol_relative_check_sees_what_the_others_miss():
    for offender in (
        "fetch('//forms.example.org/f/abcd', { method: 'POST', body: data });",
        "<script defer src=//stats.example.org/js/script.js></script>",
    ):
        assert _protocol_relative_openers(offender), offender


def test_the_generated_website_loads_nothing_remote(tmp_path):
    written = TemplateManager.generate_files("website", str(tmp_path), {})
    names = sorted(Path(path).name for path in written)
    assert names == sorted(WEBSITE_FILES)
    for name in names:
        text = _text(tmp_path / name)
        loads = _remote_loads(text) + _protocol_relative_openers(text)
        assert not loads and not _names_a_url(text), (
            f"the {name} written into the user's project loads from another host ({loads or '://'}); "
            f"fix the template it was copied from, websites/basic_website/{name}")
