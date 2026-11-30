# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Building .xlsx packages for the workbook tests: saved by openpyxl, then rewritten part by
part, so a test can plant exactly the bytes it is about (a cached value, a bomb, an entity,
a moved sheet) without a spreadsheet program."""
from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path

MAIN_NS = b"http://schemas.openxmlformats.org/spreadsheetml/2006/main"
SHEET1 = "xl/worksheets/sheet1.xml"


def saved(workbook) -> bytes:
    buf = io.BytesIO()
    workbook.save(buf)
    return buf.getvalue()


def rewrite(data: bytes, edits=None, add=None) -> bytes:
    """``data`` with each part named in ``edits`` passed through its function (None drops
    the part) and the parts of ``add`` appended."""
    edits = edits or {}
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, \
            zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            part = src.read(info.filename)
            if info.filename in edits:
                if edits[info.filename] is None:
                    continue
                part = edits[info.filename](part)
            dst.writestr(info.filename, part)
        for name, part in (add or {}).items():
            dst.writestr(name, part)
    return out.getvalue()


def replace(old: bytes, new: bytes):
    def edit(part: bytes) -> bytes:
        assert old in part, (old, part[:400])
        return part.replace(old, new, 1)
    return edit


def cache_value(data: bytes, ref: str, value: str, part: str = SHEET1) -> bytes:
    """Give the formula cell ``ref`` the cached value ``value``, as a calculating program
    writes it; openpyxl saves a formula with an empty <v>."""
    def edit(xml: bytes) -> bytes:
        pattern = rb'(<c r="' + ref.encode() + rb'"[^>]*>\s*<f>[^<]*</f>)\s*<v\s*(?:/>|>\s*</v>)'
        new, count = re.subn(pattern, rb"\1<v>" + value.encode() + rb"</v>", xml)
        assert count == 1, xml[:600]
        return new
    return rewrite(data, {part: edit})


def with_shared_strings(data: bytes, text: bytes = b"hello", doctype: bytes = b"") -> bytes:
    """openpyxl writes text inline; this moves cell A1's text into a sharedStrings part, the
    way Excel stores it, with ``doctype`` in front of that part."""
    sst = (doctype + b'<sst xmlns="' + MAIN_NS + b'" count="1" uniqueCount="1"><si><t>'
           + text + b"</t></si></sst>")
    return rewrite(data, {
        SHEET1: lambda xml: re.sub(rb'<c r="A1" t="inlineStr"><is><t>[^<]*</t></is></c>',
                                   rb'<c r="A1" t="s"><v>0</v></c>', xml, count=1),
        "[Content_Types].xml": replace(
            b"</Types>",
            b'<Override PartName="/xl/sharedStrings.xml" ContentType="application/'
            b'vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/></Types>'),
        "xl/_rels/workbook.xml.rels": replace(
            b"</Relationships>",
            b'<Relationship Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            b'relationships/sharedStrings" Target="sharedStrings.xml" Id="rId90"/>'
            b"</Relationships>"),
    }, add={"xl/sharedStrings.xml": sst})


# One run of rich text as Excel and LibreOffice write it into the shared strings: a format of
# six properties, then its text.
RICH_RUN = (b'<r><rPr><b val="true"/><sz val="10"/><color rgb="FF000000"/><rFont val="Arial"/>'
            b'<family val="2"/><charset val="1"/></rPr><t xml:space="preserve">%s</t></r>')


def rich_text_rows(rows: int, runs: int = 2) -> bytes:
    """A sheet of ``rows`` rows saved the way Excel and LibreOffice save rich text: column A
    a shared string of ``runs`` formatted runs, a different one per row, column B a number."""
    import openpyxl
    wb = openpyxl.Workbook()
    wb.active["A1"] = "x"
    cells = b"".join(b'<row r="%d"><c r="A%d" t="s"><v>%d</v></c><c r="B%d"><v>%d</v></c></row>'
                     % (r, r, r - 1, r, r * 7) for r in range(1, rows + 1))
    strings = b"".join(b"<si>" + b"".join(RICH_RUN % (b"part %d of row %d " % (k, r))
                                          for k in range(runs)) + b"</si>"
                       for r in range(1, rows + 1))
    return rewrite(with_shared_strings(saved(wb)), {
        SHEET1: lambda _: (b'<worksheet xmlns="' + MAIN_NS + b'"><sheetData>' + cells
                           + b"</sheetData></worksheet>"),
        "xl/sharedStrings.xml": lambda _: (b'<sst xmlns="' + MAIN_NS + b'" count="%d" '
                                           b'uniqueCount="%d">' % (rows, rows) + strings
                                           + b"</sst>")})


def billion_laughs() -> bytes:
    levels = [b'<!ENTITY lol0 "lol">']
    for k in range(1, 10):
        levels.append(b'<!ENTITY lol%d "%s">' % (k, (b"&lol%d;" % (k - 1)) * 10))
    return b"<!DOCTYPE lolz [" + b"".join(levels) + b"]>"


def external_entity(path) -> bytes:
    return (b'<!DOCTYPE x [<!ENTITY ext SYSTEM "' + path.resolve().as_uri().encode()
            + b'">]>')


def inline_string_bomb(openpyxl, size: int) -> bytes:
    """A small package whose sheet holds one inline string of ``size`` bytes: it compresses
    to a few kilobytes and unpacks to ``size``."""
    wb = openpyxl.Workbook()
    wb.active["A1"] = "x"
    return rewrite(saved(wb), {SHEET1: replace(b"<t>x</t>", b"<t>" + b"A" * size + b"</t>")})


def grid(openpyxl, rows: int, cols: int) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in range(1, rows + 1):
        for c in range(1, cols + 1):
            ws.cell(row=r, column=c, value=r * c)
    return saved(wb)


# The attributes LibreOffice writes on every row.
LIBREOFFICE_ROW = (b' customFormat="false" ht="12.8" hidden="false" customHeight="false" '
                   b'outlineLevel="0" collapsed="false"')


def libreoffice_rows(openpyxl, rows: int, cols: int = 2) -> bytes:
    """A sheet of ``rows`` rows in the shape LibreOffice saves: its seven attributes on every
    row, a style and a type on every cell, drawn numbers (so no ratio refuses it)."""
    import random
    rng = random.Random(rows * 31 + cols)
    letters = [chr(ord("A") + k) for k in range(cols)]
    body = b"".join(
        b'<row r="%d"' % r + LIBREOFFICE_ROW + b">" + b"".join(
            b'<c r="%s%d" s="0" t="n"><v>%d</v></c>' % (letter.encode(), r,
                                                        rng.randrange(10 ** 9))
            for letter in letters) + b"</row>"
        for r in range(1, rows + 1))
    wb = openpyxl.Workbook()
    wb.active["A1"] = 1
    return rewrite(saved(wb), {SHEET1: lambda _: b'<worksheet xmlns="' + MAIN_NS
                               + b'"><sheetData>' + body + b"</sheetData></worksheet>"})


def _held_row(tags: int, attributes: int, seed: int, name: bytes = b"x:row",
              declare: bytes = b' xmlns:x="urn:x"') -> bytes:
    """One element openpyxl's reader keeps whole: ``tags`` empty ``v`` tags of ``attributes``
    two-digit attributes each, values drawn so the package does not compress away."""
    import random
    rng = random.Random(seed)
    tag = lambda: b"<v" + b"".join(b' a%d="%02d"' % (k, rng.randrange(100))  # noqa: E731
                                   for k in range(attributes)) + b"/>"
    return b"<" + name + declare + b">" + b"".join(tag() for _ in range(tags)) + b"</" + name + b">"


def foreign_rows(openpyxl, rows: int = 16, tags: int = 58, attributes: int = 3_400) -> bytes:
    """A sheet whose rows are in a foreign namespace, which openpyxl's worksheet reader never
    frees: each holds just under the inspection's token cap per row, so the pre-filter admits
    the file and the load keeps every attribute (16 rows, 10.7 MB: +285 MB in ``read``)."""
    body = b"".join(_held_row(tags, attributes, r) for r in range(rows))
    wb = openpyxl.Workbook()
    wb.active["A1"] = 1
    return rewrite(saved(wb), {SHEET1: lambda _: b'<worksheet xmlns="' + MAIN_NS
                               + b'"><sheetData><row r="1"><c r="A1"><v>1</v></c></row>'
                               + body + b"</sheetData></worksheet>"})


def held_rows_in_content_types(openpyxl, rows: int = 4, tags: int = 58,
                               attributes: int = 3_400) -> bytes:
    """Rows inside ``[Content_Types].xml``, which openpyxl's discovery parses whole with lxml
    before the inspection's caps apply (80 such rows in 47.7 MB peaked at 3,827 MB)."""
    rows_xml = b"".join(_held_row(tags, attributes, 1000 + r, b"row", b"") for r in range(rows))
    wb = openpyxl.Workbook()
    wb.active["A1"] = 1
    return rewrite(saved(wb), {"[Content_Types].xml": replace(b"</Types>",
                                                              rows_xml + b"</Types>")})


