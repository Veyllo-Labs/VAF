# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Word and PowerPoint files are converted in the isolated reader process
(vaf/core/office_convert.py, vaf/core/workbook_pool.py): neither library runs in the calling
process, a file that takes too long or too much is refused while this process stays flat, all
three kinds share one admission, and every result equals what the conversion functions gave
before they moved there, which stand below as the reference."""
import ast
import asyncio
import html
import inspect
import io
import json
import os
import random
import re
import subprocess
import sys
import threading
from html.parser import HTMLParser
from pathlib import Path

import pytest

from test_file_routes_account_jail import TENANT, _request, tree  # noqa: F401 - fixture
from test_workbook_worker import _gone, _in_time, _Rss, _running, _Workers
from workbook_packages import replace, rewrite, saved

docx = pytest.importorskip("docx")
pptx = pytest.importorskip("pptx")
openpyxl = pytest.importorskip("openpyxl")

import vaf  # noqa: E402
from vaf.core import (docx_import, fair_queue, office_convert, office_package,  # noqa: E402
                      workbook_pool)
from vaf.core.office_convert import convert  # noqa: E402
from vaf.core.office_package import OfficeFileUnreadable, open_powerpoint, open_word  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
W_NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
MAIN = {"docx": "word/document.xml", "pptx": "ppt/slides/slide1.xml"}
KIND = {"docx": "word", "pptx": "powerpoint"}
NAMES = {"docx": "Word", "pptx": "PowerPoint"}
_MEMORY_TEXT = re.compile(r"too large to open here \(it needs more than [\d,]+ MB of memory\)")
_BUSY = "The document reader is busy right now; try again in a moment."
_NOT_STARTED = "The document reader could not start here; restart VAF, or ask an administrator."


@pytest.fixture(autouse=True)
def _workers_on(monkeypatch):
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "auto")
    monkeypatch.setattr(workbook_pool, "MIN_WORKER_MEMORY_MB", 16)
    monkeypatch.setattr("vaf.core.memory_admission.host_mem_available_mb", lambda: 64_000)


# ---- the files -------------------------------------------------------------------------------

def _png(seed: int) -> bytes:
    import struct
    import zlib
    rng = random.Random(seed)
    raw = b"".join(b"\0" + rng.randbytes(24 * 3) for _ in range(20))

    def chunk(name, data):
        return (struct.pack(">I", len(data)) + name + data
                + struct.pack(">I", zlib.crc32(name + data)))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 24, 20, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def _letter() -> bytes:
    """One of everything the model tells apart."""
    from docx.enum.section import WD_SECTION
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK, WD_COLOR_INDEX
    from docx.oxml import parse_xml
    from docx.shared import Inches, Pt, RGBColor
    d = docx.Document()
    d.add_heading("Title & <b>", 0)
    for level in (1, 2, 3, 4):
        d.add_heading(f"Heading {level} \"quoted\" 'x'", level)
    for style in ("List Bullet", "List Bullet 2", "List Number", "Intense Quote"):
        d.add_paragraph(f"Grüße 日本 😀 {style}", style=style)
    p = d.add_paragraph("left ")
    run = p.add_run("red")
    run.font.color.rgb, run.font.size = RGBColor(255, 0, 0), Pt(17)
    run.font.highlight_color, run.underline = WD_COLOR_INDEX.YELLOW, True
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.keep_with_next = p.paragraph_format.page_break_before = True
    d.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
    for seed in (1, 2, 1):
        d.add_picture(io.BytesIO(_png(seed)))
    d.paragraphs[-1].add_run("caption")
    t = d.add_table(12, 4, style="Table Grid")
    for i, row in enumerate(t.rows):
        for j, cell in enumerate(row.cells):
            cell.text = f" {i},{j} & "
    t.cell(0, 0).merge(t.cell(0, 2))
    t.cell(1, 1).merge(t.cell(4, 1))
    t.cell(2, 3).add_table(2, 2).cell(0, 0).text = "nested"
    for _ in range(6):
        d.add_table(1, 2).cell(0, 1).text = "one more"
    d.sections[0].header.paragraphs[0].text = "Header"
    d.sections[0].footer.paragraphs[0].text = "Footer"
    second = d.add_section(WD_SECTION.CONTINUOUS)
    second.left_margin, second.header.is_linked_to_previous = Inches(2), False
    second.header.paragraphs[0].text = "Header 2"
    d.add_paragraph("after the section")
    d.add_section(WD_SECTION.ODD_PAGE)
    body = d.element.body
    body.insert(3, parse_xml(f"<w:sdt {W_NS}><w:sdtContent><w:p><w:r><w:t>unsupported</w:t></w:r>"
                             "</w:p></w:sdtContent></w:sdt>"))
    # Styles the document has not, and a paragraph that names a character style.
    body.insert(5, parse_xml(
        f'<w:p {W_NS}><w:pPr><w:pStyle w:val="NoSuch"/></w:pPr><w:ins w:id="1" w:author="Alice">'
        '<w:r><w:t>new</w:t></w:r></w:ins><w:r><w:rPr><w:rStyle w:val="Nope"/></w:rPr>'
        "<w:t>x</w:t><w:tab/><w:br/></w:r></w:p>"))
    body.insert(6, parse_xml(f'<w:p {W_NS}><w:pPr><w:pStyle w:val="Strong"/></w:pPr><w:r><w:rPr>'
                             '<w:rStyle w:val="Strong"/></w:rPr><w:t>typed</w:t></w:r></w:p>'))
    return saved(d)


def _deck(slides: int, *, rich: bool) -> bytes:
    from pptx.util import Inches
    p = pptx.Presentation()
    for i in range(slides):
        s = p.slides.add_slide(p.slide_layouts[1 if rich and i % 2 else 6])
        s.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.text = (
            f"Slide text {i} & <x>\nGrüße 日本 😀")
        if rich:
            s.shapes.add_table(2, 2, Inches(1), Inches(3), Inches(4), Inches(1))
    return saved(p)


def _with_body(kind: str, xml: str) -> bytes:
    """An empty document, or a deck of one slide, with ``xml`` in its body."""
    if kind == "docx":
        return rewrite(saved(docx.Document()), {MAIN[kind]: replace(
            b"<w:body>", b"<w:body>" + xml.encode())})
    return rewrite(_deck(1, rich=False), {MAIN[kind]: replace(
        b"</p:spTree>", xml.encode() + b"</p:spTree>")})


def _wide(rows: int, span: int) -> str:
    return ("<w:tbl><w:tblPr/><w:tblGrid><w:gridCol/></w:tblGrid>"
            + f'<w:tr><w:tc><w:tcPr><w:gridSpan w:val="{span}"/></w:tcPr><w:p><w:r><w:t>x</w:t>'
              "</w:r></w:p></w:tc></w:tr>" * rows + "</w:tbl>")


@pytest.fixture(scope="module")
def files():
    one_shape = ('<p:sp><p:nvSpPr><p:cNvPr id="{0}" name="s"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
                 "<p:spPr/><p:txBody><a:bodyPr/><a:p><a:r><a:t>x</a:t></a:r></a:p></p:txBody></p:sp>")
    return {
        "letter.docx": _letter(),
        "empty.docx": saved(docx.Document()),
        "rich.pptx": _deck(54, rich=True),
        "plain.pptx": _deck(3, rich=False),
        "empty.pptx": saved(pptx.Presentation()),
        "costly.docx": _with_body("docx", _wide(1, 20_000_000)),
        "costly.pptx": _with_body("pptx", "".join(map(one_shape.format, range(10, 60_010)))),
    }


@pytest.fixture
def put(tree, files):  # noqa: F811
    """Writes one of ``files`` (or the bytes given) where the test account may open it."""
    def write(name, data=None):
        target = tree["own"].with_name(name)
        target.write_bytes(files[name] if data is None else data)
        return target
    return write


# ---- the surfaces ----------------------------------------------------------------------------

def _read_file(target):
    from vaf.tools.filesystem import ReadFileTool
    return ReadFileTool()._read(path=str(target), user_scope_id=TENANT)


def _librarian(target):
    from vaf.tools.librarian import LibrarianTool
    return LibrarianTool()._read_file(target, True)


def _facade(target):
    try:
        return vaf.document_text(target, queue_key=TENANT).text
    except (OfficeFileUnreadable, fair_queue.QueueBusy, vaf.ReaderUnavailable) as e:
        return str(e)


def _answered(route, target, **kwargs):
    from fastapi import HTTPException
    try:
        answer = asyncio.run(route(_request(TENANT), str(target), **kwargs))
    except HTTPException as refused:
        assert isinstance(refused.detail, str), refused.detail
        return refused.detail
    return answer.body.decode("utf-8")


def _as_html(target):
    from vaf.harness import web_server
    return _answered(web_server.get_file_as_html, target)


def _as_model(target):
    from vaf.harness import web_server
    return _answered(web_server.get_file_as_docx_model, target)


def _upload(target):
    import base64

    from vaf.harness import web_server
    entry = {"name": target.name, "data": base64.b64encode(target.read_bytes()).decode("ascii"),
             "mimeType": "application/octet-stream"}
    (shown,) = asyncio.run(web_server.process_files_to_sidebar_list([entry], user_scope_id=TENANT))
    # The page, or what stands for a file that has none.
    return shown.get("htmlContent") or shown["content"]


def _losses(target):
    from vaf.harness import web_server
    return ",".join(web_server._office_loss_report(target, TENANT))


SURFACES = {"read_file": _read_file, "librarian": _librarian, "facade": _facade,
            "as_html": _as_html, "model": _as_model, "upload": _upload, "loss": _losses}
_EACH = [(name, kind) for name in SURFACES for kind in KIND if (name, kind) != ("model", "pptx")]


@pytest.fixture
def no_preview(monkeypatch):
    """No PDF preview: an upload falls back to the simple layout."""
    from vaf.harness import web_server
    monkeypatch.setattr(web_server, "_office_to_pdf_via_gotenberg", lambda *a, **k: None)
    monkeypatch.setattr(web_server, "_docx_to_pdf_via_libreoffice", lambda *a, **k: None)


# ---- nothing is parsed here ------------------------------------------------------------------

def test_only_the_reader_opens_a_document():
    """MUTATION: `open_word` back in vaf/tools/filesystem.py - red."""
    openers = {"open_word", "open_powerpoint"}
    allowed = {"vaf/core/office_package.py", "vaf/core/office_convert.py"}
    found = set()
    for path in (REPO / "vaf").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_bytes())):
            names = {getattr(node, "id", None), getattr(node, "attr", None)}
            if isinstance(node, ast.ImportFrom):
                names |= {alias.name for alias in node.names}
            if names & openers:
                found.add(path.relative_to(REPO).as_posix())
    assert found <= allowed, found - allowed


@pytest.mark.parametrize("surface, kind", _EACH)
def test_neither_library_runs_in_the_calling_process(put, monkeypatch, no_preview, surface, kind):
    """MUTATION: convert here when the worker is on - red."""
    def here(*args, **kwargs):
        raise AssertionError("opened in the calling process")

    workers = _Workers(monkeypatch)
    monkeypatch.setattr(docx, "Document", here)
    monkeypatch.setattr(pptx, "Presentation", here)
    target = put("letter.docx" if kind == "docx" else "rich.pptx")
    shown = SURFACES[surface](target)
    wanted = {"loss": {"docx": "tracked_changes", "pptx": "layout"}[kind]}.get(
        surface, {"docx": "after the section", "pptx": "Slide text 1"}[kind])
    assert wanted in shown, shown[:300]
    # An upload is read for its text and for its page.
    assert [w.kind for w in workers.started] == [KIND[kind]] * (2 if surface == "upload" else 1)


@pytest.mark.parametrize("kind, library", [("docx", "docx"), ("pptx", "pptx")])
def test_a_documents_worker_holds_only_its_reader(put, monkeypatch, kind, library):
    """Its handshake names every module of VAF it has loaded, and the library's file and
    version; a workbook's is pinned in tests/test_workbook_worker.py. MUTATIONS: import the
    config in the worker - red; import the workbook model for every kind - red."""
    seen, real = [], workbook_pool._Worker._handshake

    def handshake(worker, message, cpu_s):
        seen.append(message["ready"])
        return real(worker, message, cpu_s)

    monkeypatch.setattr(workbook_pool._Worker, "_handshake", handshake)
    vaf.document_text(put("empty." + kind))
    (ready,) = seen
    word = {"vaf.core.docx_import", "vaf.core.docx_native_model"}
    assert set(ready["modules"]) == {
        "vaf", "vaf.version", "vaf.core", "vaf.core.workbook_worker", "vaf.core.office_package",
        "vaf.core.office_convert"} | (word if kind == "docx" else set())
    assert set(ready) == {"vaf_file", "library_file", "library_version", "pid", "isolated",
                          "modules", "usage"}
    module = sys.modules[library]
    assert (ready["library_file"], ready["library_version"]) == (module.__file__,
                                                                 module.__version__)


@pytest.mark.parametrize("module, name", [(docx, "__file__"), (docx, "__version__"),
                                          (office_package, "__file__")],
                         ids=["library_file", "library_version", "vaf_file"])
def test_a_worker_with_another_library_gets_no_byte(put, monkeypatch, module, name):
    """MUTATION: leave a field out of `_document_identity` - red."""
    monkeypatch.setattr(module, name, "elsewhere")
    writes, write = [], workbook_pool.write_frame
    monkeypatch.setattr(workbook_pool, "write_frame",
                        lambda fh, frame: writes.append(frame) or write(fh, frame))
    target = put("letter.docx")
    with pytest.raises(vaf.ReaderUnavailable, match="the document reader could not start here"):
        vaf.document_text(target)
    assert target.read_bytes() not in writes and _running() == 0


@pytest.mark.parametrize("kind", ["docx", "pptx"])
def test_a_document_is_read_without_openpyxl(tmp_path, files, kind):
    """In both processes. MUTATIONS: import openpyxl in `_worker_env` or in the worker for every
    kind - red."""
    site = tmp_path / "blocked"
    site.mkdir()
    (site / "openpyxl.py").write_text("raise ImportError('not installed here')", encoding="utf-8")
    target = tmp_path / f"a.{kind}"
    target.write_bytes(files["letter.docx" if kind == "docx" else "rich.pptx"])
    code = ("import sys, vaf\n"
            "t = vaf.document_text(sys.argv[1])\n"
            "assert 'openpyxl' not in sys.modules, 'openpyxl'\n"
            "assert not [m for m in sys.modules if m.split('.')[:2] in (['vaf', 'harness'],"
            " ['vaf', 'tray'], ['vaf', 'api'])]\n"
            "print(len(t.text), t.paragraphs, t.tables, t.slides)")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(site), str(REPO)])}
    done = subprocess.run([sys.executable, "-c", code, str(target)], env=env, cwd=tmp_path,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    here = vaf.document_text(target)
    assert done.stdout.split() == [str(n) for n in (len(here.text), here.paragraphs, here.tables,
                                                    here.slides)]


# ---- what costs too much ends in the worker --------------------------------------------------

@pytest.mark.parametrize("surface, kind", _EACH)
@pytest.mark.parametrize("limit", ["time", "memory"])
def test_a_costly_file_is_refused_and_this_process_stays_flat(put, monkeypatch, no_preview,
                                                              surface, kind, limit):
    """Refused in the words of the limit, the worker gone, its slot free. MUTATIONS: drop the
    deadline - red; the memory limit and the watch on it - red."""
    monkeypatch.setenv("VAF_WORKBOOK_WORKER_MEMORY_MB", "2048" if limit == "time" else "64")
    SURFACES[surface](put("empty." + kind))
    if limit == "time":
        # From the handshake on, so that a machine slow to start a process still starts it.
        real = workbook_pool._Worker._handshake

        def handshake(worker, message, cpu_s):
            real(worker, message, cpu_s)
            worker.timeout_s = 0.3
        monkeypatch.setattr(workbook_pool._Worker, "_handshake", handshake)
    target = put("costly." + kind)
    workers = _Workers(monkeypatch)
    rss = _Rss()
    try:
        out = _in_time(lambda: SURFACES[surface](target), 40)
    finally:
        grown = rss.stop()
    if "error" in out:
        raise out["error"]
    shown = out["value"]
    if surface == "loss":
        assert shown == "unreadable"
    elif limit == "time":
        assert "it takes longer than 0.3 s to read" in shown, shown[:300]
    else:
        assert _MEMORY_TEXT.search(shown), shown[:300]
    assert workers.started
    for worker in workers.started:
        _gone(worker)
    assert _running() == 0
    assert grown < target.stat().st_size + (48 << 20), grown >> 20


def test_a_text_over_its_limit_is_refused(monkeypatch):
    """Summed while it is collected, and a table row before it is joined. MUTATIONS: leave out the sum in `_Pieces.add` - red; the `room` for a row - red."""
    monkeypatch.setitem(office_convert.RESULT_LIMITS, "text", 3 << 20)
    monkeypatch.setitem(office_convert.RESULT_LIMITS, "html", 1 << 20)
    monkeypatch.setitem(office_convert.RESULT_LIMITS, "model", 1 << 20)
    many = docx.Document()
    for _ in range(40):
        many.add_paragraph("ä" * 50_000)
    data = saved(many)
    refused = {}
    for want in ("text", "html", "model"):
        try:
            office_convert._convert_local([data], "word", _ask(want))
        except OfficeFileUnreadable as e:
            refused[want] = (str(e), e.reason)
    assert refused == {
        "text": ("too large to open here (its text is over 3 MB)", "too_large"),
        "html": ("too large to open here (its text is over 1 MB)", "too_large"),
        "model": ("too large to open here (its model is over 1 MB)", "too_large")}

    joined = []
    monkeypatch.setattr(office_convert._Lines, "add", lambda self, text: joined.append(len(text)))
    wide = docx.Document()
    cell = wide.add_table(1, 1).cell(0, 0)
    cell.text = "y" * 1_000_000
    cell._tc.get_or_add_tcPr().get_or_add_gridSpan().val = 100
    with pytest.raises(OfficeFileUnreadable, match="its text is over 3 MB"):
        office_convert._convert_local([saved(wide)], "word", _ask("text"))
    assert max(joined) < 100, joined


def test_a_recursion_error_is_a_refusal():
    """MUTATION: let the RecursionError through - red."""
    rows = "".join('<w:tr><w:tc><w:tcPr><w:vMerge/></w:tcPr><w:p/></w:tc></w:tr>'
                   for _ in range(300)).replace("<w:vMerge/>", '<w:vMerge w:val="restart"/>', 1)
    data = _with_body("docx", "<w:tbl><w:tblPr/><w:tblGrid><w:gridCol/></w:tblGrid>" + rows
                      + "</w:tbl>")
    office_convert._convert_local([data], "word", _ask("html"))
    # A lower limit than Python's own keeps the test short.
    limit, depth = sys.getrecursionlimit(), len(inspect.stack(0))
    sys.setrecursionlimit(depth + 250)
    try:
        with pytest.raises(OfficeFileUnreadable) as refused:
            office_convert._convert_local([data], "word", _ask("html"))
    finally:
        sys.setrecursionlimit(limit)
    assert refused.value.reason == "too_large" and "too deep" in str(refused.value)


# ---- one admission for the three kinds -------------------------------------------------------

def _book(tmp_path):
    wb = openpyxl.Workbook()
    wb.active["A1"] = "hello"
    target = tmp_path / "book.xlsx"
    target.write_bytes(saved(wb))
    return target


@pytest.mark.parametrize("waiting", ["document", "workbook"])
def test_documents_and_workbooks_share_the_slots(put, tmp_path, monkeypatch, waiting):
    """With one slot, a file of either kind waits for the other, and a request that waits or is
    refused has read no byte of its file. MUTATIONS: a queue of its own for documents - red;
    read the bytes before the lease - red."""
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "1")
    monkeypatch.setattr(workbook_pool, "WORKBOOK_WAIT_S", 0.2)
    letter, book = put("letter.docx"), _book(tmp_path)
    inside, go = threading.Event(), threading.Event()
    real, reads = workbook_pool._Worker.ask, []

    def ask(worker, *args, **kwargs):
        inside.set()
        assert go.wait(20)
        return real(worker, *args, **kwargs)

    data = office_package._PackageFile.data
    monkeypatch.setattr(office_package._PackageFile, "data",
                        lambda package: reads.append(1) or data(package))
    monkeypatch.setattr(workbook_pool._Worker, "ask", ask)
    first = (lambda: vaf.read_workbook(book)) if waiting == "document" else (
        lambda: vaf.document_text(letter))
    second = (lambda: vaf.document_text(letter)) if waiting == "document" else (
        lambda: vaf.read_workbook(book))
    done = []
    thread = threading.Thread(target=lambda: done.append(first()), daemon=True)
    thread.start()
    assert inside.wait(20)
    del reads[:]
    with pytest.raises(vaf.QueueBusy) as busy:
        second()
    assert reads == []
    # Whoever asked for a document is not told of a workbook.
    assert busy.value.resource == waiting
    go.set()
    thread.join(30)
    assert done and second()
    assert _running() == 0


def test_the_person_is_the_queue_key_on_every_surface(put, monkeypatch, no_preview):
    """MUTATION: leave out ``queue_key`` on any surface - red."""
    from vaf.tools.librarian import LibrarianTool
    keys, real = [], workbook_pool.convert_package

    def spy(source, kind, request, *, queue_key=None):
        keys.append(queue_key)
        return real(source, kind, request, queue_key=queue_key)

    monkeypatch.setattr(workbook_pool, "convert_package", spy)
    for name in ("letter.docx", "plain.pptx"):
        target = put(name)
        for surface in (_read_file, _facade, _as_html, _upload, _losses):
            surface(target)
        LibrarianTool()._read_file(target, True, queue_key=TENANT)
    _as_model(put("letter.docx"))
    assert len(keys) >= 11 and set(keys) == {TENANT}, keys


def test_a_missing_or_too_large_file_never_waits(put, monkeypatch):
    """MUTATION: open the file inside the lease - red."""
    monkeypatch.setattr(workbook_pool, "_queue", lambda: pytest.fail("asked for a turn"))
    target = put("letter.docx")
    with pytest.raises(FileNotFoundError):
        vaf.document_text(target.with_name("missing.docx"))
    monkeypatch.setattr(office_package, "OFFICE_OPEN_MAX_BYTES", 1_000)
    with pytest.raises(OfficeFileUnreadable) as refused:
        vaf.document_text(target)
    assert refused.value.reason == "too_large"


# ---- the results are the old ones ------------------------------------------------------------
# The conversions as they stood in the two tools and the web server, verbatim but for their
# names: the reference the moved ones are held to.

def _old_word_text(doc):
    content = []
    for para in doc.paragraphs:
        text = para.text.strip()
        if text:
            content.append(text)
    if doc.tables:
        content.append("\n--- Tables ---")
        for i, table in enumerate(doc.tables[:5], 1):
            content.append(f"\nTable {i}:")
            for row in table.rows[:10]:
                row_text = " | ".join([cell.text.strip() for cell in row.cells])
                if row_text:
                    content.append(row_text)
    return "\n".join(content)


def _old_deck_text(prs):
    content = []
    content.append(f"**Slides:** {len(prs.slides)}\n")
    for i, slide in enumerate(list(prs.slides)[:20], 1):
        content.append(f"\n--- Slide {i} ---")
        for shape in slide.shapes:
            if hasattr(shape, "text") and shape.text.strip():
                content.append(shape.text)
    if len(prs.slides) > 20:
        content.append(f"\n... ({len(prs.slides) - 20} more slides not shown)")
    return "\n".join(content)


def _old_word_html(doc):
    parts = []
    for para in doc.paragraphs:
        text = para.text.strip()
        if not text:
            continue
        style_name = (para.style.name or "").lower()
        if "heading 1" in style_name or para.style.name == "Title":
            parts.append(f"<h1>{html.escape(text)}</h1>")
        elif "heading 2" in style_name:
            parts.append(f"<h2>{html.escape(text)}</h2>")
        elif "heading 3" in style_name:
            parts.append(f"<h3>{html.escape(text)}</h3>")
        else:
            parts.append(f"<p>{html.escape(text)}</p>")
    for table in doc.tables:
        parts.append("<table border=\"1\" cellpadding=\"4\" cellspacing=\"0\">")
        for row in table.rows:
            parts.append("<tr>")
            for cell in row.cells:
                parts.append(f"<td>{html.escape(cell.text.strip())}</td>")
            parts.append("</tr>")
        parts.append("</table>")
    return "".join(parts) if parts else "<p></p>"


def _old_deck_html(prs):
    parts = []
    for i, slide in enumerate(list(prs.slides)[:50], 1):
        parts.append(f"<h2>Slide {i}</h2>")
        for shape in slide.shapes:
            if hasattr(shape, "text") and shape.text.strip():
                parts.append(f"<p>{html.escape(shape.text.strip())}</p>")
    return "".join(parts) if parts else "<p></p>"


def _old_model(doc, title, path):
    """Without the style lookup's memory, and written as the route's JSON answer wrote it."""
    from starlette.responses import JSONResponse
    return JSONResponse(docx_import._native_model(doc, title, path).to_dict()).body.decode("utf-8")


def _old_deck_losses(prs):
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    reasons = []
    slides = list(prs.slides)
    if len(slides) > 50:
        reasons.append("too_large")
    for slide in slides:
        shapes = list(slide.shapes)
        if any(s.shape_type != MSO_SHAPE_TYPE.TEXT_BOX for s in shapes):
            reasons.append("non_text_shapes")
        if len(shapes) > 2 or any(s.is_placeholder for s in shapes):
            reasons.append("layout")
    return sorted(set(reasons))


def _old(kind: str, want: str, data: bytes):
    doc = (open_word if kind == "word" else open_powerpoint)(io.BytesIO(data))
    if want == "model":
        return _old_model(doc, "a title", "/a/path.docx")
    return {("word", "text"): _old_word_text, ("word", "html"): _old_word_html,
            ("powerpoint", "text"): _old_deck_text,
            ("powerpoint", "html"): _old_deck_html}[kind, want](doc)


def _ask(want, losses=False) -> dict:
    return {"want": want, "losses": losses, "title": "a title", "path": "/a/path.docx"}


def _without_ids(model: str) -> str:
    """A warning's id is made with `hash`, which differs from process to process."""
    return re.sub(r'"id":"warning-(\w+)-\d+"', r'"id":"warning-\1"', model)


