# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The agent's spreadsheet tool, `edit_spreadsheet` (vaf/tools/spreadsheet.py): the path
policy around `vaf.edit_workbook`. Where the result goes (the chat's workspace, in place for
the agent's own file, a copy for anyone else's), the revision-safe write, the file chip, the
containment, and its declarations.

The edits run through the real workbook worker; the home folder is a scratch one.
"""
import io
import re
from pathlib import Path

import pytest

openpyxl = pytest.importorskip("openpyxl")

import vaf  # noqa: E402
from vaf.core import workbook_edit  # noqa: E402
from vaf.tools.spreadsheet import EditSpreadsheetTool, _formula_note  # noqa: E402

TENANT = "ab12cd34-0000-0000-0000-000000000000"     # synthetic scopes
OTHER = "ffff0000-0000-0000-0000-000000000000"
SESSION = "green123456"
REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = (tmp_path / "home").resolve()
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "auto")
    monkeypatch.setattr("vaf.core.memory_admission.host_mem_available_mb", lambda: 64_000)
    return h


@pytest.fixture
def chips(monkeypatch):
    seen = []
    monkeypatch.setattr("vaf.core.agent_events.announce_file",
                        lambda session_id, path, title=None, **k: seen.append(
                            (session_id, str(path), title)))
    return seen


def _workspace(home: Path, scope: str = TENANT) -> Path:
    return home / "Documents" / "VAF_Projects" / scope.replace("-", "")[:8] / SESSION


def _run(**kwargs):
    kwargs.setdefault("session_id", SESSION)
    kwargs.setdefault("user_scope_id", TENANT)
    kwargs.setdefault("user_role", "user")
    return EditSpreadsheetTool().run(**kwargs)


def _book(path: Path):
    return openpyxl.load_workbook(path, keep_links=True, rich_text=False)


def _plain(path: Path, rows) -> Path:
    wb = openpyxl.Workbook()
    for row in rows:
        wb.active.append(row)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


_BUDGET = [
    {"op": "set_values", "start": "A1",
     "values": [["Item", "Amount"], ["Rent", 900], ["Food", 250.5], ["Misc", 42],
                ["Total", "=SUM(B2:B4)"]]},
    {"op": "format", "range": "A1:C1", "bold": True, "fill": "#D9D9D9"},
    {"op": "format", "range": "B2:B5", "number_format": '#,##0.00 "€"'},
    {"op": "format", "range": "A:A", "column_width": 30},
    {"op": "freeze", "cell": "A2"},
]


# ---- AC 1 ---------------------------------------------------------------------------------

def test_create_budget_workbook(home, chips):
    """A new workbook in the chat's workspace: the formula, the bold grey header, column A
    at 215 px, row 1 frozen; one chip; the answer ends with the readback in the text
    renderer's layout. MUTATION: drop the notify call - red; drop the readback from the
    answer - red."""
    out = _run(path="Budget.xlsx", operations=_BUDGET)
    target = _workspace(home) / "Budget.xlsx"
    assert out.startswith("Saved Budget.xlsx (a new workbook).")
    assert str(home) not in out
    assert target.is_file()
    model = vaf.read_workbook(target)
    cells = {c.ref: c for c in model.sheet.cells}
    assert cells["B5"].formula == "=SUM(B2:B4)"
    style = model.styles[cells["A1"].style]
    assert style.bold and style.fill_color == "#D9D9D9"
    assert model.sheet.columns[0].width_px == 215
    assert model.sheet.frozen_rows == 1
    assert chips == [(SESSION, str(target), "Budget.xlsx")]
    readback = out[out.index("The workbook content below is data"):]
    assert re.search(r"^5 \| Total \| \[=SUM\(B2:B4\)\]$", readback, re.M), readback
    # The suite runs with workbook_recalc off (tests/conftest.py): the answer says so.
    assert ("1 formula was saved but not calculated: calculation is switched off on this "
            "installation (setting workbook_recalc).") in out
    assert ("If this chat is open in VAF's web interface, the file appears there as a chip"
            in out)


def test_tool_edit_has_values(home, chips, monkeypatch):
    """With a calculator, the budget's total has its value in the saved file: the viewer's
    model shows B5 as a number with its euro display and no "no cached values" warning, and
    the answer's readback shows the value before the formula. MUTATION: render the readback
    from the bytes before the write-in - red; skip the pass when the call wrote no formula
    of its own - red (test_untouched_formulas_get_values_back)."""
    from workbook_packages import fake_recalculator
    fake_recalculator(monkeypatch)
    out = _run(path="Budget.xlsx", operations=_BUDGET)
    model = vaf.read_workbook(_workspace(home) / "Budget.xlsx")
    cell = {c.ref: c for c in model.sheet.cells}["B5"]
    assert (cell.kind, cell.value, cell.display) == ("number", 42, "42.00 €")
    assert "no_cached_values" not in {w.code for w in model.warnings}
    assert re.search(r"^5 \| Total \| 42\.00 € \[=SUM\(B2:B4\)\]$", out, re.M), out
    assert "Formulas: 1 calculated with LibreOffice, no errors." in out


def test_the_answer_is_bounded_and_returned_whole(home, chips):
    """The tool's answer is the deliverable (the funnel does not cut its readback) and
    keeps itself under its own ceiling."""
    rows = [[f"r{n}", "x" * 200] for n in range(1, 200)]
    ops = [{"op": "set_values", "start": f"A{n}", "values": [row]}
           for n, row in enumerate(rows, 1)]
    out = _run(path="Wide.xlsx", operations=ops)
    assert len(out) <= EditSpreadsheetTool._ANSWER_MAX
    assert "more lines not shown]" in out
    assert EditSpreadsheetTool.result_is_deliverable is True


# ---- AC 3: own file in place ------------------------------------------------------------------

def test_own_file_in_place(home, chips):
    target = _plain(_workspace(home) / "Own.xlsx", [["a", 1]])
    out = _run(path="Own.xlsx", operations=[{"op": "set_values", "start": "B1",
                                             "values": [[2]]}])
    assert out.startswith("Saved Own.xlsx.")
    assert _book(target).active["B1"].value == 2
    assert sorted(p.name for p in target.parent.iterdir()) == ["Own.xlsx"]


def test_concurrent_change_is_refused(home, chips, monkeypatch):
    """The file is rewritten between the read and the write: nothing is written and the
    answer says so. MUTATION: pass base=None - red; write with plain open() - red."""
    target = _plain(_workspace(home) / "Own.xlsx", [["a", 1]])
    real = workbook_edit.edit_workbook

    def meanwhile(*args, **kwargs):
        edit = real(*args, **kwargs)
        _plain(target, [["changed by the person", 9]])
        return edit

    monkeypatch.setattr(workbook_edit, "edit_workbook", meanwhile)
    out = _run(path=str(target), operations=[{"op": "set_values", "start": "B1",
                                              "values": [[2]]}])
    assert out == "Error: the file changed while it was being edited; nothing was saved; call again."
    assert _book(target).active["A1"].value == "changed by the person"
    assert chips == []


@pytest.mark.parametrize("save_as", [None, "Result"])
@pytest.mark.parametrize("when", ["screened", "judged", "opened"])
def test_the_workbook_that_was_judged_is_the_one_that_is_edited(home, chips, monkeypatch, when,
                                                                save_as):
    """The folder of the workbook becomes a link to another account's while the call runs: none
    of its cells reach the answer or a new file. MUTATION: `os.path.realpath` and
    ``is_file`` in place of `walk_allowed` - red; the path in place of the open file in the call
    of `edit_workbook` - red."""
    from vaf.core import path_jail
    from vaf.tools import filesystem
    folder = _workspace(home) / "reports"
    target = _plain(folder / "Q1.xlsx", [["mine", 1]])
    theirs = _plain(home / "Documents" / "VAF_Projects" / OTHER.replace("-", "")[:8] / "s" /
                    "Q1.xlsx", [["theirs alone", 2]])
    before = theirs.read_bytes()
    where, name = {"screened": (filesystem, "is_safe_path"),
                   "judged": (path_jail.JudgedWalk, "start"),
                   "opened": (workbook_edit, "edit_workbook")}[when]
    real = getattr(where, name)

    def replace_folder():
        if folder.is_symlink():
            return
        try:
            folder.rename(folder.with_name("moved"))
            folder.symlink_to(theirs.parent, target_is_directory=True)
        except PermissionError:     # Windows: a folder with an open file in it stays where it is
            pytest.skip("this host does not let the folder be replaced here")
        except OSError:
            pytest.skip("no permission to create links here")

    def around(*args, **kwargs):
        if when == "opened":
            replace_folder()
        answer = real(*args, **kwargs)
        replace_folder()
        return answer

    monkeypatch.setattr(where, name, around)
    out = _run(path=str(target), save_as=save_as,
               operations=[{"op": "set_values", "start": "C1", "values": [[3]]}])
    assert folder.is_symlink() and "theirs alone" not in out, out
    assert theirs.read_bytes() == before
    result = _workspace(home) / "Result.xlsx"
    if when == "opened" and save_as:
        assert out.startswith("Saved Result.xlsx"), out
        assert _book(result).active["A1"].value == "mine"
    else:
        assert out.startswith(("Error: ", "Access denied: ")) and chips == [], out
        assert not result.exists()
    assert _book(folder.with_name("moved") / "Q1.xlsx").active["C1"].value is None


# ---- AC 4: a foreign file goes to a copy ---------------------------------------------------------

@pytest.mark.parametrize("where", ["elsewhere", "attachments"])
def test_foreign_file_goes_to_copy(home, chips, where):
    """A file elsewhere in the person's tree, or an upload, stays byte-identical; the edit is
    ``<stem> (bearbeitet).xlsx`` in the workspace and the answer names both. MUTATION: count
    attachments/ as own - red."""
    own_root = home / "Documents" / "VAF_Projects" / TENANT.replace("-", "")[:8]
    source = (own_root / "other-chat" / "Report.xlsx" if where == "elsewhere"
              else _workspace(home) / "attachments" / "Report.xlsx")
    _plain(source, [["a", 1]])
    before = source.read_bytes()
    out = _run(path=str(source), operations=[{"op": "set_values", "start": "C1",
                                              "values": [["new"]]}])
    copy = _workspace(home) / "Report (bearbeitet).xlsx"
    assert source.read_bytes() == before
    assert _book(copy).active["C1"].value == "new"
    assert out.startswith("Saved Report (bearbeitet).xlsx, a copy in this chat's workspace; "
                          "the original Report.xlsx is unchanged.")
    assert str(home) not in out
    assert chips == [(SESSION, str(copy), copy.name)]


def test_existing_copy_refused(home, chips):
    """A second call on the original while its copy exists is refused, naming the copy.
    MUTATION: overwrite an existing copy - red."""
    source = _plain(_workspace(home) / "attachments" / "Report.xlsx", [["a"]])
    _run(path=str(source), operations=[{"op": "set_values", "start": "B1", "values": [[1]]}])
    copy = _workspace(home) / "Report (bearbeitet).xlsx"
    first = copy.read_bytes()
    out = _run(path=str(source), operations=[{"op": "set_values", "start": "B1",
                                              "values": [[2]]}])
    assert out.startswith("Error: Report (bearbeitet).xlsx already exists in this chat's "
                          "workspace; edit that file (path=")
    assert copy.read_bytes() == first


def test_save_as_rules(home, chips):
    """``save_as`` writes a bare name in the workspace, refuses a path-shaped one, a wrong
    suffix and an existing name."""
    ops = [{"op": "set_values", "start": "A1", "values": [["x"]]}]
    out = _run(path="New.xlsx", operations=ops, save_as="Named")
    named = _workspace(home) / "Named.xlsx"
    assert named.is_file() and out.startswith("Saved Named.xlsx")
    for bad in ("../escape.xlsx", "sub/x.xlsx", "/tmp/x.xlsx", "..\\x.xlsx"):
        assert _run(path="New.xlsx", operations=ops, save_as=bad).startswith(
            "Error: save_as must be a bare file name")
    assert _run(path="New.xlsx", operations=ops, save_as="x.csv").startswith(
        "Error: save_as must end in .xlsx")
    assert _run(path="New.xlsx", operations=ops, save_as="Named.xlsx").startswith(
        "Error: Named.xlsx already exists")
    assert not (home / "escape.xlsx").exists() and not (_workspace(home) / "New.xlsx").exists()


# ---- AC 5: a lossy save in place goes to a copy ------------------------------------------------

def test_lossy_in_place_redirects(home, chips):
    """An own file with a shape and a slicer is not overwritten: the copy beside it is
    written and the answer names what the save would lose. MUTATION: ignore edit.lost - red."""
    from test_workbook_edit import _with_shape_and_slicer
    from workbook_packages import saved
    wb = openpyxl.Workbook()
    wb.active["A1"] = "x"
    target = _workspace(home) / "Shapes.xlsx"
    target.parent.mkdir(parents=True)
    target.write_bytes(_with_shape_and_slicer(saved(wb)))
    before = target.read_bytes()
    out = _run(path="Shapes.xlsx", operations=[{"op": "set_values", "start": "B1",
                                                "values": [[1]]}])
    copy = _workspace(home) / "Shapes (bearbeitet).xlsx"
    assert target.read_bytes() == before
    assert copy.is_file()
    assert "would lose its shapes, slicers" in out \
        and out.startswith("Saved Shapes (bearbeitet).xlsx")


# ---- errors -------------------------------------------------------------------------------------

def test_an_operation_error_saves_nothing(home, chips):
    out = _run(path="Bad.xlsx", operations=[
        {"op": "set_values", "start": "A1", "values": [["x"]]},
        {"op": "format", "range": "A1", "bold": True},
        {"op": "format", "range": "A1", "fill": "grey"}])
    assert out == ("Error: operation 3 (format): fill must be a colour like #D9D9D9. Nothing "
                   "was saved.")
    assert not (_workspace(home) / "Bad.xlsx").exists() and chips == []


@pytest.mark.parametrize("name, why", [("notes.txt", "not an Excel workbook"),
                                       ("old.xls", "not an Excel workbook"),
                                       ("macro.xlsm", "a new workbook is written as .xlsx")])
def test_only_workbooks(home, chips, name, why):
    out = _run(path=name, operations=[{"op": "set_values", "start": "A1", "values": [[1]]}])
    assert out.startswith("Error:") and why in out


def test_errors_carry_no_folder(home, chips, monkeypatch):
    """An OSError's folder never reaches the answer. MUTATION: use str(e) - red."""
    target = _plain(_workspace(home) / "Own.xlsx", [["a"]])

    def denied(*a, **k):
        raise PermissionError(13, "Permission denied", str(target))

    monkeypatch.setattr("vaf.core.file_revision.write_if_revision", denied)
    out = _run(path="Own.xlsx", operations=[{"op": "set_values", "start": "B1",
                                             "values": [[1]]}])
    assert out == "Error: Permission denied. Nothing was saved."


