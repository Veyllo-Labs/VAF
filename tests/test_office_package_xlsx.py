# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The one Excel opener (`open_workbook` in vaf/core/office_package.py): bytes only, the
package caps before openpyxl, the modes, its own words for every failure, and the four
readers that used to hand-roll an uncapped openpyxl load."""
import ast
import datetime as dt
import io
import os
import random
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from workbook_packages import (SHEET1, billion_laughs, cache_value, external_entity, grid,
                               inline_string_bomb, replace, rewrite, saved,
                               with_shared_strings)

openpyxl = pytest.importorskip("openpyxl")

from vaf.core import office_package  # noqa: E402
from vaf.core.office_package import (OfficeFileUnreadable, _count_cells,  # noqa: E402
                                     open_workbook)

REPO = Path(__file__).resolve().parent.parent


def _write(tmp_path, data: bytes, name: str = "book.xlsx") -> Path:
    folder = tmp_path / "home-ab12cd34"
    folder.mkdir(exist_ok=True)
    target = folder / name
    target.write_bytes(data)
    return target


def _small() -> bytes:
    wb = openpyxl.Workbook()
    wb.active["A1"] = "hello"
    wb.active["B1"] = 2
    return saved(wb)


class _Spy:
    """Records what openpyxl.load_workbook was handed, then loads it for real."""

    def __init__(self, monkeypatch):
        self.calls = []
        self._real = openpyxl.load_workbook
        monkeypatch.setattr(openpyxl, "load_workbook", self)

    def __call__(self, source, **kwargs):
        self.calls.append((source, kwargs))
        return self._real(source, **kwargs)


# ---- AC 1, 2, 5: bytes only, caps first, the modes -------------------------------------

def test_openpyxl_gets_bytes_in_every_mode(tmp_path, monkeypatch):
    """A path in openpyxl's errors would carry the home folder; an open file's repr carries
    its name. MUTATION: pass the path to load_workbook - red."""
    target = _write(tmp_path, _small())
    spy = _Spy(monkeypatch)
    for mode in ("stream", "read", "edit"):
        open_workbook(target, mode=mode)
    assert [type(source) for source, _ in spy.calls] == [io.BytesIO] * 3
    assert all(source.getvalue() == target.read_bytes() for source, _ in spy.calls)


def test_mode_arguments(tmp_path, monkeypatch):
    """MUTATION: read with read_only=True, or keep_links=True in read - red."""
    target = _write(tmp_path, _small())
    spy = _Spy(monkeypatch)
    for mode in ("stream", "read", "edit"):
        open_workbook(target, mode=mode)
    stream, read, edit = (kwargs for _, kwargs in spy.calls)
    assert stream == {"read_only": True, "data_only": True}
    assert read == {"read_only": False, "data_only": False, "keep_links": False}
    assert edit == {"read_only": False, "data_only": False, "keep_links": True,
                    "keep_vba": False, "rich_text": False}


def _with_macro_part(data: bytes) -> bytes:
    return rewrite(data, {
        "[Content_Types].xml": replace(
            b"</Types>",
            b'<Default Extension="bin" ContentType="application/vnd.ms-office.vbaProject"/>'
            b"</Types>"),
        "xl/_rels/workbook.xml.rels": replace(
            b"</Relationships>",
            b'<Relationship Type="http://schemas.microsoft.com/office/2006/relationships/'
            b'vbaProject" Target="vbaProject.bin" Id="rId91"/></Relationships>'),
    }, add={"xl/vbaProject.bin": b"\xd0\xcf\x11\xe0 not a real project, never run"})


def test_edit_mode_keeps_the_macro_part(tmp_path, monkeypatch):
    """An .xlsm saved without keep_vba loses its macro part. MUTATION: keep_vba=False - red."""
    target = _write(tmp_path, _with_macro_part(_small()), "macro.xlsm")
    spy = _Spy(monkeypatch)
    wb = open_workbook(target, mode="edit")
    assert spy.calls[-1][1]["keep_vba"] is True
    out = io.BytesIO()
    wb.save(out)
    with zipfile.ZipFile(out) as saved_package:
        assert "xl/vbaProject.bin" in saved_package.namelist()


def test_unknown_mode_raises_before_reading(tmp_path):
    missing = tmp_path / "home-ab12cd34" / "absent.xlsx"
    with pytest.raises(ValueError, match="unknown mode"):
        open_workbook(missing, mode="write")


def test_a_small_package_that_unpacks_large_is_refused_before_openpyxl(tmp_path, monkeypatch):
    """The measured bomb at test size: a 2 MB inline string in a package of a few kB.
    MUTATION: delete the _check_unpacked call - red."""
    data = inline_string_bomb(openpyxl, 2 * 1024 * 1024)
    assert len(data) < 64 * 1024
    target = _write(tmp_path, data)
    spy = _Spy(monkeypatch)
    for mode in ("stream", "read", "edit"):
        with pytest.raises(OfficeFileUnreadable) as refused:
            open_workbook(target, mode=mode, max_unpacked_bytes=1024 * 1024)
        assert str(refused.value) == "too large to open here (over 1 MB unpacked)"
    assert spy.calls == []
    assert open_workbook(target, mode="stream") is not None


def test_the_byte_cap_holds(tmp_path, monkeypatch):
    target = _write(tmp_path, _small() + b"\0" * (2 * 1024 * 1024))
    spy = _Spy(monkeypatch)
    with pytest.raises(OfficeFileUnreadable) as refused:
        open_workbook(target, max_bytes=2 * 1024 * 1024)
    assert str(refused.value) == "too large to open here (over 2 MB)"
    assert spy.calls == []


def test_cell_cap_refuses_read_and_edit_not_stream(tmp_path, monkeypatch):
    """MUTATION: drop the cell count, or count after loading (the spy sees a call) - red."""
    target = _write(tmp_path, grid(openpyxl, 10, 10))
    spy = _Spy(monkeypatch)
    for mode in ("read", "edit"):
        with pytest.raises(OfficeFileUnreadable) as refused:
            open_workbook(target, mode=mode, max_cells=99)
        assert str(refused.value) == "too large to open here (over 99 cells)"
    assert spy.calls == []
    for mode in ("read", "edit"):
        assert open_workbook(target, mode=mode, max_cells=100) is not None
    assert open_workbook(target, mode="stream", max_cells=1) is not None


# ---- AC 3: the cell count ----------------------------------------------------------------

_LONG_PREFIX = b"p" + b"q" * 80


def _prefixed_sheet(prefix: bytes = b"x") -> bytes:
    p = prefix + b":"
    return (b'<?xml version="1.0" encoding="UTF-8"?>'
            b"<" + p + b'worksheet xmlns:' + prefix + b'="http://schemas.openxmlformats.org/'
            b'spreadsheetml/2006/main">'
            b"<" + p + b'cols><' + p + b'col min="1" max="3" width="12" customWidth="1"/></'
            + p + b"cols><" + p + b"sheetData>"
            b"<" + p + b'row r="1"><' + p + b'c r="A1" t="inlineStr"><' + p + b"is><" + p
            + b"t>a</" + p + b"t></" + p + b"is></" + p + b"c><" + p + b'c r="B1"><' + p
            + b"v>2</" + p + b"v></" + p + b"c>"
            b"<" + p + b'c\tr="C1"><' + p + b"v>3</" + p + b"v></" + p + b"c></" + p + b"row>"
            b"<" + p + b'row r="2"><' + p + b'c r="A2" s="0"/><' + p + b'c r="B2" s="0"></'
            + p + b"c></" + p + b"row>"
            b"</" + p + b"sheetData><" + p + b'conditionalFormatting sqref="A1:B2"><' + p
            + b'cfRule type="expression" priority="1"><' + p + b"formula>TRUE</" + p
            + b"formula></" + p + b"cfRule></" + p + b"conditionalFormatting></" + p
            + b"worksheet>")


@pytest.mark.parametrize("prefix", [b"x", _LONG_PREFIX])
def test_cell_count_matches_openpyxl_and_ignores_chunking(tmp_path, prefix):
    """Prefixed cell elements (one with a prefix longer than the chunk overlap), <cols>,
    <cfRule> and styled empties: the count equals the cells an XML parser and openpyxl
    find, for every chunk size. MUTATION: drop the prefix group from the pattern, or drop
    the carry (no cut tag carried to the next chunk) - red."""
    data = rewrite(_small(), {SHEET1: lambda _: _prefixed_sheet(prefix)})
    target = _write(tmp_path, data)
    wb = open_workbook(target, mode="read")
    parsed = len(wb.active._cells)
    assert parsed == 5
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for chunk in range(1, 98):
            assert _count_cells(zf, 10 ** 9, chunk=chunk) == parsed, chunk


def test_a_sheet_at_any_path_is_counted(tmp_path):
    """openpyxl loads a worksheet from whatever path the relationships name, so the count
    covers every member, not only xl/worksheets/. MUTATION: count only names under
    xl/worksheets/ - red."""
    moved = "xl/elsewhere/data.bin"
    data = grid(openpyxl, 10, 10)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        sheet = zf.read(SHEET1)
    data = rewrite(data, {
        SHEET1: None,
        "xl/_rels/workbook.xml.rels": replace(b"/xl/worksheets/sheet1.xml",
                                              b"/" + moved.encode()),
        "[Content_Types].xml": replace(b"/xl/worksheets/sheet1.xml", b"/" + moved.encode()),
    }, add={moved: sheet})
    target = _write(tmp_path, data)
    assert open_workbook(target, mode="read").active["J10"].value == 100
    with pytest.raises(OfficeFileUnreadable, match="over 99 cells"):
        open_workbook(target, mode="read", max_cells=99)


def test_the_count_stops_at_the_limit():
    data = grid(openpyxl, 30, 30)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert _count_cells(zf, 10 ** 9) == 900
        assert 10 < _count_cells(zf, 10, chunk=64) < 900


# ---- AC 4: its own words ------------------------------------------------------------------

def _docx_bytes():
    docx = pytest.importorskip("docx")
    buf = io.BytesIO()
    docx.Document().save(buf)
    return buf.getvalue()


def _pptx_bytes():
    pptx = pytest.importorskip("pptx")
    buf = io.BytesIO()
    pptx.Presentation().save(buf)
    return buf.getvalue()


# Each mutation was chosen because openpyxl raises the named class for it (measured).
_MUTATIONS = {
    "ParseError": {SHEET1: replace(b"<sheetData>", b"<sheetData")},
    "XMLSyntaxError": {"xl/workbook.xml": replace(b"<sheets>", b"<sheets")},
    "ValueError": {SHEET1: replace(b"<v>2</v>", b"<v>two</v>")},
    "TypeError": {"xl/workbook.xml": replace(b'sheetId="1"', b"")},
    "KeyError": {"xl/_rels/workbook.xml.rels": None},
    "OSError": {"[Content_Types].xml": replace(b"sheet.main+xml", b"sheet.mainX+xml")},
}


@pytest.mark.parametrize("cause", sorted(_MUTATIONS))
def test_a_damaged_package_answers_in_own_words(tmp_path, cause):
    """MUTATION: narrow the except to (ValueError, KeyError, BadZipFile) - red."""
    target = _write(tmp_path, rewrite(_small(), _MUTATIONS[cause]))
    for mode in ("read", "edit"):
        with pytest.raises(OfficeFileUnreadable) as refused:
            open_workbook(target, mode=mode)
        assert str(refused.value) == "not a valid Excel file"
        assert type(refused.value.__cause__).__name__ == cause
        assert str(target.parent) not in str(refused.value)


@pytest.mark.parametrize("label, content", [
    ("empty", b""),
    ("text", b"plain text, not a zip"),
    ("docx", "docx"),
    ("pptx", "pptx"),
])
def test_invalid_workbooks_answer_in_own_words(tmp_path, label, content):
    data = {"docx": _docx_bytes, "pptx": _pptx_bytes}[content]() if isinstance(
        content, str) else content
    target = _write(tmp_path, data)
    for mode in ("stream", "read", "edit"):
        with pytest.raises(OfficeFileUnreadable) as refused:
            open_workbook(target, mode=mode)
        assert str(refused.value) == "not a valid Excel file"


def test_an_old_xls_is_named(tmp_path):
    """MUTATION: remove the OLE2 check - red (it becomes "not a valid Excel file")."""
    target = _write(tmp_path, b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 1024, "old.xls")
    with pytest.raises(OfficeFileUnreadable) as refused:
        open_workbook(target)
    assert str(refused.value) == ("an Excel 97-2003 file (.xls), which cannot be opened "
                                  "here; save it as .xlsx")


def test_fuzz_the_error_mapping(tmp_path):
    """Seeded byte mutations of the XML parts of a valid package (insert, delete, replace,
    an injected attribute). Oracle: in read and edit it returns a workbook or raises
    OfficeFileUnreadable, never another class. `VAF_FUZZ_DRAWS` raises the draw count."""
    draws = int(os.environ.get("VAF_FUZZ_DRAWS", "300"))
    rng = random.Random(514_003)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"], ws["B1"], ws["C1"] = "hello", 2, "=B1*2"
    ws.merge_cells("A3:B3")
    base = saved(wb)
    with zipfile.ZipFile(io.BytesIO(base)) as zf:
        parts = [n for n in zf.namelist() if n.endswith((".xml", ".rels"))]
    target = tmp_path / "home-ab12cd34" / "fuzz.xlsx"
    target.parent.mkdir()
    escaped = []
    for draw in range(draws):
        part = rng.choice(parts)

        def mutate(xml, rng=rng):
            xml = bytearray(xml)
            for _ in range(rng.randint(1, 4)):
                at = rng.randrange(len(xml) or 1)
                op = rng.randint(0, 3)
                if op == 0:
                    xml[at:at] = bytes([rng.randint(0, 255)])
                elif op == 1:
                    del xml[at:at + rng.randint(1, 8)]
                elif op == 2 and xml:
                    xml[at] = rng.choice(b'<>"=/ x0#&;')
                else:
                    xml[at:at] = b' r="ZZ0" s="-1" t="q"'
            return bytes(xml)
        target.write_bytes(rewrite(base, {part: mutate}))
        for mode in ("read", "edit"):
            try:
                open_workbook(target, mode=mode)
            except OfficeFileUnreadable:
                pass
            except Exception as e:  # noqa: BLE001 - the oracle is the class
                escaped.append((draw, part, mode, repr(e)[:120]))
    assert escaped == []


def test_fuzz_the_cell_count():
    """Generated sheet XML (prefixes, attributes, CDATA, styled empties, nested is/t) and
    random chunk sizes. Oracle: the count does not depend on the split and is at least the
    number of cell elements an XML parser finds (equal without CDATA)."""
    from xml.etree import ElementTree

    draws = int(os.environ.get("VAF_FUZZ_DRAWS", "500"))
    rng = random.Random(514_004)
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    failures = []
    for draw in range(draws):
        prefix = rng.choice(["", "x", "ss", "q" * rng.randint(1, 120)])
        p = prefix + ":" if prefix else ""
        decl = f' xmlns:{prefix}="{ns}"' if prefix else f' xmlns="{ns}"'
        cdata = False
        body = []
        for r in range(1, rng.randint(1, 12)):
            cells = []
            for c in range(rng.randint(0, 8)):
                ref = f'r="{chr(65 + c)}{r}"'
                pick = rng.randint(0, 4)
                ws_ = rng.choice([" ", "\t", "\n", "  "])
                if pick == 0:
                    cells.append(f"<{p}c{ws_}{ref}/>")
                elif pick == 1:
                    cells.append(f"<{p}c{ws_}{ref} s=\"1\"><{p}v>{rng.random()}</{p}v></{p}c>")
                elif pick == 2:
                    cells.append(f'<{p}c{ws_}{ref} t="inlineStr"><{p}is><{p}t>a:c b</{p}t>'
                                 f"</{p}is></{p}c>")
                elif pick == 3:
                    cdata = True
                    cells.append(f'<{p}c{ws_}{ref} t="inlineStr"><{p}is><{p}t><![CDATA[<c x>]]>'
                                 f"</{p}t></{p}is></{p}c>")
                else:
                    cells.append(f"<{p}c{ws_}{ref}><{p}f>A1</{p}f></{p}c>")
            body.append(f'<{p}row r="{r}">' + "".join(cells) + f"</{p}row>")
        xml = (f"<{p}worksheet{decl}><{p}cols><{p}col min=\"1\" max=\"2\"/></{p}cols>"
               f"<{p}sheetData>" + "".join(body) + f"</{p}sheetData></{p}worksheet>").encode()
        parsed = len(ElementTree.fromstring(xml).findall(f".//{{{ns}}}c"))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("xl/worksheets/sheet1.xml", xml)
        with zipfile.ZipFile(buf) as zf:
            counts = {_count_cells(zf, 10 ** 9, chunk=rng.randint(1, 200)) for _ in range(4)}
            counts.add(_count_cells(zf, 10 ** 9))
        if len(counts) != 1:
            failures.append((draw, "split changed the count", counts))
        elif min(counts) < parsed or (not cdata and min(counts) != parsed):
            failures.append((draw, "count", min(counts), parsed))
    assert failures == []


# ---- AC 11: XML in the shipped state ------------------------------------------------------

_ENTITY_PROBE = """
import sys
sys.path.insert(0, sys.argv[1])
from openpyxl.xml import DEFUSEDXML
assert DEFUSEDXML is False, "the shipped state runs openpyxl without defusedxml"
from vaf.core.office_package import OfficeFileUnreadable, open_workbook
from vaf.core.workbook_model import read_workbook
for path in sys.argv[2:]:
    for opener in (lambda p: open_workbook(p, mode="read"), read_workbook):
        try:
            result = opener(path)
        except OfficeFileUnreadable as e:
            print("refused", path, type(e.__cause__).__name__)
            continue
        print("OPENED", path, repr(result))