@pytest.mark.parametrize("workers", ["auto", "0"])
@pytest.mark.parametrize("name", ["letter.docx", "empty.docx", "rich.pptx", "plain.pptx",
                                  "empty.pptx"])
def test_every_result_is_the_one_of_before(put, files, monkeypatch, name, workers):
    """Through the worker and, with ``workbook_workers`` 0, in this process. MUTATIONS: look a
    style up without its type - red; the tables before the paragraphs - red; refuse with the
    workers off - red."""
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", workers)
    started = _Workers(monkeypatch).started
    kind, target = KIND[name.rsplit(".", 1)[1]], put(name)
    for want in ("text", "html", "model"):
        if (kind, want) == ("powerpoint", "model"):
            continue
        got = convert(target, kind, want=want, title="a title", model_path="/a/path.docx")
        assert _without_ids(got.data.decode("utf-8")) == _without_ids(_old(kind, want,
                                                                           files[name])), want
        assert got.losses == ()
    assert bool(started) == (workers == "auto")


def test_the_tools_show_the_text_as_before(put, files):
    """Header and body, in both tools. MUTATION: count the tables shown instead of all - red."""
    letter, deck = put("letter.docx"), put("rich.pptx")
    doc = open_word(io.BytesIO(files["letter.docx"]))
    word = (f"### Word Document: letter.docx\n**Paragraphs:** {len(doc.paragraphs)}\n"
            f"**Tables:** {len(doc.tables)}\n\n{_old_word_text(doc)}")
    slides = "### PowerPoint: rich.pptx\n" + _old_deck_text(
        open_powerpoint(io.BytesIO(files["rich.pptx"])))
    assert len(doc.tables) > 5
    for surface in (_read_file, _librarian):
        assert surface(letter) == word and surface(deck) == slides