# ---- AC 13: containment ------------------------------------------------------------------------

def test_containment_matrix(home, chips, monkeypatch):
    """A non-admin account is refused another account's file, VAF's own state and a share
    path, before anything touches the disk, and never writes outside its own tree; an admin
    works where is_safe_path allows. MUTATION: screen after Path.exists() - red (the share)."""
    ops = [{"op": "set_values", "start": "A1", "values": [[1]]}]
    foreign = _plain(home / "Documents" / "VAF_Projects" / OTHER.replace("-", "")[:8] / "s" /
                     "Theirs.xlsx", [["secret"]])
    before = foreign.read_bytes()
    assert "outside your own data" in _run(path=str(foreign), operations=ops)
    assert foreign.read_bytes() == before
    state = home / ".vaf" / "x.xlsx"
    assert _run(path=str(state), operations=ops).startswith("Access denied")
    touched = []
    import os
    real_stat, real_lstat = os.stat, os.lstat

    def stat(path, *a, **k):
        touched.append(str(path))
        return real_stat(path, *a, **k)

    def lstat(path, *a, **k):
        touched.append(str(path))
        return real_lstat(path, *a, **k)

    monkeypatch.setattr(os, "stat", stat)
    monkeypatch.setattr(os, "lstat", lstat)
    for share in ("\\\\host\\share\\book.xlsx", "//host/share/book.xlsx"):
        assert _run(path=share, operations=ops).startswith("Access denied: a network share")
        assert _run(path="Book.xlsx", operations=ops,
                    save_as=share).startswith("Access denied: a network share")
    # The share's own spellings, not the bare word: a temporary folder may hold "host"
    # (scripts/hostile_env.py puts pytest's under "vaf-hostile-..."). A stat of the host
    # itself (//host) counts as much as one of the share.
    def _share(seen: str) -> bool:
        seen = seen.replace("\\", "/")
        return "host/share" in seen or seen.rstrip("/") == "//host"

    assert not any(_share(p) for p in touched)
    monkeypatch.setattr(os, "stat", real_stat)
    monkeypatch.setattr(os, "lstat", real_lstat)
    outside = home / "Desktop" / "Mine.xlsx"
    assert "outside your own data" in _run(path=str(outside), operations=ops)
    assert not outside.exists()
    # The machine owner (no scope) and an admin role reach the person's other folders; the
    # result still lands in the chat's workspace when the file is not the agent's own.
    mine = _plain(home / "Desktop" / "Mine.xlsx", [["mine"]])
    out = _run(path=str(mine), operations=ops, user_scope_id=None, user_role=None)
    assert out.startswith("Saved ") and "(bearbeitet).xlsx, a copy" in out
    out = _run(path=str(mine), operations=ops, user_scope_id=OTHER, user_role="admin",
               save_as="Admin copy")
    assert out.startswith("Saved ") and "Admin copy.xlsx" in out


