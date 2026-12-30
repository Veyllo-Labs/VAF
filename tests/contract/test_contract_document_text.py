# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Contract: `vaf.document_text` and `vaf.DocumentText` (docs/EMBEDDING.md, "Reading the text
of a Word or PowerPoint file").

The documented promise: one call for the text of a .docx or .pptx, from a path or an open
binary file, its counts, errors that name no path, and an ImportError before any file access
without the `vaf[docs]` extra. `import vaf` stays cheap: python-docx and python-pptx are
needed at call time only, and no web server.
"""
import dataclasses
import inspect
import io
import os
import subprocess
import sys
from pathlib import Path

import pytest

import vaf


def _letter() -> bytes:
    docx = pytest.importorskip("docx")
    document = docx.Document()
    document.add_paragraph("Dear Alice")
    document.add_table(2, 2).cell(0, 1).text = "a cell"
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def _deck() -> bytes:
    pptx = pytest.importorskip("pptx")
    deck = pptx.Presentation()
    for number in range(2):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        slide.shapes.add_textbox(0, 0, 900_000, 900_000).text_frame.text = f"point {number}"
    out = io.BytesIO()
    deck.save(out)
    return out.getvalue()


def test_the_signature_is_the_documented_one():
    parameters = inspect.signature(vaf.document_text).parameters
    assert list(parameters) == ["path", "kind", "queue_key"]
    assert parameters["path"].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    for name in ("kind", "queue_key"):
        assert parameters[name].kind is inspect.Parameter.KEYWORD_ONLY
        assert parameters[name].default is None


def test_the_result_has_the_documented_fields():
    assert [f.name for f in dataclasses.fields(vaf.DocumentText)] == [
        "kind", "text", "paragraphs", "tables", "slides"]
    result = vaf.DocumentText("docx", "x")
    assert (result.paragraphs, result.tables, result.slides) == (0, 0, 0)
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.text = "y"


def test_a_word_file_by_its_path_and_as_an_open_file(tmp_path):
    target = tmp_path / "Letter.DOCX"
    target.write_bytes(_letter())
    by_path = vaf.document_text(target)
    assert (by_path.kind, by_path.paragraphs, by_path.tables, by_path.slides) == ("docx", 1, 1, 0)
    assert "Dear Alice" in by_path.text and "a cell" in by_path.text
    with open(target, "rb") as fh:
        fh.read(10)  # read from its start, wherever it stands, and left open
        assert vaf.document_text(fh, kind="docx", queue_key="someone") == by_path
        assert not fh.closed
    assert vaf.document_text(str(target)) == by_path
    assert vaf.document_text(io.BytesIO(_letter()), kind="docx") == by_path


def test_a_deck(tmp_path):
    target = tmp_path / "deck.pptx"
    target.write_bytes(_deck())
    read = vaf.document_text(target)
    assert (read.kind, read.paragraphs, read.tables, read.slides) == ("pptx", 0, 0, 2)
    assert "point 0" in read.text and "point 1" in read.text


def test_its_errors_name_no_path(tmp_path):
    pytest.importorskip("docx")
    folder = tmp_path / "home-ab12cd34"
    folder.mkdir()
    broken = folder / "a.docx"
    broken.write_bytes(b"not a document")
    with pytest.raises(vaf.OfficeFileUnreadable) as refused:
        vaf.document_text(broken)
    assert (str(refused.value), refused.value.reason) == ("not a valid Word file", "invalid")
    with pytest.raises(FileNotFoundError) as missing:
        vaf.document_text(folder / "none.docx")
    assert folder.name not in vaf.describe_error(missing.value)
    for path, kind in ((folder / "a.odt", None), (folder / "a.docx", "doc"),
                       (io.BytesIO(b"x"), None)):
        with pytest.raises(ValueError) as wrong:
            vaf.document_text(path, kind=kind)
        assert not isinstance(wrong.value, vaf.OfficeFileUnreadable)
        assert folder.name not in str(wrong.value)


def test_importing_and_calling_it_loads_no_web_stack(tmp_path):
    target = tmp_path / "a.docx"
    target.write_bytes(_letter())
    code = ("import sys, vaf\n"
            "vaf.document_text\n"
            "assert not {'docx', 'pptx', 'lxml', 'openpyxl'} & set(sys.modules)\n"
            "assert vaf.document_text(sys.argv[1]).paragraphs == 1\n"
            "assert not [m for m in sys.modules if m.startswith(('vaf.harness', 'vaf.api',"
            " 'vaf.tray', 'fastapi'))]\n")
    root = str(Path(vaf.__file__).resolve().parent.parent)
    env = {**os.environ,
           "PYTHONPATH": os.pathsep.join(p for p in (root, os.environ.get("PYTHONPATH")) if p)}
    done = subprocess.run([sys.executable, "-c", code, str(target)], cwd=tmp_path, env=env,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]


def test_without_the_extra_it_says_so_before_it_opens_the_file(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "docx", None)
    monkeypatch.setitem(sys.modules, "pptx", None)
    for name in ("none.docx", "none.pptx"):
        with pytest.raises(ImportError, match=r"vaf\[docs\]"):
            vaf.document_text(tmp_path / name)