def test_the_routes_send_the_result_as_before(put, files):
    """The page's frame, the model as the framework's own JSON answer writes it, its title and
    path from the file a link leads to, and the headers. MUTATION: escape the model's letters -
    red."""
    from vaf.harness import web_server as ws
    letter = put("letter.docx")
    page = asyncio.run(ws.get_file_as_html(_request(TENANT), str(letter)))
    assert page.body.decode("utf-8") == (
        '<!DOCTYPE html><html><head><meta charset="utf-8"/></head><body>'
        + _old_word_html(open_word(letter)) + "</body></html>")
    link = letter.with_name("link.docx")
    names = [letter]
    try:
        link.symlink_to(letter)
        names.append(link)
    except OSError:
        pass  # Windows without the right to make one
    real = Path(os.path.realpath(letter))
    for name in names:
        answer = asyncio.run(ws.get_file_as_docx_model(_request(TENANT), str(name)))
        assert answer.headers["content-type"] == "application/json"
        assert _without_ids(answer.body.decode("utf-8")) == _without_ids(
            _old_model(open_word(letter), real.stem, str(real)))
        assert answer.headers["X-VAF-Revision"]
        assert json.loads(answer.headers["X-VAF-Loss"]) == [
            "content_left_out", "table_layout", "tracked_changes", "unsupported_block"]


def test_a_large_table_opens_in_the_editor_within_the_limits(put, monkeypatch):
    """10,000 rows of 8 cells, under the default settings, each style looked up once.
    MUTATION: drop the memo - red."""
    from copy import deepcopy

    from docx.styles.styles import Styles
    d = docx.Document()
    d.add_paragraph("intro")
    table = d.add_table(1, 8, style="Table Grid")
    for cell in table.rows[0].cells:
        cell.text = "cell"
    first = table.rows[0]._tr
    for _ in range(9_999):
        table._tbl.append(deepcopy(first))
    target = put("table.docx", saved(d))
    assert not [k for k in os.environ if k.startswith("VAF_WORKBOOK_WORKER_")]
    got = convert(target, "word", want="model", losses=True)
    model = json.loads(got.data)
    assert len(model["sections"][0]["blocks"][1]["rows"]) == 10_000 and got.losses == ()

    asked, real = [], Styles.get_by_id
    monkeypatch.setattr(Styles, "get_by_id",
                        lambda self, style_id, style_type: (
                            asked.append((style_id, style_type))
                            or real(self, style_id, style_type)))
    small = docx.Document()
    for i in range(200):
        small.add_paragraph("x", style=("Heading 1", "Normal", "Quote")[i % 3]).add_run("y")
    del asked[:]
    office_convert._convert_local([saved(small)], "word", _ask("model", True))
    assert asked and len(asked) == len(set(asked)), len(asked)