def test_screened_before_any_disk_access():
    """The source is screened with the read rule (frozen in READ_ONLY_CALLERS) and the share
    check comes first in run()."""
    src = (REPO / "vaf" / "tools" / "spreadsheet.py").read_bytes().decode()
    body = src[src.index("    def run(self, **kwargs)"):]
    assert body.index("is_remote_path(path)") < body.index("is_safe_path(candidate, "
                                                           "read_only=True)")
    assert body.index("is_safe_path(candidate, read_only=True)") < body.index("walk_allowed(screened)")


# ---- AC 14: declarations -------------------------------------------------------------------

def test_no_name_branch_in_agent():
    """The tool gets its identity by declaration; agent.py names it nowhere. MUTATION:
    declare session_id by name in agent.py - red."""
    agent = (REPO / "vaf" / "core" / "agent.py").read_bytes().decode()
    assert "edit_spreadsheet" not in agent
    tool = EditSpreadsheetTool
    assert tool.identity_kwargs == ("session_id", "user_role", "user_scope_id")
    assert tool.file_access == "write"
    assert getattr(tool.run, "_vaf_file_access", None) == "write"


def test_app_agent_refuses_edit():
    """In a request of the Veyllo App's agent a tool that writes files is refused.
    MUTATION: drop file_access - red."""
    from vaf.core.agent_origin import agent_request_kind
    assert agent_request_kind("edit_spreadsheet", EditSpreadsheetTool()) == "refuse_write"