FAKE_SOFFICE = Path(__file__).with_name("fake_soffice.py")
FAKE_CONTAINER = "vaf-recalc-0123456789abcdef"


def fake_recalculator(monkeypatch, *modes, lane: str = "host", max_s: float = 8,
                      reserve_s: float = None) -> dict:
    """Recalculation on with tests/fake_soffice.py as LibreOffice, in ``lane`` (``host``: the
    soffice command line; ``container``: the copy on stdin, the result on stdout), each of
    ``modes`` passed as ``--fake=<mode>``. Returns the calculator every request gets."""
    import sys
    from vaf.core import workbook_recalc
    monkeypatch.setenv("VAF_WORKBOOK_RECALC", "auto")
    argv = [sys.executable, "-I", str(FAKE_SOFFICE)]
    if lane == "container":
        argv.append("--container")
    argv += [f"--fake={mode}" for mode in modes]
    calculator = {"lane": lane, "argv": argv, "env": workbook_recalc._child_env(lane),
                  "name": FAKE_CONTAINER if lane == "container" else "", "max_s": max_s,
                  "reserve_s": workbook_recalc.RECALC_RESERVE_S if reserve_s is None
                  else reserve_s}
    monkeypatch.setattr(workbook_recalc, "find_recalculator",
                        lambda mode=None: dict(calculator))
    return calculator