@pytest.mark.parametrize("name, route", [("letter.docx", "_as_html"), ("letter.docx", "_as_model"),
                                         ("rich.pptx", "_as_html")])
def test_opening_in_the_editor_is_one_request(put, monkeypatch, name, route):
    """MUTATION: ask for the losses on their own - red."""
    workers, asked = _Workers(monkeypatch), []
    real = workbook_pool._Worker.ask
    monkeypatch.setattr(workbook_pool._Worker, "ask", lambda worker, *a, **k: (
        asked.append(1) or real(worker, *a, **k)))
    globals()[route](put(name))
    assert len(workers.started) == len(asked) == 1


# ---- busy, or not startable ------------------------------------------------------------------

@pytest.fixture(params=["busy", "not_started"])
def down(request, monkeypatch):
    """The reader without a free slot, or unable to start; yields the sentence the editor
    shows."""
    if request.param == "busy":
        monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "1")
        monkeypatch.setattr(workbook_pool, "WORKBOOK_WAIT_S", 0.1)
        held = workbook_pool._queue().lease("someone else", deadline_s=5)
        yield "reader_busy", _BUSY
        held.release()
        return

    def fail(*args, **kwargs):
        raise OSError("no more processes")
    monkeypatch.setattr(workbook_pool.subprocess, "Popen", fail)
    yield "reader_unavailable", _NOT_STARTED


def test_the_editors_routes_say_the_reader_is_down_and_write_nothing(put, down):
    """Never "cannot be read", which would turn the save into a copy. MUTATIONS: swallow
    `QueueBusy` or `ReaderUnavailable` in the loss report - red; send an object on a load
    route - red."""
    from fastapi import HTTPException

    from vaf.harness import web_server as ws
    code, sentence = down
    from vaf.core.file_revision import edit_copy_path
    letter, deck = put("empty.docx"), put("plain.pptx")
    for target in (letter, deck):
        edit_copy_path(target).write_bytes(b"the copy the person works in")
    before = {p: p.read_bytes() for p in letter.parent.iterdir()}
    for route, target in ((ws.get_file_as_html, letter), (ws.get_file_as_html, deck),
                          (ws.get_file_as_docx_model, letter)):
        with pytest.raises(HTTPException) as refused:
            asyncio.run(route(_request(TENANT), str(target)))
        assert (refused.value.status_code, refused.value.detail) == (503, sentence)
    from vaf.core.file_revision import revision_of
    for route, body in (
            (ws.save_file_as_docx_native, ws.FileSaveDocxNativeRequest(
                path=str(letter), document={"title": "x", "sections": []},
                base_revision=revision_of(letter))),
            (ws.save_file_as_pptx, ws.FileSaveRequest(
                path=str(deck), content="<h2>x</h2>", base_revision=revision_of(deck)))):
        with pytest.raises(HTTPException) as refused:
            asyncio.run(route(body, _request(TENANT, path="/api/file/save")))
        assert (refused.value.status_code, refused.value.detail) == (
            503, {"code": code, "message": sentence})
    assert {p: p.read_bytes() for p in letter.parent.iterdir()} == before


def test_the_tools_and_the_upload_never_call_a_file_unreadable_for_it(put, down, no_preview):
    """MUTATION: answer "not a valid Word file" for any failure - red."""
    from vaf.core.workbook_pool import _NOT_STARTED as words
    for name in ("letter.docx", "plain.pptx"):
        target = put(name)
        for surface in (_read_file, _librarian, _facade, _upload):
            shown = html.unescape(surface(target))
            assert "not a valid" not in shown and "workbook" not in shown, shown
            assert "document" in shown and ("busy" in shown if down[0] == "reader_busy" else
                                            "could not start" in shown), shown
            assert str(target.parent) not in shown
    assert "workbook reader" in words


def test_a_copy_the_person_asked_for_is_written_while_the_reader_is_down(put, down):
    """It goes beside the file whatever a save in place would lose, so nothing has to be judged
    first. MUTATION: ask for the losses of a copy as well - red."""
    from vaf.core.file_revision import revision_of
    from vaf.harness import web_server as ws
    letter = put("empty.docx")
    before = letter.read_bytes()
    out = asyncio.run(ws.save_file_as_docx_native(ws.FileSaveDocxNativeRequest(
        path=str(letter), document={"title": "x", "sections": []},
        base_revision=revision_of(letter), as_copy=True), _request(TENANT, path="/api/file/save")))
    assert Path(out["path"]) != letter and Path(out["path"]).exists()
    assert letter.read_bytes() == before


# ---- what a save would lose ------------------------------------------------------------------

def test_the_loss_report_names_what_is_lost(put, files):
    """An unsupported block and a picture without its data by their own names, a table in a table
    cell by that of what the model leaves out; only what cannot be read is "unreadable". MUTATION: read a warning's ``kind`` - red."""
    d = docx.Document()
    d.add_picture(io.BytesIO(_png(3)))
    no_data = rewrite(saved(d), {"word/media/image1.png": lambda data: b""})
    assert _losses(put("picture.docx", no_data)) == "image_data_missing"
    assert _losses(put("letter.docx")) == (
        "content_left_out,table_layout,tracked_changes,unsupported_block")
    commented = rewrite(files["empty.docx"], {}, add={"word/comments.xml": b"<c/>"})
    assert _losses(put("commented.docx", commented)) == "comments"
    assert _losses(put("broken.docx", b"nothing")) == "unreadable"
    assert _losses(put("empty.docx")) == ""
    for name in ("rich.pptx", "plain.pptx", "empty.pptx"):
        assert _losses(put(name)) == ",".join(_old_deck_losses(
            open_powerpoint(io.BytesIO(files[name]))))


def test_every_loss_has_words_in_the_editor():
    """The banner shows a code it has no words for as the code itself. MUTATION: a code without
    a catalogue key - red. That all languages have the key is the parity test's part."""
    words = json.loads((Path(__file__).resolve().parents[1] / "web/messages/en.json").read_text(
        encoding="utf-8"))["editorFile"]
    codes = {code for kind in office_convert.LOSS_CODES.values() for code in kind}
    assert {f"loss_{code}" for code in codes | {office_convert.UNREADABLE}} <= set(words)


_CHANGE = 'w:id="1" w:author="Alice"'
_RUN = "<w:r><w:t>words</w:t></w:r>"


@pytest.mark.parametrize("body, lost", [
    (f"<w:p><w:ins {_CHANGE}>{_RUN}</w:ins></w:p>", ["tracked_changes"]),
    (f"<w:p><w:del {_CHANGE}><w:r><w:delText>words</w:delText></w:r></w:del></w:p>",
     ["tracked_changes"]),
    (f"<w:p><w:moveFrom {_CHANGE}>{_RUN}</w:moveFrom></w:p>", ["tracked_changes"]),
    (f"<w:p><w:moveTo {_CHANGE}>{_RUN}</w:moveTo></w:p>", ["tracked_changes"]),
    (f"<w:p><w:ins\n{_CHANGE}>{_RUN}</w:ins></w:p>", ["tracked_changes"]),
    (f'<w:p><v:ins xmlns:v="{W_NS[9:-1]}" v:id="1" v:author="Alice">{_RUN}</v:ins></w:p>',
     ["tracked_changes"]),
    (f"<w:p><!-- <w:ins {_CHANGE}/> -->{_RUN}</w:p>", []),
    (f'<w:p>{_RUN}<x:ins xmlns:x="urn:other"/></w:p>', []),
], ids=["inserted", "deleted", "moved_from", "moved_to", "line_break", "prefix", "comment",
        "other_namespace"])
def test_every_tracked_change_counts_as_lost(body, lost):
    """The model has no place for the text inside one, moved text included. Read from the
    parsed document, so how the XML is written does not matter. MUTATIONS: leave out the moves
    - red; search the bytes for a tag - red."""
    fields, _ = office_convert._convert_local([_with_body("docx", body)], "word",
                                              _ask(None, True))
    assert fields["losses"] == lost


_PLACES = ("header", "footer", "first_page_header", "first_page_footer", "even_page_header")
_TRACKED_RUNS = {
    "inserted": f"<w:ins {_CHANGE}>{_RUN}</w:ins>",
    "deleted": f"<w:del {_CHANGE}><w:r><w:delText>words</w:delText></w:r></w:del>",
    "moved_from": f"<w:moveFrom {_CHANGE}>{_RUN}</w:moveFrom>",
    "moved_to": f"<w:moveTo {_CHANGE}>{_RUN}</w:moveTo>",
}


def _headed(place: str = "", runs: str = _RUN, *, first=False, even=False) -> bytes:
    """A document whose ``place`` (a header or footer of its section) holds ``runs``."""
    from docx.oxml import parse_xml
    d = docx.Document()
    d.add_paragraph("body")
    section = d.sections[0]
    section.different_first_page_header_footer = first
    d.settings.odd_and_even_pages_header_footer = even
    if place:
        part = getattr(section, place)
        part.is_linked_to_previous = False
        part._element.append(parse_xml(f"<w:p {W_NS}>{runs}</w:p>"))
    return saved(d)


def _word_losses(data: bytes) -> list:
    return office_convert._convert_local([data], "word", _ask(None, True))[0]["losses"]


@pytest.mark.parametrize("place", _PLACES)
@pytest.mark.parametrize("change", list(_TRACKED_RUNS))
def test_a_tracked_change_in_a_header_or_footer_counts_as_lost(place, change):
    """The model holds no text of one, there as little as in the body. MUTATIONS: ask the body
    only - red; the headers only - red."""
    assert "tracked_changes" in _word_losses(_headed(place, _TRACKED_RUNS[change]))
    assert "tracked_changes" not in _word_losses(_headed(place))


@pytest.mark.parametrize("place", ["header", "footer"])
def test_an_ordinary_header_or_footer_is_kept_and_reported_as_nothing(place):
    """MUTATION: report every header - red."""
    from vaf.core.docx_export import render_native_docx
    data = _headed(place)
    assert _word_losses(data) == []
    again = docx.Document(io.BytesIO(render_native_docx(
        docx_import._native_model(docx.Document(io.BytesIO(data)), "", "x.docx"))))
    assert "words" in [p.text for p in getattr(again.sections[0], place).paragraphs]


