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