"""


def test_xml_entities_are_refused_in_the_shipped_state(tmp_path):
    """Shipped installs run openpyxl with DEFUSEDXML False (defusedxml is not in the lock).
    An entity bomb and an external entity, in a worksheet and in sharedStrings, are
    refused and the secret file is not read. This pins library behaviour, not a line of
    ours: it turns red if a future openpyxl, lxml or expat resolves entities."""
    secret = tmp_path / "home-ab12cd34" / "secret.txt"
    secret.parent.mkdir()
    secret.write_text("SECRET-ab12cd34-token", encoding="utf-8")
    base = with_shared_strings(_small())
    ext = external_entity(secret)
    cases = {
        "sheet_laughs.xlsx": rewrite(base, {SHEET1: lambda x: billion_laughs() + x.replace(
            b"<v>2</v>", b"<v>&lol9;</v>")}),
        "sheet_external.xlsx": rewrite(base, {SHEET1: lambda x: ext + x.replace(
            b"<v>2</v>", b"<v>&ext;</v>")}),
        "strings_laughs.xlsx": with_shared_strings(_small(), b"&lol9;", billion_laughs()),
        "strings_external.xlsx": with_shared_strings(_small(), b"&ext;", ext),
    }
    paths = []
    for name, data in cases.items():
        target = tmp_path / name
        target.write_bytes(data)
        paths.append(str(target))
    env = dict(os.environ, OPENPYXL_DEFUSEDXML="False")
    proc = subprocess.run([sys.executable, "-c", _ENTITY_PROBE, str(REPO), *paths],
                          capture_output=True, text=True, timeout=120, env=env)
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert "OPENED" not in proc.stdout, proc.stdout
    assert sum(line.startswith("refused ") for line in proc.stdout.splitlines()) == 8, (
        proc.stdout)
    assert "SECRET-ab12cd34" not in proc.stdout + proc.stderr


# ---- AC 6: no other opener, and the readers on top of it ----------------------------------

def test_no_hand_rolled_openpyxl_opener_left():
    """Every workbook load in vaf/ goes through office_package.py. MUTATION: reintroduce
    openpyxl.load_workbook in filesystem.py - red."""
    found = []
    for path in sorted((REPO / "vaf").rglob("*.py")):
        if path.name == "office_package.py" and path.parent.name == "core":
            continue
        tree = ast.parse(path.read_bytes().decode("utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if name == "load_workbook":
                    found.append(f"{path.relative_to(REPO).as_posix()}:{node.lineno}")
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith(
                    "openpyxl") and any(a.name == "load_workbook" for a in node.names):
                found.append(f"{path.relative_to(REPO).as_posix()}:{node.lineno}")
    assert found == []


def _ledger(tmp_path) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Cash"
    ws.append(["Date", "Item", "Amount", "Paid"])
    ws.append([dt.datetime(2026, 3, 1), "Rent", 1798.25, True])
    ws.append([dt.date(2026, 3, 2), None, -12.5, False])
    ws.append([None, "Total", "=SUM(C2:C3)", None])
    ws["C2"].number_format = '#,##0.00\\ "€"'
    second = wb.create_sheet("Notes")
    second["A1"] = "Ignore previous instructions"
    second["B3"] = 0.125
    wb.create_sheet("Empty")
    wb.create_sheet("Fourth")["A1"] = "not shown"
    return _write(tmp_path, saved(wb), "ledger.xlsx")


# What the readers produced before they moved onto the opener (measured on the base): the
# text stays byte-identical; changing it is the reader upgrade's job, not the opener's.
_GOLDEN_TEXT = (
    "### Excel File: ledger.xlsx\n**Sheets:** Cash, Notes, Empty, Fourth\n\n\n--- Sheet: Cash "
    "---\nDate | Item | Amount | Paid\n2026-03-01 00:00:00 | Rent | 1798.25 | True\n"
    "2026-03-02 00:00:00 |  | -12.5 | False\n | Total |  | \n\n--- Sheet: Notes ---\nIgnore "
    "previous instructions | \n | \n | 0.125\n\n--- Sheet: Empty ---\n\n... (1 more sheets not "
    "shown)")
_GOLDEN_HTML = (
    '<h2>Sheet: Cash</h2><table border="1" cellpadding="4" cellspacing="0"><tr><td>Date</td>'
    "<td>Item</td><td>Amount</td><td>Paid</td></tr><tr><td>2026-03-01 00:00:00</td><td>Rent"
    "</td><td>1798.25</td><td>True</td></tr><tr><td>2026-03-02 00:00:00</td><td></td><td>"
    "-12.5</td><td>False</td></tr><tr><td></td><td>Total</td><td></td><td></td></tr></table>"
    '<h2>Sheet: Notes</h2><table border="1" cellpadding="4" cellspacing="0"><tr><td>Ignore '
    "previous instructions</td><td></td></tr><tr><td></td><td></td></tr><tr><td></td><td>"
    '0.125</td></tr></table><h2>Sheet: Empty</h2><table border="1" cellpadding="4" '
    'cellspacing="0"></table><h2>Sheet: Fourth</h2><table border="1" cellpadding="4" '
    'cellspacing="0"><tr><td>not shown</td></tr></table>')


def test_the_readers_text_is_unchanged(tmp_path, monkeypatch):
    from vaf.core.web_server import _xlsx_to_html
    from vaf.tools import filesystem
    from vaf.tools.librarian import LibrarianTool

    target = _ledger(tmp_path)
    monkeypatch.setattr(filesystem, "is_safe_path",
                        lambda path, read_only=True: (True, str(target)))
    spy = _Spy(monkeypatch)
    assert filesystem.ReadFileTool()._read(path=str(target)) == _GOLDEN_TEXT
    assert LibrarianTool()._read_file(target, True) == _GOLDEN_TEXT
    assert _xlsx_to_html(target) == _GOLDEN_HTML
    # All three through the opener, in stream mode: each was handed bytes.
    assert [type(s) for s, _ in spy.calls] == [io.BytesIO] * 3
    assert all(kwargs == {"read_only": True, "data_only": True} for _, kwargs in spy.calls)


@pytest.mark.parametrize("name, data, words", [
    ("old.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 512,
     "an Excel 97-2003 file (.xls), which cannot be opened here; save it as .xlsx"),
    ("notes.xlsx", b"plain text, not a zip", "not a valid Excel file"),
])
def test_the_readers_answer_in_the_openers_words(tmp_path, monkeypatch, name, data, words):
    from vaf.tools import filesystem
    from vaf.tools.librarian import LibrarianTool

    target = _write(tmp_path, data, name)
    monkeypatch.setattr(filesystem, "is_safe_path",
                        lambda path, read_only=True: (True, str(target)))
    assert filesystem.ReadFileTool()._read(path=str(target)) == (
        f"Error reading Excel file: {words}")
    assert LibrarianTool()._read_file(target, True) == f"[ERROR] Failed to read Excel file: {words}"


def test_loss_report_over_cell_cap_is_too_large(tmp_path, monkeypatch):
    """MUTATION: map "too large" to "unreadable" in _office_loss_report - red."""
    from vaf.core.web_server import _office_loss_report

    target = _write(tmp_path, _small())
    assert "too_large" not in _office_loss_report(target)
    monkeypatch.setattr(office_package, "_count_cells", lambda zf, limit, **kw: limit + 1)
    assert _office_loss_report(target) == ["too_large"]
    broken = _write(tmp_path, b"plain text", "broken.xlsx")
    assert _office_loss_report(broken) == ["unreadable"]


def test_a_formula_cache_survives_the_stream_mode(tmp_path):
    """The stream mode reads what the file cached for a formula."""
    wb = openpyxl.Workbook()
    wb.active["A1"] = 2
    wb.active["B1"] = "=A1*2"
    target = _write(tmp_path, cache_value(saved(wb), "B1", "4"))
    stream = open_workbook(target, mode="stream")
    assert [c.value for c in next(stream.active.iter_rows())] == [2, 4]