@pytest.mark.parametrize("data, lost", [
    (_headed("first_page_header", first=True), True),
    (_headed("first_page_footer", first=True), True),
    (_headed("even_page_header", even=True), True),
    (_headed("even_page_footer", even=True), True),
    (_headed("first_page_header"), True),
    (_headed("even_page_header"), True),
    (_headed("header", first=True), True),
    (_headed("footer", even=True), True),
    (_headed("first_page_header", "<w:r><w:drawing/></w:r>", first=True), True),
    (_headed("first_page_header", '<w:r><w:tab/><w:t xml:space="preserve"> </w:t></w:r>', first=True),
     False),
    (_headed(first=True, even=True), False),
], ids=["first_header", "first_footer", "even_header", "even_footer", "first_switched_off",
        "even_switched_off", "cover_page_without_the_header", "even_pages_without_the_footer", "picture", "blank",
        "nothing_anywhere"])
def test_headers_of_their_own_on_first_or_even_pages_count_as_lost(data, lost):
    """The model has one header and one footer per section: after a save such a page shows the
    ordinary one, or nothing. MUTATIONS: leave out the even pages - red; leave out the page
    whose own is empty - red; count an empty paragraph - red."""
    assert _word_losses(data) == (["first_or_even_headers"] if lost else [])


def test_a_later_section_continues_the_ordinary_header():
    """Section two has no header of its own and leaves it out on its first page only. MUTATION:
    forget the header of the section before - red."""
    d = docx.Document()
    d.sections[0].header.paragraphs[0].text = "words"
    d.add_section().different_first_page_header_footer = True
    assert _word_losses(saved(d)) == ["first_or_even_headers"]


@pytest.mark.parametrize("data", [
    _headed("header", _TRACKED_RUNS["inserted"]), _headed("first_page_header", first=True),
], ids=["tracked", "first_page"])
def test_a_save_that_would_drop_a_header_goes_to_a_copy(put, data):
    """Through the editor's own load and save routes. MUTATION: drop the header check - red."""
    from vaf.harness import web_server as ws
    original = put("headed.docx", data)
    loaded = asyncio.run(ws.get_file_as_docx_model(_request(TENANT), str(original)))
    out = asyncio.run(ws.save_file_as_docx_native(ws.FileSaveDocxNativeRequest(
        path=str(original), document=json.loads(loaded.body),
        base_revision=loaded.headers["X-VAF-Revision"]), _request(TENANT)))
    assert out["redirected"] is True and original.read_bytes() == data


_NS = (W_NS + ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
       ' xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
       ' xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"'
       ' xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
       ' xmlns:v="urn:schemas-microsoft-com:vml"')
# A paragraph's children the model does not take, each around `{0}`.
_OUTSIDE = {
    "link": '<w:hyperlink r:id="rId900">{0}</w:hyperlink>',
    "content_control": "<w:sdt><w:sdtContent>{0}</w:sdtContent></w:sdt>",
    "simple_field": '<w:fldSimple w:instr=" DATE ">{0}</w:fldSimple>',
    "smart_tag": '<w:smartTag w:element="place">{0}</w:smartTag>',
    "text_box": "<w:r><w:drawing><w:txbxContent><w:p>{0}</w:p></w:txbxContent></w:drawing></w:r>",
    "alternative": "<w:r><mc:AlternateContent><mc:Choice><w:p>{0}</w:p></mc:Choice></mc:AlternateContent></w:r>",
    "old_shape": "<w:r><w:pict><v:textbox><w:txbxContent><w:p>{0}</w:p></w:txbxContent></v:textbox></w:pict></w:r>",
}
_WORDLESS = {
    "page_number": '<w:fldSimple w:instr=" PAGE "/>',
    "field_in_runs": '<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText> PAGE </w:instrText>'
                     '</w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>',
    "footnote": '<w:r><w:footnoteReference w:id="2"/></w:r>',
    "symbol": '<w:r><w:sym w:font="Wingdings" w:char="F04A"/></w:r>',
    "formula": "<m:oMath><m:r><m:t>x</m:t></m:r></m:oMath>",
    "shape": "<w:r><w:drawing/></w:r>",
    "cut_text": "<w:r><w:t>a<!-- x -->b</w:t></w:r>",
}
_NESTED = "<w:tbl><w:tblPr/><w:tblGrid><w:gridCol/></w:tblGrid><w:tr><w:tc>{0}</w:tc></w:tr></w:tbl>"


def _document(body: str = "", header: str = "", footer: str = "", pictures: tuple = ()) -> bytes:
    """A document with this XML in its body and its ordinary header and footer. ``pictures`` of
    seeds are there as rId101, rId102 and so on, for the body and for the header."""
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml import parse_xml
    d = docx.Document()
    section = d.sections[0]
    for part, xml in ((section.header, header), (section.footer, footer)):
        if xml:
            part.is_linked_to_previous = False
            for child in list(part._element):
                part._element.remove(child)
            part._element.extend(parse_xml(f"<w:x {_NS}>{xml}</w:x>"))
    for block in list(parse_xml(f"<w:x {_NS}>{body}</w:x>")):
        d.element.body.insert(len(d.element.body) - 1, block)
    for place in [d.part] + ([section.header.part] if header else []):
        for n, seed in enumerate(pictures, 1):
            image = d.part.package.get_or_add_image_part(io.BytesIO(_png(seed)))
            place.rels.add_relationship(RT.IMAGE, image, f"rId{100 + n}")
    return saved(d)


def _picture(number: int) -> str:
    return f'<w:r><w:drawing><a:blip r:embed="rId{100 + number}"/></w:drawing></w:r>'


def _cell(xml: str, props: str = "") -> str:
    return _NESTED.format(f"<w:tcPr>{props}</w:tcPr>{xml}<w:p/>")


_PLACE = {"body": lambda xml: {"body": f"<w:p>{_RUN}{xml}</w:p>"},
          "cell": lambda xml: {"body": _cell(f"<w:p>{_RUN}{xml}</w:p>")},
          "header": lambda xml: {"header": f"<w:p>{_RUN}{xml}</w:p>"},
          "footer": lambda xml: {"footer": f"<w:p>{_RUN}{xml}</w:p>"}}


@pytest.mark.parametrize("place", list(_PLACE))
@pytest.mark.parametrize("name", [*_OUTSIDE, *_WORDLESS])
def test_what_the_model_leaves_out_of_a_paragraph_counts_as_lost(place, name):
    """MUTATIONS: ask the text only - red; the header only - red; leave out the cells - red;
    count only the runs of a paragraph - red."""
    xml = _OUTSIDE[name].format(_RUN) if name in _OUTSIDE else _WORDLESS[name]
    assert _word_losses(_document(**_PLACE[place](xml))) == ["content_left_out"]


@pytest.mark.parametrize("content", [
    {"header": _cell(f"<w:p>{_RUN}</w:p>")}, {"footer": _cell(f"<w:p>{_RUN}</w:p>")},
    {"body": _cell(_cell(f"<w:p>{_RUN}</w:p>"))},
    {"body": _cell(f"<w:p>{_RUN}</w:p>", '<w:gridSpan w:val="0"/>')},
    {"header": f"<w:sdt><w:sdtContent><w:p>{_RUN}</w:p></w:sdtContent></w:sdt>"},
    {"header": f"<w:p>{_picture(1)}</w:p>", "pictures": (1,)},
    {"body": _cell(f"<w:p>{_picture(1)}</w:p>"), "pictures": (1,)},
    {"body": f"<w:p>{_OUTSIDE['link'].format(_picture(1))}</w:p>", "pictures": (1,)},
], ids=["table_in_a_header", "table_in_a_footer", "table_in_a_cell", "cell_of_no_width",
        "control_in_a_header", "picture_in_a_header", "picture_in_a_cell", "picture_in_a_link"])
def test_a_table_or_picture_the_model_leaves_out_counts_as_lost(content):
    """MUTATIONS: ask a header for its paragraphs only - red; take a picture anywhere - red."""
    assert _word_losses(_document(**content)) == ["content_left_out"]


def _table(*rows: str) -> str:
    grid = "<w:gridCol/>" * 3
    return f"<w:tbl><w:tblPr/><w:tblGrid>{grid}</w:tblGrid>{''.join(rows)}</w:tbl>"


def _row(*props: str, before: str = "") -> str:
    cells = "".join(f"<w:tc><w:tcPr>{p}</w:tcPr><w:p>{_RUN}</w:p></w:tc>" for p in props)
    return f"<w:tr><w:trPr>{before}</w:trPr>{cells}</w:tr>"


_SPAN, _DOWN = '<w:gridSpan w:val="3"/>', '<w:vMerge w:val="restart"/>'


@pytest.mark.parametrize("rows, codes", [
    ((_row(_SPAN), _row("", "", "")), ["table_layout"]),
    ((_row(_DOWN, "", ""), _row("", "", "")), ["table_layout"]),
    ((_row(_DOWN, "", "").replace(_RUN, ""), _row("<w:vMerge/>", "", "").replace(_RUN, "")), ["table_layout"]),
    ((_row('<w:hMerge w:val="restart"/>', "<w:hMerge/>", ""),), ["table_layout"]),
    ((_row("", "", before='<w:gridBefore w:val="1"/>'), _row("", "", "")), ["table_layout"]),
    # What a cell holds below the merge is not shown at all.
    ((_row(_DOWN, "", ""), _row("<w:vMerge/>", "", "")), ["content_left_out", "table_layout"]),
    # Each text keeps its place in these, and the former width of a changed cell is no merge.
    ((_row(""), _row("", "", ""), _row("", "", "", "")), []),
    ((_row("", "", before='<w:gridAfter w:val="1"/>'), _row("", "", "")), []),
    ((_row("", "", before='<w:gridBefore w:val="0"/>'),), []),
    ((_row('<w:gridSpan w:val="1"/><w:tcPrChange w:id="1" w:author="a"><w:tcPr>' + _SPAN
           + "</w:tcPr></w:tcPrChange>", ""),), []),
], ids=["across", "down", "down_empty", "across_old", "starts_right", "text_below", "short_rows", "ends_early",
        "starts_left", "former_width"])
def test_a_table_that_is_no_plain_grid_counts_as_lost(rows, codes):
    """MEASURED: a cell merged over three places came back as three cells with its text, and after
    an edit the new amount stood beside the old one. MUTATIONS: look at one of the four kinds
    less - red; count the former properties too - red."""
    assert _word_losses(_document(_table(*rows))) == codes


