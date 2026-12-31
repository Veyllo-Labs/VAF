# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The agent's spreadsheet tool: creates or changes an Excel workbook through the framework's
`vaf.edit_workbook` (vaf/core/workbook_edit.py) and saves the result in the chat's workspace,
where it shows as a file the person opens in the spreadsheet viewer and downloads.

The tool is the path policy around the primitive, nothing of openpyxl: which file is read,
where the result goes, the revision-safe write and the chat's file chip.

- A relative ``path`` means the chat's workspace (the output folder of a lane without a
  chat). A path that does not exist is a new ``.xlsx``.
- A file inside the workspace (not a chat attachment) is the agent's own and is replaced in
  place, atomically, and only while it is still at the revision that was read.
- Any other file (another folder of the person's, an upload under a chat's
  ``attachments/``, a room's shared folder) is never written: the result goes to
  ``<stem> (bearbeitet)<ext>`` in the workspace (`vaf.core.file_revision.workspace_copy_path`),
  the copy the grid editor's save of an attachment also writes
  (`vaf.core.session.is_chat_attachment`), so the lanes converge on one copy.
- An own file whose save would lose content openpyxl cannot write (shapes, slicers,
  threaded comments, measured) goes to that copy beside it instead, as the editor's lossy
  save does.
- ``save_as`` names the result in the workspace; it never replaces an existing file.

After every save the framework recalculates the formulas (`WorkbookEdit.recalc`) and the
answer says what came of it (`_formula_note`): the values, and the formulas that show an
error with their cells, those this call wrote first.

The per-user boundary is the framework's: ``file_access = "write"`` installs the write jail
around `run`, so a source in a skill folder, which only the read jail opens, is refused (a
named boundary). The source is screened with the read rule before anything touches the
disk, and the destination with the write rule right before the write.
"""
from __future__ import annotations

import os
from contextlib import nullcontext
from pathlib import Path
from typing import Dict, List

from vaf.tools.base import BaseTool

_SUFFIXES = (".xlsx", ".xlsm")


# The errors the answer names; the rest are counted.
_ERRORS_NAMED = 20
_REFS_NAMED = 10
# What each error usually means, for the model's next step.
_ERROR_HINTS = {
    "#DIV/0!": "a division by zero or by an empty cell",
    "#REF!": "a reference to a cell or sheet that no longer exists",
    "#NAME?": ("an unknown function or name (function names are English, as the file stores "
               "them)"),
    "#VALUE!": "a value of the wrong kind, such as text in arithmetic",
    "#N/A": "a lookup that found nothing",
    "#NUM!": "a number out of range",
    "#NULL!": "two ranges that do not meet",
}
# The next step a failed calculation leaves, by its reason code.
_FAILED_NEXT = {
    "busy": ("For the values, do not repeat the edit: in a moment, a change that changes "
             "nothing recalculates the saved file, such as set_values with sheet set to one of "
             "its worksheets, start A1 and values [[null]]."),
    "timeout": ("The workbook is large for the calculator here; the formulas fill in when the "
                "file is opened in Excel or LibreOffice, or split the workbook into smaller "
                "ones."),
    "no_time": ("The edit used the request's time; a smaller edit leaves time for the "
                "calculation, and the formulas fill in when the file is opened in Excel or "
                "LibreOffice."),
    "too_large": ("The values would pass the file's size limit; the formulas fill in when the "
                  "file is opened in Excel or LibreOffice, or split the workbook into smaller "
                  "ones."),
    "too_complex": ("Nothing in the workbook needs repair. It may hold a "
                    "formula VAF does not calculate (one that refers to another workbook or "
                    "reads the computer, such as CELL or INFO), or simply more or longer "
                    "formulas than VAF checks within its limit. The formulas fill in when the "
                    "file is opened in Excel or LibreOffice. Splitting the workbook into "
                    "smaller ones can bring the work within the limit; a formula VAF does "
                    "not calculate stays empty either way."),
    "refused_copy": ("The workbook itself is fine; there is nothing to repair, and its "
                     "formulas fill in when the file is opened in Excel or LibreOffice."),
}
# Where LibreOffice runs on this computer without a neutral folder (Windows without Docker,
# or no private temporary folder): the strict rule of vaf/core/workbook_recalc.py `prepare`.
_STRICT_NEXT = (" On this computer VAF does not pass on a workbook with a formula or defined "
                "name that contains the letters cell or info (a reference to a sheet named "
                "Info counts), unless LibreOffice runs through Docker.")
_FILE_NAMES = "(cells named by the file's own sheet names, which are data from the file)"
_WHY_ONE = ("It refers to another workbook or a pivot table, reads the computer it runs on, "
            "would fetch or run something, reads a sheet's position while the workbook has "
            "a chart sheet, is stored in a way VAF reads differently from the file, depends "
            "on a cell like that, uses a defined name while one in this file could not be "
            "calculated, or gave a value this file cannot store. VAF wrote no value for it: "
            "it shows empty until the file is opened in Excel, which may calculate it when "
            "what it needs is there.")
_WHY_MANY = ("They refer to another workbook or a pivot table, read the computer they run on, "
             "would fetch or run something, read a sheet's position while the workbook has "
             "a chart sheet, are stored in a way VAF reads differently from the file, depend "
             "on a cell like that, use a defined name while one in this file could not be "
             "calculated, or gave a value this file cannot store. VAF wrote no value for "
             "them: they show empty until the file is opened in Excel, which may calculate "
             "them when what they need is there.")


def _named(refs: list, total: int) -> str:
    text = ", ".join(refs[:_REFS_NAMED])
    if total > min(len(refs), _REFS_NAMED):
        text += f" and {total - min(len(refs), _REFS_NAMED):,} more"
    return text


def _formulas(count: int, verb: str) -> str:
    """"1 formula was" / "3 formulas were", for ``verb`` "was" or "is"."""
    if count == 1:
        return f"1 formula {verb}"
    return f"{count:,} formulas " + {"was": "were", "is": "are"}[verb]


def _formula_note(dest: Path, edit) -> str:
    """What the recalculation after the save did (`WorkbookEdit.recalc`), for the model:
    the values computed and the formulas that show an error with their cells, those this
    call wrote first, the root cause first; why formulas stay empty when no calculator is
    here, it is switched off or it failed; "" for a workbook without formulas. Sheet names
    in the lists come from the file and are framed as its data."""
    from vaf.core.workbook_edit import _quote_sheet
    recalc = edit.recalc
    parts = []
    if recalc.state == "calculated":
        errors = recalc.errors
        total = len(errors) + recalc.errors_more
        head = f"Formulas: {recalc.calculated:,} calculated with LibreOffice"
        if total:
            shown = [f"{_quote_sheet(e.sheet)}!{e.ref} {e.code}"
                     + (" (written in this call)" if e.written else "")
                     for e in errors[:_ERRORS_NAMED]]
            listed = ", ".join(shown)
            if total > len(shown):
                listed += f" and {total - len(shown):,} more"
            # The listed errors come written-first, so the unlisted ones may be of either
            # kind: the advice names only what the list shows.
            ours = any(e.written for e in errors)
            if ours and any(not e.written for e in errors):
                advice = "Fix the ones written in this call; the others come from the file."
            elif ours:
                advice = "Fix the ones written in this call."
            else:
                advice = "They come from the file, not from this call."
            what = "1 shows an error" if total == 1 else f"{total:,} show an error"
            codes = []
            for e in errors:
                if e.code in _ERROR_HINTS and e.code not in codes:
                    codes.append(e.code)
            hints = "; ".join(f"{code} is usually {_ERROR_HINTS[code]}" for code in codes)
            parts.append(f"{head}; {what} {_FILE_NAMES}: {listed}. An error can flow into "
                         "every formula that uses its cell, so fix the cell where it starts "
                         f"first, then check the rest. {advice}"
                         + (f" ({hints}.)" if hints else ""))
        elif recalc.calculated:
            parts.append(head + ", no errors.")
    elif recalc.state in ("unavailable", "off"):
        if edit.formula_count:
            parts.append(f"{_formulas(edit.formula_count, 'was')} saved but not calculated: "
                         f"{recalc.reason}. They show empty in the viewer and in read_file "
                         "until the file is opened in Excel or LibreOffice, which calculate "
                         "them on opening. Formula errors could not be checked.")
    elif recalc.state == "failed":
        # A failure before the scan (busy, an unreadable part) counted nothing: every
        # formula of the saved workbook is still without a value.
        count = recalc.pending if recalc.pending else edit.formula_count
        if count:
            nxt = _FAILED_NEXT.get(recalc.reason_code, "The formulas fill in when the file "
                                                       "is opened in Excel or LibreOffice.")
            if recalc.reason_code == "refused_copy" and recalc.engine == "host":
                from vaf.core.workbook_worker import neutral_temp
                if neutral_temp() is None:
                    nxt += _STRICT_NEXT
            parts.append(f"{_formulas(count, 'was')} saved but not calculated: "
                         f"{recalc.reason}. The file is saved. {nxt}")
    if recalc.not_calculated:
        refs = _named(recalc.not_calculated_refs, recalc.not_calculated)
        why = (_WHY_ONE if recalc.not_calculated == 1 else _WHY_MANY)
        parts.append(f"{_formulas(recalc.not_calculated, 'is')} not calculated here "
                     f"{_FILE_NAMES}: {refs}. {why}")
    if recalc.state == "calculated" and recalc.calculated:
        parts.append("The values are LibreOffice's; Excel recalculates on opening and can "
                     "differ in rare cases (a circular reference, a spilled array).")
    return " ".join(parts)


class EditSpreadsheetTool(BaseTool):
    name = "edit_spreadsheet"
    category = "documents"
    permission_level = "write"
    side_effect_class = "reversible"
    identity_kwargs = ("session_id", "user_role", "user_scope_id")
    file_access = "write"
    # The answer carries the readback, which the funnel's 2,000-character cap would cut in
    # the middle; the tool bounds its own answer (`_ANSWER_MAX`).
    result_is_deliverable = True
    failure_openers = ("Error:", "Access denied:", "Invalid path")
    description = (
        "Spreadsheets and tables in Excel: creates or changes a workbook (.xlsx, .xlsm), "
        "for any table the user wants as an Excel file. Writes values and formulas, "
        "formats cells (bold, colours, number formats, borders, merges, column widths, row "
        "heights), adds and renames sheets, inserts rows (every reference moves as in "
        "Excel) and freezes panes, in one call of a list of operations, all or nothing. "
        "The result is saved in this chat's workspace and shows as a file the user can open "
        "and download; a workbook from elsewhere (an upload, another folder) is never "
        "changed, the edit goes to a copy in the workspace. The answer shows the changed "
        "rows with the formulas' results and names every formula that shows an error "
        "(#DIV/0!, #REF!, #NAME?). To read a workbook use read_file (sheet=, "
        "start_line=), which shows the values as Excel shows them, with their formulas.\n"
        "Operations (A1 ranges; sheet defaults to the active sheet):\n"
        "- {op: set_values, start: \"A1\", values: [[...], ...]}: \"=...\" is a formula, "
        "\"'...\" literal text, \"2026-03-01\" a date, \"\" empties a cell, null leaves it.\n"
        "- {op: format, range, bold, italic, underline, strike, font_size, font_color: "
        "\"#RRGGBB\", fill: \"#RRGGBB\", number_format, align, valign, wrap, border: "
        "thin|medium|thick|double|dashed|dotted|none, border_color, merge, column_width, "
        "row_height}\n"
        "- {op: add_sheet, name, index}, {op: rename_sheet, sheet, name}, "
        "{op: insert_rows, row, count, sheet}, {op: freeze, cell: \"A2\"}\n"
        "Formulas are written as the file stores them: English function names and commas "
        "between arguments (=SUM(B2:B4), not =SUMME(B2;B4)). Formulas that fetch from the "
        "internet or run a program (WEBSERVICE, IMAGE, RTD, CALL, links to other workbooks, "
        "DDE) are refused."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": (
                "The workbook: a path relative to this chat's workspace, or an absolute "
                "path. A file that does not exist is created (.xlsx).")},
            "operations": {"type": "array", "description": (
                "The operations, applied in order to one load and saved once."),
                "items": {"type": "object", "properties": {
                    "op": {"type": "string", "enum": ["set_values", "format", "add_sheet",
                                                      "rename_sheet", "insert_rows",
                                                      "freeze"]},
                    "sheet": {"type": "string"},
                    "start": {"type": "string"},
                    "range": {"type": "string"},
                    "cell": {"type": "string"},
                    "name": {"type": "string"},
                    "row": {"type": "integer"},
                    "count": {"type": "integer"},
                    "index": {"type": "integer"},
                    "values": {"type": "array", "items": {"type": "array", "items": {
                        "type": ["string", "number", "boolean", "null"]}}},
                }, "required": ["op"]}},
            "save_as": {"type": "string", "description": (
                "Optional: a bare file name in this chat's workspace for the result, "
                "instead of the file itself or its copy.")},
        },
        "required": ["path", "operations"],
    }
    input_aliases = {"operations": ["ops", "changes"], "path": ["file_path", "file"]}
    input_examples: List[Dict] = [
        {"path": "Budget.xlsx", "operations": [
            {"op": "set_values", "start": "A1",
             "values": [["Item", "Amount"], ["Rent", 900], ["Food", 250],
                        ["Total", "=SUM(B2:B3)"]]},
            {"op": "format", "range": "A1:B1", "bold": True, "fill": "#D9D9D9"},
            {"op": "freeze", "cell": "A2"}]},
        {"path": "Report.xlsx", "operations": [
            {"op": "insert_rows", "sheet": "Data", "row": 6, "count": 1},
            {"op": "set_values", "sheet": "Data", "start": "A6", "values": [["New", 120]]}]},
    ]

    # The answer's ceiling: the readback is at most 4,000 characters, the changes and
    # warnings are cut to what is left.
    _ANSWER_MAX = 9_000

    def run(self, **kwargs) -> str:
        from vaf.core.path_jail import (PathEscape, describe_error, is_remote_path,
                                        portable_entry_name)

        path = str(kwargs.get("path") or "").strip()
        operations = kwargs.get("operations")
        save_as = kwargs.get("save_as")
        session_id = str(kwargs.get("session_id") or "").strip() or None
        scope = kwargs.get("user_scope_id")
        if not path:
            return "Error: path is missing: name the workbook (e.g. Budget.xlsx)."
        from vaf.tools.filesystem import (REMOTE_PATH_REFUSAL, is_missing, is_safe_path,
                                          walk_allowed)
        # A share or device path is refused while it is text, before anything below asks
        # the disk about the source or a destination derived from it.
        if is_remote_path(path) or is_remote_path(str(save_as or "")):
            return REMOTE_PATH_REFUSAL
        # The path is text until the screen has answered: a share path is refused before
        # anything resolves it (is_safe_path asks is_remote_path first).
        workspace = self._workspace(session_id, scope)
        candidate = os.path.expanduser(path)
        if not os.path.isabs(candidate):
            candidate = str(workspace / candidate)
        safe, screened = is_safe_path(candidate, read_only=True)
        if not safe:
            return screened
        source = Path(screened)
        if source.suffix.lower() not in _SUFFIXES:
            return (f"Error: {source.name} is not an Excel workbook (.xlsx, .xlsm). An .xls "
                    "or .csv is read with read_file; a new workbook is written as .xlsx.")
        # The file it is, judged under its real path too; the reader gets the file this entry
        # opens and never looks for it by name again.
        try:
            entry = walk_allowed(screened).start()
            exists = entry.is_file
            if not exists and not is_missing(entry):
                return f"Error: {source.name} is not a file."
        except PathEscape as e:
            return f"Error: {e}"
        except OSError as e:
            return f"Error: {describe_error(e)}"
        real = Path(entry.real) if exists else source
        # Resolved once and compared with its name, so the folder that was answered for the chat
        # is the one the result goes into.
        from vaf.core.session import folder_where_it_lies
        real_workspace = folder_where_it_lies(workspace)
        if real_workspace is None:
            return ("Error: this chat's folder, or one above it, is a link or cannot be read; "
                    "replace it with an ordinary folder. Nothing was saved.")

        if not exists and source.suffix.lower() != ".xlsx":
            return "Error: a new workbook is written as .xlsx."
        if not exists:
            # A mistyped name would otherwise become a blank workbook beside the real one.
            if isinstance(operations, list) and not any(
                    isinstance(op, dict) and op.get("op") == "set_values" for op in operations):
                return (f"Error: {_quoted(path)} does not exist. To create a new workbook, "
                        "start with set_values; to change an existing one, check its name with "
                        "list_files.")
            if not source.parent.is_dir():
                return (f"Error: the folder for {_quoted(path)} does not exist; pass a bare "
                        "file name for this chat's workspace or an existing folder.")
        # An attachment is never the agent's own, wherever it lies and whether or not this
        # call knows its chat (a workflow step, a sub-agent and an automation run without
        # one): the rule the grid editor's save follows (vaf/core/session.py).
        from vaf.core.session import is_chat_attachment, path_in_folder
        own = exists and path_in_folder(real, real_workspace) \
            and not is_chat_attachment(real, user_scope_id=scope)
        if not exists:
            dest, base, mode = source, None, "new"
        elif own:
            dest, base, mode = real, "source", "own"
        else:
            from vaf.core.file_revision import workspace_copy_path
            dest, base, mode = workspace_copy_path(real, real_workspace), None, "copy"
        if save_as not in (None, ""):
            try:
                name = portable_entry_name(str(save_as))
            except PathEscape:
                return ("Error: save_as must be a bare file name in this chat's workspace, "
                        f"not a path (got {_quoted(save_as)}).")
            wanted = ".xlsx" if not exists else source.suffix.lower()
            suffix = Path(name).suffix.lower()
            if not suffix:
                name += wanted
            elif suffix != wanted:
                return f"Error: save_as must end in {wanted}, the format of the workbook."
            dest, base, mode = real_workspace / name, None, "save_as"
        # The destination with the write rule before anything asks the disk about it, and
        # again right before the write.
        safe, screened = is_safe_path(str(dest))
        if not safe:
            return screened
        if base is None and mode != "new" and dest.exists():
            return (f"Error: {dest.name} already exists in this chat's workspace; edit that "
                    f"file (path={_quoted(_shown(dest, real_workspace, workspace))}) or pass "
                    "another save_as.")

        from vaf.core.fair_queue import QueueBusy
        from vaf.core.office_package import OfficeFileUnreadable
        from vaf.core.workbook_edit import WorkbookOperationError, edit_workbook
        from vaf.core.workbook_pool import ReaderUnavailable
        try:
            with entry.open() if exists else nullcontext() as workbook:
                edit = edit_workbook(workbook, operations, queue_key=scope)
        except WorkbookOperationError as e:
            return f"Error: {e}. Nothing was saved."
        except OfficeFileUnreadable as e:
            name = source.name if exists else dest.name
            # The .xls refusal carries its own advice already ("save it as .xlsx").
            advice = (" If it came from the user, ask them to send it again or to save it as "
                      ".xlsx." if e.reason == "invalid" else "")
            return f"Error: {name}: {e}. Nothing was saved.{advice}"
        except (QueueBusy, ReaderUnavailable):
            return ("Error: the workbook reader is busy or unavailable; nothing was saved; try "
                    "again shortly.")
        except ImportError as e:
            return f"Error: {e}"
        except PathEscape as e:
            return f"Error: {source.name}: {e}. Nothing was saved."
        except OSError as e:
            return f"Error: {describe_error(e)}. Nothing was saved."

        redirected = []
        if mode == "own" and edit.lost:
            from vaf.core.file_revision import edit_copy_path
            dest, base, mode = edit_copy_path(real), None, "lossy"
            redirected = list(edit.lost)
            safe, screened = is_safe_path(str(dest))
            if not safe:
                return screened
            if dest.exists():
                return (f"Error: saving {real.name} would lose its {', '.join(redirected)}, "
                        f"so the edit goes to a copy, and {dest.name} already exists; edit "
                        f"that file (path={_quoted(_shown(dest, real_workspace, workspace))})"
                        ". Nothing was saved.")

        from vaf.core.file_revision import RevisionConflict, write_if_revision
        from vaf.core.path_jail import WriteRefused, place_for_write
        try:
            dest = Path(*place_for_write(dest))
        except WriteRefused:
            return (f"Error: the folder of {dest.name}, or one above it, is a link, and files "
                    "below VAF_Projects are saved only in ordinary folders. Replace the link "
                    "with an ordinary folder, or name the folder it leads to by its own path. "
                    "Nothing was saved.")
        except OSError as e:
            return f"Error: {describe_error(e)}. Nothing was saved."
        safe, screened = is_safe_path(str(dest))
        if not safe:
            return screened
        try:
            write_if_revision(dest, edit.data,
                              edit.source_revision if base == "source" else None)
        except RevisionConflict:
            if base == "source":
                return ("Error: the file changed while it was being edited; nothing was "
                        "saved; call again.")
            return (f"Error: {dest.name} already exists in this chat's workspace; edit that "
                    f"file (path={_quoted(_shown(dest, real_workspace, workspace))}) or pass "
                    "another save_as.")
        except (PathEscape, WriteRefused):
            return (f"Error: the folder of {dest.name} was replaced by a link or another folder "
                    "while the workbook was being saved. Nothing was saved. Check the folder "
                    "with list_files, then call again.")
        except OSError as e:
            return f"Error: {describe_error(e)}. Nothing was saved."

        # Announced, never delivered from here: whether a chip appears is up to whoever
        # listens (VAF's web interface does, a terminal does not). It never raises.
        chip = bool(session_id)
        if chip:
            from vaf.core.agent_events import announce_file
            announce_file(session_id, str(dest), title=dest.name)
        return self._answer(dest, real, mode, edit, redirected, (real_workspace, workspace),
                            chip)

    @staticmethod
    def _workspace(session_id, scope) -> Path:
        from vaf.core.platform import Platform
        from vaf.core.session import resolve_agent_output_dir
        return Path(resolve_agent_output_dir(Platform.documents_dir() / "VAF_Documents",
                                             session_id, user_scope_id=scope))

    def _answer(self, dest: Path, source: Path, mode: str, edit, redirected,
                workspaces: tuple, chip: bool) -> str:
        # The answer names files, not the server's folders: the person often reads it on
        # another device, and path= takes a name relative to the workspace.
        head = f"Saved {_shown(dest, *workspaces)}"
        if mode == "copy":
            head += (f", a copy in this chat's workspace; the original {source.name} is "
                     "unchanged.")
        elif mode == "lossy":
            head += (f", a copy beside the original: saving {source.name} in place would "
                     f"lose its {', '.join(redirected)}, which this editor cannot write. "
                     f"The original is unchanged.")
        elif mode == "new":
            head += " (a new workbook)."
        else:
            head += "."
        tail = []
        if edit.lost and mode != "lossy":
            tail.append(f"This save does not keep the workbook's {', '.join(edit.lost)}; the "
                        "original still has them.")
        note = _formula_note(dest, edit)
        if note:
            tail.append(note)
        if chip:
            tail.append("If this chat is open in VAF's web interface, the file appears there "
                        "as a chip, where the user can open and download it.")
        else:
            # The folder it is really in: a new file may lie outside the workspace.
            tail.append(f"It is in {dest.parent} on the machine VAF runs on.")
        readback = edit.readback
        room = self._ANSWER_MAX - len(head) - sum(len(t) + 1 for t in tail) - len(readback) - 8
        middle = []
        for number, change in enumerate(edit.changes, 1):
            middle.append(f"{number}. {change}")
        middle += [f"Warning: {warning}" for warning in edit.warnings]
        if sum(len(line) + 1 for line in middle) > room:
            # Lines will be cut: the line that says so has to fit under the ceiling too.
            room -= len(f"[{len(middle)} more lines not shown]") + 1
        kept, used = [], 0
        for line in middle:
            if used + len(line) + 1 > room:
                kept.append(f"[{len(middle) - len(kept)} more lines not shown]")
                break
            kept.append(line)
            used += len(line) + 1
        parts = [head, *kept, *tail]
        if readback:
            parts += ["", readback]
        return "\n".join(parts)


def _shown(path: Path, *workspaces: Path) -> str:
    """A file as an answer names it: relative to the chat's workspace when it lies there,
    in whichever spelling of the workspace the path carries. A linked ancestor (a Documents
    folder on another disk) makes the resolved spelling, which an own file or a copy has,
    differ from the one asked for, which a new file has."""
    for workspace in workspaces:
        try:
            return path.relative_to(workspace).as_posix()
        except ValueError:
            continue
    return str(path)


def _quoted(value) -> str:
    text = str(value)
    return ascii(text if len(text) <= 200 else text[:200] + "...")