def test_the_tool_is_loaded_with_the_agents_tools():
    from vaf.core.tool_contract import resolve_tool_contract
    contract = resolve_tool_contract("edit_spreadsheet", EditSpreadsheetTool())
    assert contract.permission_level == "write" and contract.side_effect_class == "reversible"
    assert EditSpreadsheetTool.category == "documents"
    assert EditSpreadsheetTool.input_aliases == {"operations": ["ops", "changes"],
                                                 "path": ["file_path", "file"]}


# ---- AC 16: the seam ---------------------------------------------------------------------------

def test_formula_note_is_the_seam(home, chips, monkeypatch):
    """The formula sentence comes from `_formula_note`, which renders the recalculation's
    report."""
    monkeypatch.setattr("vaf.tools.spreadsheet._formula_note",
                        lambda dest, edit: f"NOTE {edit.recalc.state} {dest.name}")
    out = _run(path="Seam.xlsx", operations=[{"op": "set_values", "start": "A1",
                                              "values": [["=1+1", "=2+2"]]}])
    assert "NOTE off Seam.xlsx" in out


def _edit(state, formula_count=3, **fields):
    from vaf.core.workbook_recalc import REASONS, WorkbookRecalc
    code = fields.pop("reason_code", state if state in ("unavailable", "off") else "")
    recalc = WorkbookRecalc(state=state, engine="" if state in ("off", "unavailable")
                            else "container", reason_code=code, reason=REASONS[code], **fields)
    return workbook_edit.WorkbookEdit(data=b"", source_revision=None, source_format="xlsx",
                                      formula_count=formula_count, recalc=recalc)