def test_a_merged_cell_edited_in_the_editor_never_reaches_the_original(put):
    """Through the editor's own load and save routes, the first cell changed as the page does.
    MUTATION: leave the table check out - red."""
    from vaf.harness import web_server as ws
    data = _document(_table(_row(_SPAN), _row("", "", "")))
    original = put("invoice.docx", data)
    loaded = asyncio.run(ws.get_file_as_docx_model(_request(TENANT), str(original)))
    model = json.loads(loaded.body)
    table = next(b for b in model["sections"][0]["blocks"] if b["type"] == "table")
    table["rows"][0]["cells"][0]["paragraphs"][0]["runs"][0]["text"] = "Total 2000 EUR"
    out = asyncio.run(ws.save_file_as_docx_native(ws.FileSaveDocxNativeRequest(
        path=str(original), document=model, base_revision=loaded.headers["X-VAF-Revision"]),
        _request(TENANT)))
    assert out["redirected"] is True and original.read_bytes() == data


def test_a_document_the_model_takes_whole_reports_nothing():
    """Text, tabs, breaks and a hyphen in the text, a cell, the header and the footer, a picture in the text, a bookmark, and an empty link and content control.
    MUTATION: count any element that is not a run - red."""
    full = ('<w:p><w:pPr><w:keepNext/></w:pPr><w:bookmarkStart w:id="1" w:name="x"/><!-- note -->'
            '<w:r><w:rPr><w:b/></w:rPr><w:t>a</w:t><w:noBreakHyphen/><w:tab/><w:br/><w:softHyphen/>'
            '<w:lastRenderedPageBreak/></w:r><w:bookmarkEnd w:id="1"/><w:proofErr w:type="spellEnd"/>'
            '<w:hyperlink r:id="rId900"><w:r><w:t> </w:t></w:r></w:hyperlink>'
            "<w:sdt><w:sdtPr/><w:sdtContent/></w:sdt></w:p>")
    table = _table(f"<w:tr><w:tc><w:tcPr/>{full}</w:tc></w:tr>")
    data = _document(f"{full}{table}<w:p>{_picture(1)}</w:p>", full, full, (1,))
    assert _word_losses(data) == []


@pytest.mark.parametrize("name", ["link", "content_control", "simple_field", "table"])
def test_a_save_that_would_drop_text_goes_to_a_copy(put, name):
    """Through the editor's own load and save routes; the text stands in the original as before.
    MUTATION: leave the check out - red."""
    from vaf.harness import web_server as ws
    data = _document(**({"header": _cell(f"<w:p>{_RUN}</w:p>")} if name == "table"
                        else _PLACE["body"](_OUTSIDE[name].format(_RUN))))
    original = put("linked.docx", data)
    loaded = asyncio.run(ws.get_file_as_docx_model(_request(TENANT), str(original)))
    assert json.loads(loaded.headers["X-VAF-Loss"]) == ["content_left_out"]
    out = asyncio.run(ws.save_file_as_docx_native(ws.FileSaveDocxNativeRequest(
        path=str(original), document=json.loads(loaded.body),
        base_revision=loaded.headers["X-VAF-Revision"]), _request(TENANT)))
    assert out["redirected"] is True and original.read_bytes() == data


def _fuzz_words(rng) -> tuple:
    """(a document, the words and pictures drawn into it, whether all stand where the model
    takes them, whether a table of the text is more than a plain grid)."""
    import base64
    marks, whole, merged, in_text = [], True, False, True

    def word():
        marks.append(f"W{len(marks)}Z")
        return f"<w:r><w:t>{marks[-1]}</w:t></w:r>"

    def paragraph(place, depth=0):
        nonlocal whole
        out = ""
        for _ in range(rng.randrange(1, 4)):
            draw = rng.random()
            if draw < outside and depth < 3:
                whole = False
                inner = word() if rng.random() < 0.7 else paragraph("cell", depth + 1)[5:-6]
                out += rng.choice(list(_OUTSIDE.values())).format(inner)
            elif draw > 0.93:
                number = rng.randrange(1, 4)
                marks.append(base64.b64encode(pictures[number - 1]).decode())
                whole = whole and place == "body"
                out += _picture(number)
            else:
                out += word()
        return f"<w:p>{out}</w:p>"

    def table(place, depth=0):
        nonlocal whole, merged
        rows, above, merging = "", 0, rng.random() < 0.3
        for _ in range(rng.randrange(1, 4)):
            cells = ""
            before = 1 if merging and rng.random() < 0.1 else 0
            merged = merged or bool(before and in_text)
            for _ in range(2):
                merge = merging and rng.random() < 0.3 and above
                span = 0 if rng.random() < outside / 4 else 2 if merging and rng.random() < 0.2 else 1
                merged = merged or bool(merging and in_text)
                inner = "<w:p/>" if merge and rng.random() < 0.7 else paragraph("cell")
                whole = whole and place == "body" and not (inner != "<w:p/>" and (merge or not span))
                if depth < 2 and rng.random() < outside / 2:
                    whole, inner = False, table("cell", depth + 1) + inner
                props = "<w:vMerge/>" if merge else '<w:vMerge w:val="restart"/>' if merging else ""
                cells += f'<w:tc><w:tcPr><w:gridSpan w:val="{span}"/>{props}</w:tcPr>{inner}</w:tc>'
            above, rows = 1, rows + f'<w:tr><w:trPr><w:gridBefore w:val="{before}"/></w:trPr>{cells}</w:tr>'
        grid = "<w:gridCol/><w:gridCol/>"
        return f"<w:tbl><w:tblPr/><w:tblGrid>{grid}</w:tblGrid>{rows}</w:tbl>"

    outside = rng.choice([0, 0, 0.1, 0.4])
    pictures = [_png(seed) for seed in (1, 2, 3)]
    body = "".join(paragraph("body") if rng.random() < 0.7 else table("body")
                   for _ in range(rng.randrange(1, 5)))
    in_text = False
    around = [("" if rng.random() < 0.5 else paragraph(place) if rng.random() > outside / 2
               else table(place)) for place in ("header", "footer")]
    return _document(body, *around, (1, 2, 3)), marks, whole, merged


def _fuzz_left_out(seed: int, draws: int) -> tuple:
    rng, wrong, clean = random.Random(seed), [], 0
    for _ in range(draws):
        data, marks, whole, merged = _fuzz_words(rng)
        try:
            fields, pieces = office_convert._convert_local([data], "word", _ask("model", True))
        except OfficeFileUnreadable:  # a merge below a cell of no width: the editor shows nothing
            continue
        model = b"".join(pieces).decode("utf-8")
        missing = [mark for mark in marks if mark not in model]
        clean += whole and not merged
        twice = [mark for mark in marks if mark.startswith("W") and model.count(mark) > 1]
        expected = ["content_left_out"] * (not whole) + ["table_layout"] * merged
        if list(fields["losses"]) != expected or ((missing or twice) and not fields["losses"]):
            wrong.append((fields["losses"], whole, missing[:3], data))
    return wrong, clean


def test_fuzz_every_word_is_in_the_model_or_counts_as_lost():
    """Words and pictures drawn into links, controls, fields, boxes, nested and merged tables,
    headers and footers: none is missing from the model, or in it twice, without a report, and
    a document the model takes whole reports nothing."""
    wrong, clean = _fuzz_left_out(924, 150)
    assert not wrong, [w[:3] for w in wrong[:3]]
    assert 30 < clean < 120


def test_a_loss_that_cannot_be_judged_still_shows_the_file(monkeypatch, files):
    """Except when the memory ran out. MUTATION: let the error through - red; answer
    "unreadable" for a memory failure - red."""
    def fail(error):
        def raising(*args):
            raise error
        return raising

    for kind, name, judge in (("word", "letter.docx", "_package_losses"),
                              ("powerpoint", "plain.pptx", "_powerpoint_losses")):
        with monkeypatch.context() as patch:
            patch.setattr(office_convert, judge, fail(KeyError("x")))
            fields, pieces = office_convert._convert_local([files[name]], kind,
                                                           _ask("html", True))
            assert fields["losses"] == ["unreadable"] and b"".join(pieces).decode() == _old(
                kind, "html", files[name])
            patch.setattr(office_convert, judge, fail(MemoryError()))
            with pytest.raises(MemoryError):
                office_convert._convert_local([files[name]], kind, _ask("html", True))


# ---- the refusals ----------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["docx", "pptx"])
def test_the_openers_words_reach_every_surface(put, files, no_preview, kind):
    """A password, the format before 2007, another kind of file, a damaged one: the words the
    checks in front give, unchanged, and no path. MUTATIONS: read the bytes with the workbook
    reader's own words - red; a workbook's words for every kind - red."""
    ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(600)
    other = files["plain.pptx" if kind == "docx" else "empty.docx"]
    cases = {"locked": ole + "EncryptedPackage".encode("utf-16-le") + bytes(600),
             "old": ole + bytes(600), "other": other, "damaged": b"PK\x03\x04 no more"}
    opener = open_word if kind == "docx" else open_powerpoint
    for name, data in cases.items():
        with pytest.raises(OfficeFileUnreadable) as refused:
            opener(io.BytesIO(data))
        words = str(refused.value)
        assert NAMES[kind] in words and "Excel" not in words
        target = put(f"{name}.{kind}", data)
        for surface, shows in SURFACES.items():
            if surface == "loss" or (surface, kind) == ("model", "pptx"):
                continue
            shown = html.unescape(shows(target))
            assert words in shown, (name, surface, shown[:300])
            assert str(target.parent) not in shown and target.parent.name not in shown


def test_a_document_the_model_cannot_take_is_not_called_invalid(put):
    """It opened, its text and page are there, and only the model has no place for a value
    (an alignment python-docx does not know). The library's own words stay out. MUTATION:
    "not a valid Word file" for it - red."""
    target = put("aligned.docx", _with_body(
        "docx", '<w:p><w:pPr><w:jc w:val="nowhere"/></w:pPr><w:r><w:t>read me</w:t></w:r></w:p>'))
    assert "read me" in _facade(target) and "<p>read me</p>" in _as_html(target)
    assert _losses(target) == "unreadable"
    shown = _as_model(target)
    assert "a Word file with something in it that cannot be read here" in shown
    assert "nowhere" not in shown


