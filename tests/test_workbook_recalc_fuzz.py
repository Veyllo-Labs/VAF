# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Seeded fuzz tests of the recalculation's two text surfaces (vaf/core/workbook_recalc.py):
the write-in (the expat scan of a worksheet part and the splice of the values) and the
classifiers (formulas not calculated here, the #REF! correction).

Every draw is seeded; ``VAF_FUZZ_DRAWS`` raises the counts outside the suite (the larger runs
belong under ``nice -n 19 taskset -c 0-3``).

The write-in's oracle is the generator's own record: it knows which cells want a value and
where each cell starts and ends in the bytes it built, so the bytes between those cells must
come back unchanged, each rewritten cell must hold its formula, its other attributes and the
value, and openpyxl must read the same."""
import datetime as dt
import io
import math
import os
import random
import xml.etree.ElementTree as ET
import zipfile

import pytest

from workbook_packages import SHEET1, rewrite, saved

openpyxl = pytest.importorskip("openpyxl")

from vaf.core import workbook_recalc  # noqa: E402
from vaf.core.office_package import OfficeFileUnreadable  # noqa: E402
from vaf.core.workbook_recalc import (ERROR_CODES, _Scan, accepted_value,  # noqa: E402
                                      holds_ref_error, not_calculated_here, splice)

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def _draws(default: int) -> int:
    extra = os.environ.get("VAF_FUZZ_DRAWS")
    return int(extra) if extra else default


# ---- the write-in -------------------------------------------------------------------------------

def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _attrs(rng, pairs) -> str:
    """Attributes in a drawn order, quoting and spacing."""
    pairs = list(pairs)
    rng.shuffle(pairs)
    out = []
    for name, value in pairs:
        quote = rng.choice(["'", '"'])
        value = value.replace(quote, "&quot;" if quote == '"' else "&apos;")
        out.append(f"{rng.choice([' ', '  ', chr(10)])}{name}{rng.choice(['', ' '])}="
                   f"{rng.choice(['', ' '])}{quote}{value}{quote}")
    return "".join(out)


_FORMULAS = ["1+1", "SUM(A1:A3)", '"a"&amp;"b"', "A1&lt;B1", "IF(A1,FALSE,TRUE)", "1/0",
             "#REF!+1", "Table1[Col]", 'CONCAT("&lt;c r=&quot;Z9&quot;&gt;")']


def _sheet(rng, prefix: str, openpyxl_ready: bool):
    """A worksheet part and its record: [(ref, wanted, start, end)] for every formula cell,
    in document order."""
    p = f"{prefix}:" if prefix else ""
    ns = f' xmlns:{prefix}="{MAIN}"' if prefix else f' xmlns="{MAIN}"'
    parts = [f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<{p}worksheet{ns}>'
             f"<{p}sheetData>"]
    record = []
    size = sum(len(x) for x in parts)

    def put(text: str):
        nonlocal size
        parts.append(text)
        size += len(text.encode("utf-8"))

    for row in range(1, rng.randint(1, 6) + 1):
        put(f'<{p}row r="{row}">')
        for col in range(rng.randint(1, 5)):
            ref = f"{'ABCDE'[col]}{row}"
            kind = rng.random()
            if kind < 0.15 and not openpyxl_ready:
                put(f"<!-- <{p}c r=\"Z{row}\"><{p}f>1</{p}f><{p}v></{p}v></{p}c> -->")
            if kind < 0.35:
                put(f'<{p}c{_attrs(rng, [("r", ref), ("t", "n")])}><{p}v>{row}</{p}v></{p}c>')
                continue
            if kind < 0.45:
                cdata = "<![CDATA[<c r=\"Z1\"><f>x</f></c>]]>" if not openpyxl_ready else "x"
                put(f'<{p}c{_attrs(rng, [("r", ref), ("t", "inlineStr")])}>'
                    f"<{p}is><{p}t>{cdata}</{p}t></{p}is></{p}c>")
                continue
            pairs = [("r", ref)]
            if rng.random() < 0.5:
                # The package openpyxl reads has one style.
                pairs.append(("s", "0" if openpyxl_ready else str(rng.randint(0, 3))))
            if rng.random() < 0.4:
                pairs.append(("t", rng.choice(["str", "n", "e", "b"])))
            if rng.random() < 0.3:
                pairs.append(("cm", "1"))
            shape = rng.random()
            start = size
            if shape < 0.1 and not openpyxl_ready:
                f = f'<{p}f t="shared" si="0"/>'
                wanted_text = False
            elif shape < 0.15 and not openpyxl_ready:
                f = f'<{p}f t="dataTable" ref="A1:B2" dt2D="0" dtr="0" r1="C1"/>'
                wanted_text = False
            else:
                f = f"<{p}f>{rng.choice(_FORMULAS)}</{p}f>"
                wanted_text = True
            v_shape = rng.choice(["empty", "self", "none", "cached"])
            v = {"empty": f"<{p}v></{p}v>", "self": f"<{p}v/>", "none": "",
                 "cached": f"<{p}v>7</{p}v>"}[v_shape]
            put(f"<{p}c{_attrs(rng, pairs)}>{f}{v}</{p}c>")
            record.append((ref, wanted_text and v_shape != "cached", start, size))
        put(f"</{p}row>")
    put(f"</{p}sheetData></{p}worksheet>")
    return "".join(parts).encode("utf-8"), record


_TEXT_ALPHABET = ['a', 'Z', ' ', '<', '&', '"', "'", '>', '\r', '\n', '\t', '\u00fc', '\U0001f600',
                  '\x01', '\ufffe', ']]>', '</v>']


def _value(rng):
    """(value, data type) as openpyxl's parser hands them on, and what a data-only load of the
    written cell gives (None for one that is refused)."""
    pick = rng.random()
    if pick < 0.25:
        number = rng.choice([0, 1, -5, 2 ** 40, 0.1 + 0.2, 1e-300, 1e300, math.nan, math.inf,
                             -math.inf, rng.uniform(-1e6, 1e6)])
        if isinstance(number, float) and not math.isfinite(number):
            return number, "n", None, False
        return number, "n", number, True
    if pick < 0.5:
        text = "".join(rng.choice(_TEXT_ALPHABET) for _ in range(rng.randint(0, 12)))
        if any(ch in text for ch in "\x01\ufffe"):
            return text, "s", None, False
        return text, "s", (text if text else None), True
    if pick < 0.55:
        return "x" * 32_768, "s", None, False
    if pick < 0.7:
        return rng.choice([True, False]), "b", None, True
    if pick < 0.85:
        code = rng.choice(list(ERROR_CODES) + ["Err:502", "#bogus"])
        return code, "e", code, code in ERROR_CODES
    if pick < 0.9:
        return None, "str", None, True
    moment = dt.datetime(2026, 3, 1, 12, 30) + dt.timedelta(days=rng.randint(-40_000, 40_000))
    return moment, "d", None, True


def _check_bytes(xml: bytes, out: bytes, record, rewritten, prefix: str) -> None:
    """Every byte outside the rewritten cells is the input's, and each rewritten cell is one
    ``c`` element."""
    end_tag = f"</{prefix + ':' if prefix else ''}c>".encode()
    pos_in = pos_out = 0
    for ref, _wanted, start, end in record:
        if ref not in rewritten:
            continue
        segment = xml[pos_in:start]
        assert out[pos_out:pos_out + len(segment)] == segment, ref
        pos_out += len(segment)
        stop = out.index(end_tag, pos_out) + len(end_tag)
        pos_out, pos_in = stop, end
    assert out[pos_out:] == xml[pos_in:]


def _check_tree(xml: bytes, out: bytes, written: dict) -> None:
    """Element by element the same, apart from each rewritten cell's ``t`` and ``v``."""
    before, after = ET.fromstring(xml), ET.fromstring(out)
    old_cells = list(before.iter(f"{{{MAIN}}}c"))
    new_cells = list(after.iter(f"{{{MAIN}}}c"))
    assert len(old_cells) == len(new_cells)
    for old, new in zip(old_cells, new_cells):
        ref = old.get("r")
        keep = {k: v for k, v in old.attrib.items() if k != "t"}
        assert {k: v for k, v in new.attrib.items() if k != "t"} == keep
        old_f, new_f = old.find(f"{{{MAIN}}}f"), new.find(f"{{{MAIN}}}f")
        assert (old_f is None) == (new_f is None)
        if old_f is not None:
            assert (old_f.text, old_f.attrib) == (new_f.text, new_f.attrib)
        if ref not in written:
            assert ET.tostring(old) == ET.tostring(new), ref
            continue
        kind, text = written[ref]
        assert new.get("t") == (None if kind == "n" else kind)
        v = new.find(f"{{{MAIN}}}v")
        expected = text.decode("utf-8").replace("&#13;", "\r").replace("&lt;", "<") \
            .replace("&gt;", ">").replace("&amp;", "&")
        assert (v.text or "") == expected


def _check_openpyxl(out: bytes, drawn: dict) -> None:
    """Through a whole package: openpyxl reads every formula as written, and a data-only load
    gives each accepted value."""
    data = rewrite(_base(), {SHEET1: lambda _old: out})
    full = openpyxl.load_workbook(io.BytesIO(data))
    values = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    for ref, (raw, data_type, expected, taken) in drawn.items():
        assert full.active[ref].data_type == "f"
        got = values.active[ref].value
        if not taken:
            assert got is None, (ref, got)
        elif data_type == "b":
            assert got is raw
        elif data_type == "d":
            from openpyxl.utils.datetime import to_excel
            assert got == pytest.approx(to_excel(raw))
        elif data_type == "n":
            assert got == pytest.approx(raw)
        else:
            assert got == expected, (ref, got, expected)


_BASE = []


def _base() -> bytes:
    if not _BASE:
        _BASE.append(saved(openpyxl.Workbook()))
    return _BASE[0]


def test_fuzz_the_write_in():
    """The scan finds exactly the cells that want a value, in every writer shape (``<v/>``,
    an empty or a missing ``v``, any attribute order and quoting, a prefix), never one in a
    comment or a CDATA section; the splice changes only those cells and every value comes
    back as written. MUTATION: copy the attributes after the ``t`` dropped - red; write the
    ``v`` without the cell's prefix - red; leave ``\\r`` unescaped - red."""
    rng = random.Random(517_001)
    for draw in range(_draws(500)):
        prefix = rng.choice(["", "x"])
        ready = draw % 5 == 0
        if ready:
            prefix = ""
        xml, record = _sheet(rng, prefix, ready)
        cells = []
        _Scan(xml, cells.append).run()
        wanted_refs = [ref for ref, wanted, _s, _e in record if wanted]
        found = [c.ref for c in cells
                 if "".join(c.f_text).strip() and not (c.v_text and "".join(c.v_text))]
        assert found == wanted_refs, (draw, xml)
        chosen, written, drawn = [], {}, {}
        for cell in cells:
            if cell.ref not in wanted_refs:
                continue
            raw, data_type, expected, taken = _value(rng)
            got = accepted_value(raw, data_type, openpyxl.utils.datetime.CALENDAR_WINDOWS_1900)
            assert (got is not None) == taken, (raw, data_type, got)
            drawn[cell.ref] = (raw, data_type, expected, taken)
            if got is not None:
                chosen.append((cell, got))
                written[cell.ref] = got
        out = splice(xml, chosen)
        _check_bytes(xml, out, record, written, prefix)
        if prefix == "":
            _check_tree(xml, out, written)
        if ready:
            _check_openpyxl(out, drawn)


def test_fuzz_a_broken_part_is_only_unreadable():
    """A part cut anywhere (its root then never closes) is refused as unreadable, never
    accepted and never with another error. MUTATION: swallow the parse error - red."""
    rng = random.Random(517_002)
    for _ in range(_draws(300)):
        xml, _record = _sheet(rng, rng.choice(["", "x"]), False)
        cut = xml[:rng.randint(0, len(xml) - 1)]
        with pytest.raises(OfficeFileUnreadable):
            _Scan(cut, lambda cell: None).run()


# ---- the classifiers ----------------------------------------------------------------------------

_OUTSIDE = [  # (text, not calculated here, holds #REF!)
    ("[1]Sheet1!A1", True, False), ("'[Book.xlsx]My S'!B2", True, False),
    ('GETPIVOTDATA("Sales",$A$4)', True, False), ('getpivotdata("x",A1)', True, False),
    ('WEBSERVICE("http://x")', True, False), ('_xlfn.WEBSERVICE("http://x")', True, False),
    ('_xlfn._xlfn.webservice("u")', True, False), ("RTD(\"a\",,\"b\")", True, False),
    ('CELL("filename")', True, False), ('_xlfn.INFO("osversion")', True, False),
    ("#REF!", False, True), ("S!#REF!", False, True), ("'My S'!#REF!", False, True),
    ("Table1[Col]", False, False), ("T[[#This Row],[A]]", False, False),
]
_BENIGN = ["A1", "1", "SUM(A1:A3)", "B$2", "'Sheet 2'!C3", "TRUE", "IMCOS(1)", "CALLOUT"]
_LITERAL = ["[1]Sheet1!A1", "GETPIVOTDATA(", "WEBSERVICE(", "#REF!", "S!#REF!", "|", "x",
            "a[b]c", "RTD(", "CELL(", "INFO(", ""]


def _formula(rng):
    """A formula and what the classifiers must say: a construct counts only outside a
    literal."""
    terms, external, ref = [], False, False
    for _ in range(rng.randint(1, 5)):
        pick = rng.random()
        if pick < 0.3:
            text, ext, holds = rng.choice(_OUTSIDE)
            external, ref = external or ext, ref or holds
            terms.append(text)
        elif pick < 0.6:
            inner = "".join(rng.choice(_LITERAL) for _ in range(rng.randint(0, 3)))
            terms.append('"' + inner.replace('"', '""') + '"')
        elif pick < 0.8:
            terms.append(rng.choice(_BENIGN))
        else:
            inner = "".join(rng.choice(_LITERAL) for _ in range(rng.randint(0, 2)))
            terms.append(f'IFERROR(LEN("{inner}"),0)')
    return rng.choice(["+", "&", "*"]).join(terms), external, ref


def test_fuzz_the_classifiers():
    """Not calculated here, and the #REF! correction, exactly when the generator put the
    construct outside a literal; neither ever raises. MUTATION: check the substring alone
    without the token pass - red; count a #REF! inside a text - red."""
    rng = random.Random(517_003)
    for _ in range(_draws(2_000)):
        text, external, ref = _formula(rng)
        assert not_calculated_here(text) is external, text
        assert holds_ref_error(text) is ref, text


def test_the_classifiers_never_raise_on_noise():
    rng = random.Random(517_004)
    alphabet = list("[]!#REF|'\"(),:;$ABC123 _.") + ["WEBSERVICE", "GETPIVOTDATA", "#REF!"]
    for _ in range(_draws(2_000)):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 30)))
        assert isinstance(not_calculated_here(text), bool)
        assert isinstance(holds_ref_error(text), bool)