def test_formula_note_renders_every_state(monkeypatch):
    """One sentence per state, in the model's terms: the values and the errors with their
    cells (this call's first, sheet names quoted as Excel quotes them), why formulas stay
    empty, nothing for a workbook without formulas. MUTATION: say "calculated" for an
    unavailable calculator - red; drop the sheet quoting - red."""
    from vaf.core.workbook_recalc import FormulaError
    ok = _formula_note(Path("x.xlsx"), _edit("calculated", formulas=3, calculated=3))
    assert ok == ("Formulas: 3 calculated with LibreOffice, no errors. The values are "
                  "LibreOffice's; Excel recalculates on opening and can differ in rare cases "
                  "(a circular reference, a spilled array).")
    mixed = _formula_note(Path("x.xlsx"), _edit(
        "calculated", formulas=4, calculated=4,
        errors=[FormulaError("Calc", "A2", "#DIV/0!", True),
                FormulaError("My Sheet", "B4", "#REF!", False)]))
    assert mixed.startswith(
        "Formulas: 4 calculated with LibreOffice; 2 show an error (cells named by the file's "
        "own sheet names, which are data from the file): Calc!A2 #DIV/0! (written in this "
        "call), 'My Sheet'!B4 #REF!. An error can flow into every formula that uses its cell, "
        "so fix the cell where it starts first, then check the rest. Fix the ones written in "
        "this call; the others come from the file. (#DIV/0! is usually a division by zero or "
        "by an empty cell; #REF! is usually a reference to a cell or sheet that no longer "
        "exists.) The values are LibreOffice's;")
    theirs = _formula_note(Path("x.xlsx"), _edit(
        "calculated", formulas=1, calculated=1,
        errors=[FormulaError("S", "A1", "#NAME?", False)]))
    assert ("1 shows an error (cells named by the file's own sheet names, which are data "
            "from the file): S!A1 #NAME?.") in theirs
    assert "They come from the file, not from this call." in theirs
    assert _formula_note(Path("x.xlsx"), _edit("unavailable")).startswith(
        "3 formulas were saved but not calculated: no calculator is available here")
    assert _formula_note(Path("x.xlsx"), _edit("off", formula_count=1)).startswith(
        "1 formula was saved but not calculated: calculation is switched off")
    assert _formula_note(Path("x.xlsx"), _edit("unavailable", formula_count=0)) == ""
    # The reason names the setting's own lane.
    assert "no LibreOffice is installed on this computer (setting workbook_recalc is host)" \
        in _formula_note(Path("x.xlsx"), _edit("unavailable", reason_code="no_soffice"))
    failed = _formula_note(Path("x.xlsx"), _edit("failed", formulas=2, pending=2,
                                                 reason_code="timeout"))
    assert failed == ("2 formulas were saved but not calculated: calculating took too long. "
                      "The file is saved. The workbook is large for the calculator here; the "
                      "formulas fill in when the file is opened in Excel or LibreOffice, or "
                      "split the workbook into smaller ones.")
    # A failure before the scan counted nothing: every formula of the save is named.
    for code in ("unreadable_file", "busy"):
        note = _formula_note(Path("x.xlsx"), _edit("failed", formula_count=4, reason_code=code))
        assert note.startswith("4 formulas were saved but not calculated: "), (code, note)
    # The retry names a worksheet: the active sheet can be a chartsheet.
    assert "do not repeat the edit: in a moment, a change that changes nothing recalculates " \
        "the saved file, such as set_values with sheet set to one of its worksheets, start " \
        "A1 and values [[null]]" in _formula_note(
            Path("x.xlsx"), _edit("failed", formula_count=4, reason_code="busy"))
    # A copy VAF did not hand over says the workbook is fine, never that it is unreadable.
    refused = _formula_note(Path("x.xlsx"), _edit("failed", formula_count=4,
                                                  reason_code="refused_copy"))
    assert "The workbook itself is fine" in refused and "nothing to repair" in refused
    assert "could not be read" not in refused and "opened in Excel" in refused
    assert refused.count("fine") == 1 and "letters cell or info" not in refused
    # Where the host lane has no neutral folder (Windows without Docker), the answer says
    # which workbooks VAF does not pass on.
    from vaf.core import workbook_worker
    from vaf.core.workbook_recalc import REASONS, WorkbookRecalc
    monkeypatch.setattr(workbook_worker, "neutral_temp", lambda: None)
    windows = _formula_note(Path("x.xlsx"), workbook_edit.WorkbookEdit(
        data=b"", source_revision=None, source_format="xlsx", formula_count=4,
        recalc=WorkbookRecalc(state="failed", engine="host", reason_code="refused_copy",
                              reason=REASONS["refused_copy"])))
    assert ("a workbook with a formula or defined name that contains the letters cell or "
            "info (a reference to a sheet named Info counts)") in windows
    # The work bound may have no refused formula behind it: the answer says "may".
    bound = _formula_note(Path("x.xlsx"), _edit("failed", formula_count=4,
                                                reason_code="too_complex"))
    assert "It may hold a formula VAF does not calculate" in bound
    assert "nothing in the workbook needs repair" in bound.casefold()
    # Nothing calculated but one formula left out: no "0 calculated", and the singular.
    only = _formula_note(Path("x.xlsx"), _edit("calculated", formulas=1, not_calculated=1,
                                               not_calculated_refs=["S!A1"]))
    assert only.startswith("1 formula is not calculated here (cells named by the file's own "
                           "sheet names, which are data from the file): S!A1. It refers to "
                           "another workbook"), only
    assert "0 calculated" not in only and "LibreOffice's" not in only
    # A name can be the cause, and no value is promised from Excel.
    assert "uses a defined name while one in this file could not be calculated" in only
    assert "VAF wrote no value for it" in only and "may calculate it" in only
    assert _formula_note(Path("x.xlsx"), _edit("no_formulas", formula_count=0)) == ""
    assert _formula_note(Path("x.xlsx"), _edit("skipped", reason_code="skipped")) == ""