@pytest.mark.parametrize("kind, message", [
    ("docx", "Error: Word document support not installed. Run: pip install python-docx"),
    ("pptx", "Error: PowerPoint support not installed. Run: pip install python-pptx")])
def test_a_missing_library_is_named_as_before(put, monkeypatch, kind, message):
    """Before the queue is asked. MUTATION: import it in the worker only - red."""
    target = put("empty." + kind)
    monkeypatch.setitem(sys.modules, kind, None)
    monkeypatch.setattr(workbook_pool, "_queue", lambda: pytest.fail("asked for a turn"))
    assert _read_file(target) == message
    assert _librarian(target) == message.replace("Error:", "[ERROR]")
    assert "upport not installed" in _as_html(target)


# ---- the answer is checked before it is handed on --------------------------------------------

class _Answers:
    """Stands in for a worker: gives ``answer`` and then ``frame``."""

    _answered_at = None

    def __init__(self, answer, frame):
        self.answer, self.frame, self.killed = answer, frame, None

    def ask(self, header, package=None, limit=0):
        return self.answer

    def raw_frame(self, limit):
        if len(self.frame) > limit:
            raise self.out_of_protocol()
        return self.frame

    def out_of_protocol(self):
        self.killed = "protocol"
        return workbook_pool.ReaderUnavailable("out of protocol")

    def end(self, *args, **kwargs):
        pass


def _handed_on(monkeypatch, answer, frame, *, kind="word", want="html", losses=True):
    """What `convert_package` makes of an answer: its result, or None for one refused as out
    of protocol."""
    worker = _Answers(answer, frame)
    monkeypatch.setattr(workbook_pool, "_start", lambda settings, cpu_s, kind: worker)
    try:
        out = workbook_pool.convert_package(b"x", kind, _ask(want, losses))
    except vaf.ReaderUnavailable:
        assert worker.killed == "protocol"
        return None
    assert worker.killed is None
    return out


def _fields(size, **changed) -> dict:
    return {"converted": {"paragraphs": 0, "tables": 0, "slides": 0, "losses": [], "size": size,
                          **changed}}


@pytest.mark.parametrize("name, answer, frame, want", [
    ("size", _fields(9), b"<p>a</p>", "html"),
    ("not_utf8", _fields(8), b"<p>\xff</p>", "html"),
    ("text_not_utf8", _fields(1), b"\xff", "text"),
    ("foreign_tag", _fields(8), b"<b>a</b>", "html"),
    ("attribute", _fields(20), b"<p onclick=x()>a</p>", "html"),
    ("table", _fields(31), b'<table border="1" id="x"></table>'[:31], "html"),
    ("letter_case", _fields(8), b"<p>a</P>", "html"),
    ("comment", _fields(8), b"<!--a-->", "html"),
    ("open_end", _fields(5), b"<p>a<", "html"),
    ("extra", {**_fields(8), "more": 1}, b"<p>a</p>", "html"),
    ("extra_field", _fields(8, more=1), b"<p>a</p>", "html"),
    ("unknown_code", _fields(8, losses=["everything"]), b"<p>a</p>", "html"),
    ("another_kinds_code", _fields(8, losses=["layout"]), b"<p>a</p>", "html"),
    ("twice", _fields(8, losses=["comments", "comments"]), b"<p>a</p>", "html"),
    ("not_alone", _fields(8, losses=["comments", "unreadable"]), b"<p>a</p>", "html"),
    ("code_type", _fields(8, losses=[["comments"]]), b"<p>a</p>", "html"),
    ("count_unasked", _fields(8, tables=1), b"<p>a</p>", "html"),
    ("count_negative", _fields(1, tables=-1), b"a", "text"),
    ("count_bool", _fields(1, tables=True), b"a", "text"),
    ("count_huge", _fields(1, paragraphs=10**7), b"a", "text"),
    ("slides_of_a_letter", _fields(1, slides=1), b"a", "text"),
    ("size_huge", _fields(10**12), b"a", "text"),
    ("model_start", _fields(2), b"{}", "model"),
    ("model_end", _fields(21), b'{"schema_version":1} ', "model"),
    ("something_for_nothing", _fields(1), b"a", None),
], ids=lambda value: value if isinstance(value, str) else "")
def test_an_answer_out_of_protocol_is_the_readers_failure(monkeypatch, name, answer, frame, want):
    """MUTATION: drop any one check of `_converted_ok`, `_result_ok` or `convert_package` -
    red."""
    assert _handed_on(monkeypatch, answer, frame, want=want) is None, name


def test_an_answer_in_protocol_is_handed_on(monkeypatch):
    table = b'<table border="1" cellpadding="4" cellspacing="0"><tr><td>&lt;</td></tr></table>'
    for answer, frame, want in ((_fields(len(table), losses=["comments"]), table, "html"),
                                (_fields(1, paragraphs=3, tables=1), b"<", "text"),
                                (_fields(20), b'{"schema_version":1}', "model"),
                                (_fields(0, losses=["unreadable"]), b"", None)):
        assert _handed_on(monkeypatch, answer, frame, want=want) == (answer["converted"], frame)
    assert _handed_on(monkeypatch, _fields(0, losses=["comments"]), b"", want=None,
                      losses=False) is None


def test_a_refusal_without_usable_words_gets_those_of_its_kind():
    """MUTATIONS: a workbook's words for every kind, here or in the
    worker - red."""
    worker = workbook_pool._Worker.__new__(workbook_pool._Worker)
    worker.memory_mb, worker.kind = 64, "powerpoint"
    said = {reason: str(worker._refused({"refused": {"reason": reason, "message": "a\nb",
                                                     "memory": False}}))
            for reason in OfficeFileUnreadable.REASONS}
    assert not [text for text in said.values() if "Excel" in text or "workbook" in text], said
    assert said["invalid"] == "not a valid PowerPoint file"
    assert "password" in said["encrypted"]
    # In the worker, an error that is no refusal: here a request it does not know.
    with pytest.raises(OfficeFileUnreadable, match="^not a valid Word file$"):
        workbook_pool._one_request("other", b"x", {}, 1_000, None, kind="word")


# ---- the peak --------------------------------------------------------------------------------

def test_the_model_is_written_out_an_entry_at_a_time(monkeypatch, files):
    """Pictures are in the package, in the document, in the model and in its JSON. The package
    is let go once it is read and each entry once it is written. MUTATIONS: keep the package -
    red; encode the model whole - red."""
    held = [files["letter.docx"]]
    real, left = docx_import._native_model, []

    def model(doc, title, path):
        left.append(len(held))
        made = real(doc, title, path)
        left.append(made)
        return made

    monkeypatch.setattr(docx_import, "_native_model", model)
    fields, pieces = office_convert._convert_local(held, "word", _ask("model"))
    assert left[0] == 0
    blocks = json.loads(b"".join(pieces))["sections"][0]["blocks"]
    assert len(blocks) > 10 and len(pieces) > len(blocks)
    assert left[1].sections == []


def test_the_document_is_let_go_before_its_model_is_written(monkeypatch, files):
    """And the package's bytes are shared, not copied, when it is opened. MUTATIONS: keep
    ``doc`` while the model is written - red; read the package into new bytes - red."""
    import weakref
    opened, alive = [], []
    real_open, real_encode = office_convert._open_word, office_convert._encode

    def opening(source):
        doc = real_open(source)
        opened.append(weakref.ref(doc.part))
        return doc

    def encode(*args):
        alive.append(opened[0]() is not None)
        return real_encode(*args)

    monkeypatch.setattr(office_convert, "_open_word", opening)
    monkeypatch.setattr(office_convert, "_encode", encode)
    office_convert._convert_local([files["letter.docx"]], "word", _ask("model", True),
                                  in_worker=True)
    assert len(alive) > 10 and not any(alive)

    data = b"x" * (3 << 20)      # larger than one read, which would hand back the same object
    assert office_package._package_bytes(io.BytesIO(data), len(data)).getvalue() is data


# ---- fuzz ------------------------------------------------------------------------------------

def _shape_ok(answer, frame, kind, want, losses) -> bool:
    """The protocol of a converted file, written down a second time."""
    if type(answer) is not dict or list(answer) != ["converted"]:
        return False
    c = answer["converted"]
    if type(c) is not dict or sorted(c) != ["losses", "paragraphs", "size", "slides", "tables"]:
        return False
    if any(type(c[k]) is not int or c[k] < 0 for k in ("paragraphs", "size", "slides", "tables")):
        return False
    zero = {"paragraphs", "tables", "slides"}
    if want == "text":
        zero -= {"slides"} if kind == "powerpoint" else {"paragraphs", "tables"}
    if any(c[k] for k in zero) or max(c["paragraphs"], c["tables"], c["slides"]) > 4_000_000:
        return False
    codes = c["losses"]
    if type(codes) is not list:
        return False
    if codes and not losses:
        return False
    if codes != ["unreadable"]:
        known = {"word": ["comments", "content_left_out", "first_or_even_headers",
                          "image_data_missing", "table_layout", "tracked_changes", "unsupported_block"],
                 "powerpoint": ["layout", "non_text_shapes", "too_large"]}[kind]
        if codes != [k for k in known if k in codes]:
            return False
    if want is None:
        return c["size"] == 0
    if c["size"] != len(frame):
        return False
    if want == "model":
        return frame[:18] == b'{"schema_version":' and frame[-1:] == b"}"
    try:
        text = frame.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return want == "text" or _own_tags_only(text)