def test_a_zip_is_copied_member_by_member():
    """The package copier keeps every untouched member's stored bytes and order, and the
    rewritten member reads back as given; a package it does not handle is rewritten with
    each member's own compression."""
    rng = random.Random(517_005)
    for _ in range(_draws(40)):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as zf:
            for index in range(rng.randint(1, 6)):
                method = rng.choice([zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
                zf.writestr(f"m{index}.xml", os.urandom(rng.randint(0, 300)) * 2,
                            compress_type=method)
        data = out.getvalue()
        names = zipfile.ZipFile(io.BytesIO(data)).namelist()
        target = rng.choice(names)
        new = os.urandom(rng.randint(0, 500))
        result = workbook_recalc.rezip(data, {target: new})
        with zipfile.ZipFile(io.BytesIO(data)) as a, zipfile.ZipFile(io.BytesIO(result)) as b:
            assert b.namelist() == names and b.testzip() is None
            assert b.read(target) == new
            for name in names:
                if name != target:
                    ia, ib = a.getinfo(name), b.getinfo(name)
                    assert (ia.compress_type, ia.CRC, ia.compress_size) == \
                        (ib.compress_type, ib.CRC, ib.compress_size)
                    assert a.read(name) == b.read(name)
                assert b.getinfo(name).compress_type == a.getinfo(name).compress_type