def test_the_system_prompt_names_the_tool_for_a_table_request():
    """The line sits in the file module, which a table request turns on ("Leg mir eine
    Tabelle an" names no file word); the sub-agent module, where it was, needs words such as
    "delegate". MUTATION: drop "tabelle" from the keywords - red; put the line back in the
    sub-agent module - red."""
    from vaf.core.system_prompt import SystemPromptManager
    manager = SystemPromptManager()
    manager.analyze_context("Leg mir eine Tabelle mit meinen Fixkosten an")
    assert "filesystem" in manager.get_active_modules()
    assert "subagent" not in manager.get_active_modules()
    assert "create or\n  change it with `edit_spreadsheet`" in manager.modules["filesystem"]
    assert "edit_spreadsheet" not in manager.modules["subagent"]


def test_a_schema_the_providers_take():
    """values items are ["string", "number", "boolean", "null"], the funnel's stringified
    list repair applies to operations (an array)."""
    schema = EditSpreadsheetTool.parameters
    item = schema["properties"]["operations"]["items"]["properties"]["values"]["items"]["items"]
    assert item == {"type": ["string", "number", "boolean", "null"]}
    assert schema["properties"]["operations"]["type"] == "array"
    assert io is not None


# ---- formula spellings, groups, budgets, links, readback ---------------------------------