class _Tags(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.foreign, self.seen, self.ends = False, 0, 0

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            wanted = '<table border="1" cellpadding="4" cellspacing="0">'
        else:
            wanted = f"<{tag}>" if tag in _TAGS else None
        self.seen += 1
        self.foreign |= self.get_starttag_text() != wanted

    def handle_startendtag(self, tag, attrs):
        self.foreign = True

    def handle_endtag(self, tag):
        self.seen += 1
        self.ends += 1
        self.foreign |= tag not in _TAGS | {"table"}

    def handle_comment(self, data):
        self.foreign = True

    handle_decl = handle_pi = unknown_decl = handle_comment


_TAGS = {"h1", "h2", "h3", "p", "tr", "td"}


def _own_tags_only(text: str) -> bool:
    parser = _Tags()
    parser.feed(text)
    parser.close()
    # And no "<" that opened none, since the renderer escapes every one, and every end tag to
    # the letter, which the parser hands over in small letters.
    return (not parser.foreign and parser.seen == text.count("<")
            and parser.ends == sum(text.count(f"</{tag}>") for tag in _TAGS | {"table"}))


def _fuzz_answers(rng, draws: int, monkeypatch) -> tuple:
    """(answers handed on, those the second reading of the protocol judges otherwise)."""
    odd = [None, True, -1, 1.0, "1", [], {}, 10**7, 10**12, float("nan")]
    codes = ["comments", "content_left_out", "table_layout", "tracked_changes", "unsupported_block", "layout",
             "non_text_shapes", "too_large", "unreadable", "other", 7, None]
    accepted, wrong = 0, []
    for _ in range(draws):
        kind = rng.choice(["word", "powerpoint"])
        want = rng.choice(["text", "html", "model", None] if kind == "word" else
                          ["text", "html", None])
        losses = rng.random() < 0.6
        frame = {"model": b'{"schema_version":1,"x":"\xc3\xa4"}', "text": "ä < b".encode(),
                 "html": b"<h2>a</h2><p>&lt;</p>", None: b""}[want]
        counted = {"word": ("paragraphs", "tables"), "powerpoint": ("slides",)}[kind]
        c = {name: rng.randrange(50) if want == "text" and name in counted else 0
             for name in ("paragraphs", "tables", "slides")}
        c["losses"] = sorted(rng.sample(codes[:4] if kind == "word" else codes[4:7],
                                        rng.randrange(3))) if losses else []
        c["size"] = len(frame)
        answer = {"converted": c}
        for _ in range(rng.choice([0, 0, 1, 1, 2])):
            act = rng.randrange(8)
            if act == 0:
                c[rng.choice(sorted(c))] = rng.choice(odd)
            elif act == 1:
                c["losses"] = [rng.choice(codes) for _ in range(rng.randrange(4))]
            elif act == 2:
                c.pop(rng.choice(sorted(c)))
            elif act == 3:
                (answer if rng.random() < 0.5 else c)["more"] = rng.choice(odd)
            elif act == 4:
                answer = {"converted": rng.choice(odd)}
            elif act == 5 and frame:
                at = rng.randrange(len(frame))
                frame = frame[:at] + bytes([rng.randrange(256)]) + frame[at + 1:]
            elif act == 6:
                frame = frame[:rng.randrange(len(frame) + 1)]
                if "size" in c and rng.random() < 0.7:
                    c["size"] = len(frame)
            elif act == 7:
                answer = rng.choice([{}, {"text": "x"}, {"converted": c, "refused": 1}])
            if not c:
                break
        try:
            out = _handed_on(monkeypatch, answer, frame, kind=kind, want=want, losses=losses)
        except Exception as e:  # any other exception than the reader's failure is a finding
            wrong.append((answer, frame, repr(e)))
            continue
        accepted += out is not None
        if (out is not None) != _shape_ok(answer, frame, kind, want, losses):
            wrong.append((kind, want, losses, answer, frame))
    return accepted, wrong


def test_fuzz_the_answer_frames(monkeypatch):
    accepted, wrong = _fuzz_answers(random.Random(914), 2_000, monkeypatch)
    assert not wrong, wrong[:3]
    assert 400 < accepted < 1_600


def _fuzz_html(rng, draws: int) -> tuple:
    """(texts passed, those `html.parser` finds a foreign tag in; the renderer's own that did
    not pass)."""
    bits = ["<p>", "</p>", "<h1>", "</h3>", "<h4>", "<tr>", "<td>", "</td>", "</table>", "<table>",
            '<table border="1" cellpadding="4" cellspacing="0">', "<td >", "</p >", "<P>", "<p/>",
            '<table border="1" cellpadding="4" cellspacing="0"/>', "<", "</", "<!--", "-->", "<!x>",
            "<?x>", "<![CDATA[", "]]>", "a", "ä", " ", "&lt;", "&", '"', "<script>", "<p\n>",
            "<p\x00>", "<a href=x>", "<td onclick='x'>", "\u2028", "<p", "h1>", "\x00", "<\u212a>"]
    passed, wrong = 0, []
    for _ in range(draws):
        if rng.random() < 0.3:
            text = "".join(f"<{tag}>{html.escape(''.join(rng.choices(bits, k=4)))}</{tag}>"
                           for tag in rng.choices(sorted(_TAGS), k=3))
            if not workbook_pool._result_ok(text.encode("utf-8"), "html"):
                wrong.append(("its own", text))
            continue
        weights = [12] * 7 + [1, 12, 1, 12] + [1] * (len(bits) - 11)
        text = "".join(rng.choices(bits, weights, k=rng.randrange(1, 9)))
        if workbook_pool._result_ok(text.encode("utf-8"), "html"):
            passed += 1
            if not _own_tags_only(text):
                wrong.append(("foreign", text))
    return passed, wrong


def test_fuzz_the_html_check():
    """Whatever passes holds none but the renderer's tags for an HTML parser, and what the
    renderer writes passes."""
    passed, wrong = _fuzz_html(random.Random(915), 2_000)
    assert not wrong, wrong[:3]
    assert passed > 200


def test_the_html_check_takes_the_largest_page():
    """30 MB of tags, and a text of 32 MB with a foreign end, are judged to the last
    byte."""
    assert workbook_pool._result_ok(b"<p>" * (10 << 20), "html")
    assert workbook_pool._result_ok(b"<p>" + b"a" * (32 << 20) + b"<", "html") is False


def _fuzz_document(rng) -> bytes:
    """A small Word document whose styles, merges, tables and sections are drawn."""
    ids = ["Normal", "Heading1", "Heading2", "Title", "Strong", "TableGrid", "NoSuch",
           "ListBullet", "ListNumber", "", "DefaultParagraphFont", "TableNormal"]

    def run():
        style = f'<w:rStyle w:val="{rng.choice(ids)}"/>' if rng.random() < 0.3 else ""
        marks = "".join(m for m in ("<w:b/>", '<w:i w:val="0"/>', '<w:u w:val="single"/>',
                                    '<w:color w:val="FF0000"/>', '<w:sz w:val="23"/>',
                                    '<w:rFonts w:ascii="Arial"/>', '<w:highlight w:val="red"/>')
                        if rng.random() < 0.15)
        text = rng.choice(["", " ", "a & b", "<ä>", "日本 😀", " x\u00a0"])
        extra = rng.choice([""] * 6 + ["<w:tab/>", "<w:br/>", '<w:br w:type="page"/>'])
        return (f'<w:r><w:rPr>{style}{marks}</w:rPr><w:t xml:space="preserve">'
                f"{html.escape(text)}</w:t>{extra}</w:r>")

    def paragraph(section=False):
        props = f'<w:pStyle w:val="{rng.choice(ids)}"/>' if rng.random() < 0.6 else ""
        if rng.random() < 0.1:
            props += '<w:numPr><w:ilvl w:val="1"/><w:numId w:val="2"/></w:numPr>'
        if rng.random() < 0.1:
            props += '<w:jc w:val="center"/>'
        if section:
            props += f'<w:sectPr><w:type w:val="{rng.choice(["nextPage", "continuous"])}"/></w:sectPr>'
        runs = "".join(run() for _ in range(rng.randrange(4)))
        if rng.random() < 0.05:
            runs = f'<w:ins w:id="3" w:author="Bob">{runs}</w:ins>'
        return f"<w:p><w:pPr>{props}</w:pPr>{runs}</w:p>"

    def table(depth=0):
        rows = ""
        for _ in range(rng.randrange(1, 13)):
            cells = ""
            for _ in range(rng.randrange(1, 4)):
                props = f'<w:gridSpan w:val="{rng.choice([1, 2, 3, 0])}"/>' \
                    if rng.random() < 0.2 else ""
                if rng.random() < 0.2:
                    props += rng.choice(["<w:vMerge/>", '<w:vMerge w:val="restart"/>'])
                inner = table(1) if depth == 0 and rng.random() < 0.05 else ""
                cells += f"<w:tc><w:tcPr>{props}</w:tcPr>{inner}{paragraph()}</w:tc>"
            before = '<w:trPr><w:gridBefore w:val="1"/></w:trPr>' if rng.random() < 0.05 else ""
            rows += f"<w:tr>{before}{cells}</w:tr>"
        grid = "<w:gridCol/>" * rng.randrange(1, 5)
        style = f'<w:tblStyle w:val="{rng.choice(ids)}"/>' if rng.random() < 0.7 else ""
        return f"<w:tbl><w:tblPr>{style}</w:tblPr><w:tblGrid>{grid}</w:tblGrid>{rows}</w:tbl>"

    blocks = []
    for _ in range(rng.randrange(8)):
        draw = rng.random()
        blocks.append(paragraph(section=draw < 0.08) if draw < 0.65 else table() if draw < 0.93
                      else f"<w:sdt><w:sdtContent>{paragraph()}</w:sdtContent></w:sdt>")
    edits = {MAIN["docx"]: replace(b"<w:body>", b"<w:body>" + "".join(blocks).encode("utf-8"))}
    if rng.random() < 0.3:
        # A document without a default paragraph style.
        edits["word/styles.xml"] = lambda xml: xml.replace(b'w:default="1"', b"", 1)
    return rewrite(_EMPTY, edits)


_EMPTY = saved(docx.Document())


def _outcome(call) -> tuple:
    try:
        return "result", call()
    except RecursionError:
        return "refused", None
    except Exception:
        return "refused", None


def _fuzz_documents(rng, draws: int, old=_old) -> tuple:
    refused, wrong = 0, []
    for _ in range(draws):
        data = _fuzz_document(rng)
        for want in ("text", "html", "model"):
            def new():
                fields, pieces = office_convert._convert_local([data], "word", _ask(want))
                assert fields["size"] == sum(map(len, pieces))
                return b"".join(pieces).decode("utf-8")
            before, after = _outcome(lambda: old("word", want, data)), _outcome(new)
            refused += after[0] == "refused"
            if before != after:
                wrong.append((want, before, after, data))
    return refused, wrong


def test_fuzz_the_conversions_against_the_ones_before():
    refused, wrong = _fuzz_documents(random.Random(916), 200)
    assert not wrong, [(w[0], str(w[1])[:300], str(w[2])[:300]) for w in wrong[:2]]
    assert refused < 300
