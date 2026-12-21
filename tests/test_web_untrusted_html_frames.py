# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Content the app did not write must never run as the app.

The origin guard (tests/test_foreign_origin_guard.py) refuses pages from OTHER origins. It
cannot help when foreign markup runs under the app's OWN origin - and the web UI did exactly
that in several places, measured in Chromium:

* the HTML viewer framed any workspace .html with ``allow-scripts allow-same-origin``: the
  file read the parent's ``vaf_token`` from localStorage (Chrome itself warns that this
  combination "can escape its sandboxing");
* the document editor's frame had the same pair, so an ``onerror`` attribute or a nested
  ``srcdoc`` frame in an opened file ran as the viewer;
* the research report print used an UNSANDBOXED frame, and the report paper put model output
  built from web pages into the app's document through ``dangerouslySetInnerHTML``;
* the editor's text extraction and PDF export parsed the file with ``innerHTML`` in the app's
  document, and the desktop's offscreen PDF page re-ran the file's scripts with JavaScript on.

These are source checks, because the failure is a pattern in the source: a new frame, a new
sandbox string, a new raw-HTML sink. Each rule names the one place that may differ and why.
"""
import re
from pathlib import Path

import pytest
from _web_source import blank_js_literals, strip_js_comments, web_scripts

REPO = Path(__file__).resolve().parents[1]
WEB_ROOTS = [REPO / "web" / d for d in ("app", "components", "lib", "hooks")]


def _web_sources():
    for root in WEB_ROOTS:
        for path in sorted(root.rglob("*")):
            if path.suffix in (".ts", ".tsx") and "node_modules" not in path.parts:
                yield path, path.read_text(encoding="utf-8")


def _rel(path: Path) -> str:
    return path.relative_to(REPO).as_posix()


# --------------------------------------------------------------------------- sandbox values

_SANDBOX_LITERAL = re.compile(
    r"""sandbox=\{?\s*["']([^"']*)["']"""                        # sandbox="..." / sandbox={'...'}
    r"""|setAttribute\(\s*["']sandbox["']\s*,\s*["']([^"']*)["']"""  # setAttribute('sandbox', '...')
    r"""|const\s+\w*SANDBOX\w*\s*=\s*["']([^"']*)["']"""          # const EDITOR_FRAME_SANDBOX = '...'
)


def _sandbox_values():
    for path, src in _web_sources():
        for m in _SANDBOX_LITERAL.finditer(src):
            value = next(g for g in m.groups() if g is not None)
            yield _rel(path), src.count("\n", 0, m.start()) + 1, value


def test_no_frame_gets_scripts_and_the_apps_origin_together():
    """With both flags a framed page is the app: it reads the parent's storage and can remove
    its own sandbox. Scripts OR the app's origin, never both."""
    found = list(_sandbox_values())
    assert len(found) >= 5, f"the sandbox scan found too little to trust: {found}"
    both = [(f, line, v) for f, line, v in found
            if "allow-scripts" in v.split() and "allow-same-origin" in v.split()]
    assert not both, f"frames with allow-scripts AND allow-same-origin: {both}"


def test_a_sandbox_value_is_a_literal_this_scan_can_read():
    """sandbox={SOMETHING} must name a constant this file defines as a literal, AND the name must
    carry SANDBOX: _SANDBOX_LITERAL only reads constants named so, and a literal it does not
    read is one the rule above never examines (`const FRAME_FLAGS = 'allow-scripts
    allow-same-origin'` passed both tests)."""
    unreadable = []
    for path, src in _web_sources():
        for m in re.finditer(r"sandbox=\{\s*([A-Za-z_]\w*)\s*\}", src):
            name = m.group(1)
            literal = re.search(rf"""const\s+{name}\s*=\s*["'][^"']*["']""", src)
            if not literal or not re.fullmatch(r"\w*SANDBOX\w*", name):
                unreadable.append((_rel(path), name))
    assert not unreadable, f"sandbox values the guard cannot read: {unreadable}"


# --------------------------------------------------------------------------- frames without one

# The frames that may stay unsandboxed, and why. Keyed by file and the src expression.
UNSANDBOXED_FRAMES = {
    # The interactive browser's viewer: KasmVNC's own page, served by this backend under
    # /api/browser-vnc/ with a ticket, needs its scripts and posts to the parent. It shows a
    # remote browser as pixels; no remote markup reaches this origin (BROWSER_AGENT.md).
    ("web/components/SubAgentWindow.tsx", "interactive.streamUrl"),
    ("web/components/SubAgentWindow.tsx", "agentWatchStream.streamUrl"),
}


def _jsx_iframe_tags(src: str):
    for m in re.finditer(r"<iframe\b", src):
        end = src.find(">", m.end())
        # a JSX attribute value can hold '>' inside braces; extend to the tag's real end
        depth, i = 0, m.end()
        while i < len(src):
            ch = src[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            elif ch == ">" and depth == 0:
                end = i
                break
            i += 1
        yield src.count("\n", 0, m.start()) + 1, src[m.start():end + 1]


def test_every_jsx_frame_is_sandboxed_or_named():
    missing = []
    for path, src in _web_sources():
        for line, tag in _jsx_iframe_tags(src):
            if "sandbox=" in tag:
                continue
            src_expr = re.search(r"src=\{([^}]*)\}", tag)
            key = (_rel(path), src_expr.group(1).strip() if src_expr else "")
            if key not in UNSANDBOXED_FRAMES:
                missing.append((key[0], line, key[1]))
    assert not missing, f"<iframe> without a sandbox and not on the named list: {missing}"


def test_every_scripted_frame_gets_its_sandbox_before_insertion():
    """createElement('iframe') frames: the sandbox must be set before the frame is inserted -
    a sandbox added afterwards does not apply to its first document (measured: an unsandboxed
    about:blank ran the file's handlers although the attribute was present)."""
    bad = []
    for path, src in _web_sources():
        for m in re.finditer(r"const\s+(\w+)\s*=\s*document\.createElement\(\s*['\"]iframe['\"]\s*\)", src):
            var = m.group(1)
            rest = src[m.end():]
            sandbox_at = re.search(rf"{var}\.setAttribute\(\s*['\"]sandbox['\"]", rest)
            insert_at = re.search(rf"appendChild\(\s*{var}\s*\)", rest)
            line = src.count("\n", 0, m.start()) + 1
            if not sandbox_at or (insert_at and insert_at.start() < sandbox_at.start()):
                bad.append((_rel(path), line, var))
    assert not bad, f"createElement('iframe') without a sandbox set before insertion: {bad}"


# --------------------------------------------------------------------------- raw HTML sinks

# dangerouslySetInnerHTML sites, per file, and why each is safe.
RAW_HTML_SITES = {
    # The static theme/locale bootstrap: a string this file writes, no input.
    "web/app/layout.tsx": 1,
    # The research/document paper: sections pass sanitizeUntrustedHtml (web/lib/sanitize.ts)
    # before anything else touches them (pinned below).
    "web/components/SubAgentWindow.tsx": 2,
}


def test_raw_html_is_only_set_where_named():
    found = {}
    for path, src in _web_sources():
        n = src.count("dangerouslySetInnerHTML")
        if n and _rel(path) != "web/lib/sanitize.ts":
            found[_rel(path)] = n
    assert found == RAW_HTML_SITES


def test_research_sections_are_cleaned_before_the_app_renders_or_prints_them():
    src = (REPO / "web/components/SubAgentWindow.tsx").read_text(encoding="utf-8")
    assert "rawSectionsHtml.map(sanitizeUntrustedHtml)" in src, "the report paper renders raw sections"
    assert "decorate(sectionsHtml.map(sanitizeUntrustedHtml).join(''))" in src, "the print renders raw sections"
    assert "<script>" not in src.split("function printResearchReport", 1)[1].split("function A4ResearchPaper", 1)[0], (
        "the print document carries its own script again; its frame has no allow-scripts")


def test_the_untrusted_fragment_config_keeps_markup_from_drawing_over_the_app():
    src = (REPO / "web/lib/sanitize.ts").read_text(encoding="utf-8")
    for attr in ("'style'", "'class'", "'id'"):
        assert attr in src.split("FORBID_ATTR", 1)[1].split("]", 1)[0], attr
    assert "if (!DOMPurify.isSupported) return '';" in src, "must fail closed without a DOM"


def test_editor_content_is_never_parsed_into_the_apps_document():
    page = (REPO / "web/app/page.tsx").read_text(encoding="utf-8")
    assert "innerHTML = documentEditorState.content" not in page
    assert "new DOMParser().parseFromString(documentEditorState.content" in page
    editor = (REPO / "web/components/DocumentEditor.tsx").read_text(encoding="utf-8")
    assert "contentDiv.innerHTML = sanitizeDocumentCopy(body.innerHTML" in editor
    assert "contentDiv.innerHTML = body.innerHTML" not in editor
    # measured: a position:fixed block in the file drew over the app from the offscreen copy
    assert "wrapper.style.contain = 'layout paint'" in editor


# A string literal (any quote) naming html2pdf.js or a file inside it: an import, a dynamic
# import, a require, a template literal or a subpath such as dist/html2pdf.bundle.min.js.
_HTML2PDF_LITERAL = re.compile(r"""["'`]html2pdf\.js(?:/[^"'`]*)?["'`]""")
# Searched in every script the web app can bundle (tests/_web_source.py), beyond the four roots
# the frame checks walk: html2pdf.js loaded from web/types, web/scripts or a .jsx/.mjs file is
# still bundled.
_HTML2PDF_LITERAL_SITES = {
    "web/components/DocumentEditor.tsx": 1,  # the PDF export, pinned below
    "web/lib/licenses_data.ts": 1,  # the licence list's name field, not a module load
}
_PDF_EXPORT_BINDING = "const html2pdf = (await import('html2pdf.js')).default;"
_PDF_EXPORT_WRAPPER = "const wrapper = document.createElement('div');"
# What hands html2pdf's bundled DOMPurify a string other than `.from(string)`: the bundled
# jsPDF's `.html(string)`, reached through the worker's jsPDF instance.
_JSPDF_HTML = re.compile(
    r"""\.\s*html\s*(?:\(|\?\.|\.\s*(?:call|apply|bind)\b)"""
    r"""|\[\s*["'`](?:html|from)["'`]\s*\]"""
    r"""|[{,]\s*html\s*[,}]"""
    r"""|\btoPdf\b|\boutputPdf\b|\.\s*get\s*\(\s*["'`]pdf["'`]""")
# Globals whose `.from()` takes an array-like or a string of bytes, never markup.
_PLAIN_FROM_RECEIVERS = (
    "Array", "Buffer", "Int8Array", "Uint8Array", "Uint8ClampedArray", "Int16Array", "Uint16Array",
    "Int32Array", "Uint32Array", "Float16Array", "Float32Array", "Float64Array", "BigInt64Array",
    "BigUint64Array",
)
_RECEIVER = "|".join(_PLAIN_FROM_RECEIVERS)
# Every `.from` in one pass; group 1 is set on a plain receiver's `.from`, which is exempt unless
# the receiver is itself a member (`holder . Uint8Array.from`), checked in `_counted_froms`.
_FROM_SITE = re.compile(r"(?<![\w$])(" + _RECEIVER + r")\s*\??\.\s*from\b|\??\.\s*from\b")
# A plain receiver named as anything but a member receiver (`Array.from`, `Array.isArray`) or a
# type (`Array<...>`): a declaration, a parameter, a value or a write through the global object
# (`globalThis.Array = w`, `window.Buffer = w`) could bind it to a worker.
_RECEIVER_NAMED = re.compile(r"(?<![\w$])(?:" + _RECEIVER + r")\b(?!\s*(?:\??\.|<))")
# A declaration of a plain receiver's name, also a generic one (`class Array<T>`), whose `<` the
# rule above reads as a type argument, and a generator (`function* Buffer<T>()`).
_RECEIVER_DECLARED = re.compile(r"\b(?:class|function\s*\*?|interface|type|enum|namespace)\s*"
                                r"(?<![\w$])(?:" + _RECEIVER + r")\b")
# `from` taken without a member dot: destructured (`{ from: f }`, `{ from = null }`) or named by
# a string (`Reflect.get(w, "from")`).
_FROM_UNDOTTED = re.compile(r"""[{,]\s*from\s*[:,}=]|["'`]from["'`]""")


def _counted_froms(editor: str) -> list[int]:
    """The offsets of every `.from` that is not a plain global receiver's, in one linear pass."""
    counted = []
    for m in _FROM_SITE.finditer(editor):
        if m.group(1) is not None:
            k = m.start() - 1
            while k >= 0 and editor[k].isspace():
                k -= 1
            if k < 0 or editor[k] != ".":
                continue  # `Uint8Array.from(...)`: the global, exempt
        counted.append(m.start() if m.group(1) is None else m.start(1) + len(m.group(1)))
    return counted


def _html2pdf_literal_sites(scripts) -> dict[str, int]:
    """Literals naming html2pdf.js per script, from (repo-relative posix path, text) pairs."""
    sites = {}
    for rel, src in scripts:
        n = len(_HTML2PDF_LITERAL.findall(strip_js_comments(src)))
        if n:
            sites[rel] = n
    return sites


def _pdf_export_problem(editor: str) -> str | None:
    """The first rule of the PDF export that `editor` (the file, comments stripped) breaks."""
    if editor.count(_PDF_EXPORT_BINDING) != 1:
        return "html2pdf.js is no longer bound as html2pdf"
    if len(re.findall(r"\bhtml2pdf\b", editor)) != 3:
        return "html2pdf is used beyond its literal, its binding and one html2pdf() call"
    if len(re.findall(r"(?<![\w.?])html2pdf\(\)", editor)) != 1:
        return "the call takes an argument"
    if "\\u" in blank_js_literals(editor):
        return "an identifier escape outside a literal could spell a receiver or html2pdf"
    named = _RECEIVER_NAMED.findall(editor) + _RECEIVER_DECLARED.findall(editor)
    if named:
        return f"a plain .from receiver is named where it could be bound: {named}"
    undotted = _FROM_UNDOTTED.search(editor)
    if undotted:
        return f"from is taken without a member dot: {undotted.group(0)}"
    froms = _counted_froms(editor)
    if len(froms) != 1:
        return "a second .from( besides the plain receivers' (Array.from, Uint8Array.from, ...)"
    if not re.match(r"\??\.\s*from\s*\(\s*wrapper\s*\)", editor[froms[0]:]):
        return editor[froms[0]:froms[0] + 60]
    jspdf = _JSPDF_HTML.search(editor)
    if jspdf:
        return jspdf.group(0)
    declared = re.findall(r"\b(?:const|let|var)\s+wrapper\b[^\n]*", editor)
    if declared != [_PDF_EXPORT_WRAPPER]:
        return f"wrapper is declared as {declared}"
    if len(re.findall(r"\bwrapper\s*=(?!=)", editor)) != 1:
        return "wrapper is assigned again"
    shadow = re.search(r"\bwrapper\s*[:?]|\bwrapper\s*\)?\s*=>|function[^{]*\bwrapper\b"
                       r"|[{,]\s*wrapper\s*[,}]|catch\s*\(\s*wrapper\b", editor)
    if shadow:
        return shadow.group(0)
    return None


def _document_editor() -> str:
    return (REPO / "web/components/DocumentEditor.tsx").read_bytes().decode("utf-8").replace("\r\n", "\n")


def test_the_pdf_export_hands_html2pdf_an_element_never_a_string():
    """html2pdf.js ships a webpack bundle with its own DOMPurify (3.3.1), which no lock entry
    and no override reaches, and that copy runs only on an HTML string: one handed to
    ``.from()`` (and so to the shorthand ``html2pdf(src)``), or to the bundled jsPDF's
    ``.html()``, which runs the same worker. An element is taken as it is. The one caller,
    the PDF export, hands ``.from()`` the offscreen wrapper whose content
    ``sanitizeDocumentCopy`` cleaned with the app's own DOMPurify.
    Pinned, with comments stripped by ``strip_js_comments`` (tests/_web_source.py): a literal
    naming html2pdf.js (any quote, any subpath) appears in no web script but that file and the
    licence list; in the export the identifier ``html2pdf`` occurs only as that literal, its
    one binding and one ``html2pdf()`` call with no argument; the file has exactly one
    ``.from(`` besides those of the plain global receivers (``Array``, ``Buffer`` and the
    typed arrays), and it is ``.from(wrapper)``; no jsPDF ``.html``, ``toPdf`` or
    ``get('pdf')``; ``wrapper`` is declared once, as a created element, never typed, assigned
    again or shadowed.
    Deliberately strict. The guard cannot tell an html2pdf worker from any other object by its
    name, so every ``.from(`` counts except on the pinned global receivers, which never take
    markup. Because the exemption trusts a name, that name may never be bound in the file:
    ``const Array = html2pdf()...`` would otherwise pass (it did before this rule), and so would
    a write through the global object (``(globalThis as any).Array = w``, ``window.Buffer =
    w``) or the name spelled with an identifier escape (``\\u0041rray``), so the file holds no
    ``\\u`` outside a literal. A plain receiver that is itself a member (``holder.Uint8Array``)
    is no global and its ``.from`` counts, and a declaration of the name, also a generic one
    (``class Array<T>``), is refused. ``from`` taken without a member dot, destructured
    (``{ from: f }``, ``{ from = null }``) or named by a string (``Reflect.get(w, "from")``),
    is refused. A legitimate ``new Uint8Array(n)``, ``x instanceof Buffer``, a new ``html2pdf``
    mention or a second ``.from(`` on an unknown receiver is a false red on purpose: it is
    reviewed and the pins are updated, never worked around.
    Out of the guard's reach: a computed member (``w['fr' + 'om']``, a key from a variable) or
    the worker handed to code in another file. A source pin cannot follow values; the runtime
    defence stays ``sanitizeDocumentCopy``, which cleans the wrapper's content before the
    export.
    MUTATION, each red: ``.from(wrapper.innerHTML)``; ``.from(wrapper, 'string')``;
    ``html2pdf(x)``; ``html2pdf?.(x)``; ``html2pdf.call(null, x)``; ``const h = html2pdf``;
    the module bound as ``mod.default``; ``const wrapper: any = body.innerHTML``; a saved
    worker's ``w0.from(str)``; ``.toPdf().get('pdf').then(pdf => pdf.html(str))``; in
    another file a ``require('html2pdf.js')``, a subpath, a template-literal import or a
    .jsx file outside the four roots; the worker bound as ``const Array = html2pdf()...`` and
    then ``Array.from(evil)``; the same with ``Buffer``; the worker written to
    ``globalThis.Array``, ``window.Buffer`` or ``self.Uint8Array``; ``const \\u0041rray = ...``;
    ``holder . Uint8Array.from(evil)``; ``const { from: f } = w``; ``const { from = null } = w``;
    ``Reflect.get(w, "from")``; ``class Array<T> {}`` or ``function Buffer<T>()``;
    ``const note = " // "; w0.from(str);``; in another script
    ``const note = " // "; import("html2pdf.js");``. An innocent
    ``Uint8Array.from([1, 2])`` or ``Buffer.from('x')`` stays green
    (test_the_pdf_export_rule_on_mutations runs these on the real file)."""
    scripts = ((_rel(path), src) for path, src in web_scripts())
    literals = _html2pdf_literal_sites(scripts)
    assert literals == _HTML2PDF_LITERAL_SITES, literals
    problem = _pdf_export_problem(strip_js_comments(_document_editor()))
    assert problem is None, problem


_EXPORT_CALL = "await html2pdf().set({"
_EXPORT_END = "}).from(wrapper).save();"


def _bound_as(name: str) -> list[tuple[str, str]]:
    """The worker bound to a plain receiver's name, then handed a string through it."""
    return [(_EXPORT_CALL, f"const {name} = html2pdf().set({{"),
            (_EXPORT_END, f"}}).from(wrapper);\nawait {name}.save(); {name}.from(evil);")]


def _worker_then(tail: str) -> list[tuple[str, str]]:
    """The worker saved as `w`, exported from the wrapper, then `tail`."""
    return [(_EXPORT_CALL, "const w = html2pdf().set({"),
            (_EXPORT_END, "});\n" + tail)]


@pytest.mark.parametrize(("edits", "red"), [
    ([(_EXPORT_END, _EXPORT_END + "\nconst b = Uint8Array.from([1, 2]);")], False),
    ([(_EXPORT_END, _EXPORT_END + "\nconst b = Buffer.from('x');")], False),
    (_bound_as("Array"), True),
    (_bound_as("Buffer"), True),
    ([(_EXPORT_END, _EXPORT_END + "\nw0.from(str);")], True),
    ([(_EXPORT_END, _EXPORT_END + '\nconst note = " // "; w0.from(str);')], True),
    (_worker_then("(globalThis as any).Array = w; await w.from(wrapper).save(); Array.from(evil);"), True),
    (_worker_then("window.Buffer = w; await w.from(wrapper).save(); Buffer.from(evil);"), True),
    (_worker_then("self.Uint8Array = w; await w.from(wrapper).save(); Uint8Array.from(evil);"), True),
    ([(_EXPORT_CALL, "const \\u0041rray = html2pdf().set({"),
      (_EXPORT_END, "}).from(wrapper);\nawait Array.save(); Array.from(evil);")], True),
    ([(_EXPORT_END, _EXPORT_END + "\nholder . Uint8Array.from(evil);")], True),
    (_worker_then("const { from: f } = w as any; await w.from(wrapper).save(); f.call(w, evil);"), True),
    (_worker_then('await w.from(wrapper).save(); Reflect.get(w, "from").call(w, evil);'), True),
    (_worker_then("const { from = null } = w as any; await w.from(wrapper).save(); (from as any).call(w, evil);"),
     True),
    ([(_EXPORT_END, _EXPORT_END + "\nclass Array<T> {}\nArray.from(evil);")], True),
    ([(_EXPORT_END, _EXPORT_END + "\nfunction Buffer<T>(x: T) { return x; }\nBuffer.from(evil);")], True),
    ([(_EXPORT_END, _EXPORT_END + "\nfunction* Buffer<T>() {}\nBuffer.from(evil);")], True),
    ([(_EXPORT_END, _EXPORT_END + "\nasync function *Array<T>() {}\nArray.from(evil);")], True),
], ids=["uint8array-from", "buffer-from", "array-shadow", "buffer-shadow", "saved-worker", "string-hides-call",
        "globalthis-array", "window-buffer", "self-uint8array", "escaped-array", "member-receiver",
        "destructured-from", "reflect-from", "destructured-from-default", "generic-class", "generic-function",
        "generator-function", "generator-function-star-name"])
def test_the_pdf_export_rule_on_mutations(edits, red):
    """In-memory edits of the real DocumentEditor.tsx. MUTATION, each red: drop the
    receiver-named rule - the Array and Buffer shadows are green; a `.` back in its lookbehind -
    the three global-object writes are green; exempt only by a prefix `\\bArray\\s*$` again -
    Uint8Array.from is red; drop the member check in `_counted_froms` - the member receiver is
    green; drop the `\\u` rule - the escaped name is green; drop the undotted-from rule - the
    destructured and the Reflect cases are green; `=` out of its tail - the destructuring
    default is green; drop the declaration rule - the generic class and function are green;
    `\\s*\\*?` out of it - the two generator declarations are green; strip with a regex that
    starts a comment after any whitespace - the " // " case is green."""
    editor = _document_editor()
    for old, new in edits:
        assert editor.count(old) == 1, old
        editor = editor.replace(old, new)
    problem = _pdf_export_problem(strip_js_comments(editor))
    assert (problem is not None) is red, problem


def test_a_commented_looking_string_hides_no_html2pdf_literal():
    """A `//` inside a string starts no comment, so the load after it on the same line is still
    found. MUTATION: strip with a regex that starts a comment after any whitespace - green."""
    scripts = [(_rel(path), src) for path, src in web_scripts()]
    scripts.append(("web/lib/extra.ts", 'const note = " // "; import("html2pdf.js");\n'))
    assert _html2pdf_literal_sites(scripts) == {**_HTML2PDF_LITERAL_SITES, "web/lib/extra.ts": 1}


def test_a_document_copy_keeps_its_formatting_but_not_the_apps_hooks():
    """The PDF export needs the editor's inline style (alignment, highlights) and images, so it
    cannot use the fragment policy; id and class would reach the app's CSS and globals."""
    src = (REPO / "web/lib/sanitize.ts").read_text(encoding="utf-8")
    copy = src.split("const DOCUMENT_COPY", 1)[1].split("};", 1)[0]
    for attr in ("'class'", "'id'"):
        assert attr in copy.split("FORBID_ATTR", 1)[1].split("]", 1)[0], attr
    assert "'style'" in copy.split("FORBID_TAGS", 1)[1].split("]", 1)[0]
    assert "'style'" not in copy.split("FORBID_ATTR", 1)[1].split("]", 1)[0], "inline style carries the formatting"
    assert "export function sanitizeDocumentCopy" in src and src.count("if (!DOMPurify.isSupported) return '';") == 2


def test_no_cleaned_markup_keeps_a_background_picture():
    """`background` on a table, row or cell is a picture: DOMPurify allows the attribute by
    default, and Chromium fetched all three from a research report (measured). MUTATION: drop
    'background' from either list and this goes red."""
    src = (REPO / "web/lib/sanitize.ts").read_text(encoding="utf-8")
    for config in ("const UNTRUSTED_FRAGMENT", "const DOCUMENT_COPY", "const OWN_SOURCES_COPY"):
        forbidden = src.split(config, 1)[1].split("};", 1)[0].split("FORBID_ATTR", 1)[1].split("]", 1)[0]
        assert "'background'" in forbidden, config


def test_the_desktop_pdf_page_runs_no_script():
    """render_pdf loads the editor's HTML as a FRESH document with a file:/// base: what sat
    inert in the sandboxed editor frame would run there, with file access (measured in
    QtWebEngine: an onerror attribute ran with JavaScript on, not with it off)."""
    src = (REPO / "vaf/harness/desktop_window.py").read_text(encoding="utf-8")
    render = src.split("def render(self, html, mode, name):", 1)[1].split("_pdf_renderer = _PdfRenderer()", 1)[0]
    js_off = render.find("WebAttribute.JavascriptEnabled, False")
    assert js_off != -1, "the offscreen PDF page runs JavaScript"
    assert js_off < render.find("page.setHtml("), "JavaScript must be off before the HTML loads"


@pytest.mark.parametrize("path", ["web/components/HtmlViewer.tsx"])
def test_the_html_viewer_runs_scripts_under_an_opaque_origin(path):
    """Interactive reports keep working (allow-scripts); the app's origin is what goes."""
    src = (REPO / path).read_text(encoding="utf-8")
    assert 'sandbox="allow-scripts allow-forms"' in src