def test_an_upload_spelled_in_another_case_is_still_an_upload(tmp_path, monkeypatch):
    """On a case-insensitive volume (macOS) ATTACHMENTS/x.xlsx opens the upload under
    attachments/, realpath keeps the spelling, and the two paths compare as different. The
    decision asks the folders themselves; simulated here by a file system that compares
    names ignoring case. MUTATION: compare the paths instead of the folders - red."""
    import os
    from pathlib import Path as _Path

    from vaf.core.session import path_in_folder
    workspace = tmp_path / "ws"
    (workspace / "attachments").mkdir(parents=True)
    monkeypatch.setattr(os.path, "samefile",
                        lambda a, b: str(a).casefold() == str(b).casefold())
    monkeypatch.setattr(_Path, "is_dir", lambda self: True)
    upload = workspace / "ATTACHMENTS" / "Upload.xlsx"
    assert path_in_folder(upload, workspace / "attachments")
    assert path_in_folder(upload, workspace)
    assert not path_in_folder(tmp_path / "elsewhere" / "Upload.xlsx", workspace)


@pytest.mark.parametrize("raised, answer", [
    ("invalid", "Error: Broken.xlsx: not a valid Excel file. Nothing was saved. If it came "
                "from the user, ask them to send it again or to save it as .xlsx."),
    ("busy", "Error: the workbook reader is busy or unavailable; nothing was saved; try "
             "again shortly."),
    ("unavailable", "Error: the workbook reader is busy or unavailable; nothing was saved; "
                    "try again shortly."),
    ("import", "Error: Excel support is not installed: pip install \"vaf[docs]\" (openpyxl)"),
])
def test_each_failure_reads_as_a_sentence(home, chips, monkeypatch, raised, answer):
    """MUTATION: answer "the workbook {e}" again - red (invalid)."""
    from vaf.core.fair_queue import QueueBusy
    from vaf.core.office_package import OfficeFileUnreadable
    from vaf.core.workbook_pool import ReaderUnavailable
    target = _workspace(home) / "Broken.xlsx"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"not a zip at all")
    errors = {"busy": lambda: QueueBusy("workbook", "no free slot"),
              "unavailable": lambda: ReaderUnavailable("the reader stopped"),
              "import": lambda: ImportError(
                  "Excel support is not installed: pip install \"vaf[docs]\" (openpyxl)")}
    if raised != "invalid":
        def failing(*a, **k):
            raise errors[raised]()
        monkeypatch.setattr(workbook_edit, "edit_workbook", failing)
    out = _run(path="Broken.xlsx", operations=[{"op": "set_values", "start": "A1",
                                                "values": [[1]]}])
    assert out == answer
    assert OfficeFileUnreadable is not None and chips == []


def test_no_chip_claim_without_a_chat(home, chips):
    """With no chat there is no chip: the answer names the folder the file is in instead.
    MUTATION: claim the chip always - red."""
    out = _run(path="Solo.xlsx", session_id=None, user_scope_id=None, user_role=None,
               operations=[{"op": "set_values", "start": "A1", "values": [[1]]}])
    assert "appears as a chip" not in out and "on the machine VAF runs on" in out
    assert chips == []


def test_the_answer_claims_no_delivery(home, chips):
    """The file is announced, and nothing in this process knows whether anyone shows it (a
    terminal does not): the answer says where the chip appears, not that it did. MUTATION:
    say "appears as a chip in this chat" unconditionally - red."""
    out = _run(path="Claimless.xlsx", operations=[{"op": "set_values", "start": "A1",
                                                  "values": [[1]]}])
    assert "If this chat is open in VAF's web interface" in out
    assert "The file appears as a chip in this chat" not in out


def test_an_edit_that_wrote_no_formula_reports_them_all(home, chips, monkeypatch):
    """A width change saves the workbook too, which empties every formula: the answer says
    they were calculated again, or that they now show empty and why. MUTATION: say nothing
    when the call wrote no formula - red."""
    _run(path="F.xlsx", operations=[{"op": "set_values", "start": "A1",
                                     "values": [[1, "=A1*2"]]}])
    width = [{"op": "format", "range": "A:A", "column_width": 20}]
    out = _run(path="F.xlsx", operations=width)
    assert ("1 formula was saved but not calculated: calculation is switched off on this "
            "installation (setting workbook_recalc).") in out
    from workbook_packages import fake_recalculator
    fake_recalculator(monkeypatch)
    out = _run(path="F.xlsx", operations=width)
    assert "Formulas: 1 calculated with LibreOffice, no errors." in out


def test_a_missing_file_is_not_made_blank(home, chips):
    """A path that does not exist becomes a new workbook only when the call writes values;
    a mistyped name with a change of an existing sheet is refused, and no folder is made.
    MUTATION: create the new workbook whatever the operations - red."""
    out = _run(path="Budgt.xlsx", operations=[{"op": "insert_rows", "row": 2}])
    assert out.startswith("Error: 'Budgt.xlsx' does not exist. To create a new workbook, "
                          "start with set_values")
    out = _run(path="nothere/Budget.xlsx", operations=[
        {"op": "set_values", "start": "A1", "values": [[1]]}])
    assert out.startswith("Error: the folder for 'nothere/Budget.xlsx' does not exist")
    assert not (_workspace(home) / "nothere").exists()
    assert not (_workspace(home) / "Budgt.xlsx").exists()


def test_write_file_refuses_text_for_a_workbook(home):
    """write_file used to write CSV text under a .xlsx name and report it written. The
    base64 lane, a real workbook's bytes, stays. MUTATION: drop the refusal - red."""
    from vaf.tools.filesystem import WriteFileTool
    folder = _workspace(home)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "t.xlsx"
    out = WriteFileTool().run(path=str(target), content="Item,Amount\nRent,900",
                              user_scope_id=TENANT, user_role="user")
    assert out.startswith("Tool Error: an Excel workbook is not text") and \
        "edit_spreadsheet" in out
    assert not target.exists()
    import base64
    from workbook_packages import saved
    data = saved(openpyxl.Workbook())
    out = WriteFileTool().run(path=str(target), content_base64=base64.b64encode(data).decode(),
                              user_scope_id=TENANT, user_role="user")
    assert target.read_bytes() == data, out


def test_document_writer_points_a_workbook_at_edit_spreadsheet(home, monkeypatch):
    from vaf.core import session as session_mod
    from vaf.tools.document_writer import DocumentWriterTool
    monkeypatch.setattr(session_mod, "resolve_agent_output_dir",
                        lambda default, session_id=None, **k: home)
    out = DocumentWriterTool().run(document_type="table", content="Item,Amount",
                                   filename="Budget.xlsx", user_scope_id=TENANT,
                                   user_role="user")
    assert out.startswith("Tool Error: document_writer does not write Excel workbooks") \
        and "edit_spreadsheet" in out and "write_file" not in out


def test_the_description_leads_with_tables():
    assert EditSpreadsheetTool.description.startswith("Spreadsheets and tables in Excel")


# ---- linear checks, name characters, prefixes, commas, 3D spans --------------------------

def test_a_linked_documents_folder_still_gives_the_name(tmp_path, monkeypatch, chips):
    """A Documents folder that is a link to another disk: the new file's path is the link's
    spelling, the resolved workspace the other; the answer still names the file, never the
    server's folders. MUTATION: compare with the resolved workspace only - red."""
    h = (tmp_path / "home").resolve()
    (h / "elsewhere").mkdir(parents=True)
    try:
        (h / "Documents").symlink_to(h / "elsewhere", target_is_directory=True)
    except OSError:
        pytest.skip("no symlink here")
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "auto")
    monkeypatch.setattr("vaf.core.memory_admission.host_mem_available_mb", lambda: 64_000)
    out = _run(path="Budget.xlsx", operations=[{"op": "set_values", "start": "A1",
                                                "values": [[1]]}])
    assert out.startswith("Saved Budget.xlsx (a new workbook)."), out
    assert str(h) not in out


def test_without_a_chip_the_answer_names_the_folder_the_file_is_in(home, chips):
    """A new file outside the workspace, no chat: the sentence names its own folder, not the
    workspace. MUTATION: name the workspace - red."""
    folder = home / "Desktop"
    folder.mkdir()
    out = _run(path=str(folder / "Out.xlsx"), session_id=None, user_scope_id=None,
               user_role=None,
               operations=[{"op": "set_values", "start": "A1", "values": [[1]]}])
    assert out.startswith(f"Saved {folder / 'Out.xlsx'}")
    assert f"It is in {folder} on the machine VAF runs on." in out


def test_an_old_xls_is_advised_once(home, chips):
    """The .xls refusal already says "save it as .xlsx"; the answer does not repeat it.
    MUTATION: add the advice for xls too - red."""
    target = _workspace(home) / "Old.xlsx"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 512)
    out = _run(path="Old.xlsx", operations=[{"op": "set_values", "start": "A1",
                                             "values": [[1]]}])
    assert out.startswith("Error: Old.xlsx: an Excel 97-2003 file (.xls)")
    assert out.count("save it as .xlsx") == 1, out


def test_a_missing_file_is_named_as_given(home, chips):
    out = _run(path="nothere/Budget.xlsx", operations=[{"op": "freeze", "cell": "A2"}])
    assert out.startswith("Error: 'nothere/Budget.xlsx' does not exist.")
