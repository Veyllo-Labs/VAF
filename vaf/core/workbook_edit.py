# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Editing an Excel workbook: a list of operations applied to one load, saved once, all or
nothing, in the capped workbook worker.

`edit_workbook(path, operations)` loads the workbook in ``edit`` mode (vaf/core/office_package.py),
applies every operation in order, saves, and renders the rows the operations touched with
`workbook_text`'s own body from the saved bytes. Load, operations, save and that readback are
ONE request of the workbook worker (vaf/core/workbook_pool.py, vaf/core/workbook_worker.py):
one admission in the ``workbook`` queue, bounded by the worker's memory cap, its request
timeout and its CPU limit. This process holds only the input and the output bytes and parses
neither. Measured in-process, one edit (edit-mode load, 100 cells written, 2 rows inserted,
save) of a 120,000-row LibreOffice sheet added 541 MB and took 11.2 s; through
`open_workbook(mode="edit")` that load and the caller's save run in the caller's process,
uncapped. It never writes a file: the caller writes `WorkbookEdit.data`.

The operations (JSON objects; ``sheet`` defaults to the active sheet; ranges are A1):

- ``set_values``: ``start``, ``values`` (a list of rows; a list of plain values is one row).
  A number or a boolean is stored as given; ``"=..."`` is a formula; ``"'..."`` is the rest
  as literal text (Excel's prefix); a strict ISO ``YYYY-MM-DD`` or ``YYYY-MM-DDTHH:MM[:SS]``
  from 1900 on is a date, with the locale short date (id 14), or the short date and time
  (id 22), as its number format when the cell is General; any other string is text, so
  ``00123`` stays ``00123``. ``""`` empties the value and keeps the style; ``null`` leaves
  the cell unchanged, so a sparse block can be written.
- ``format``: ``range`` and any of ``bold``, ``italic``, ``underline``, ``strike``,
  ``font_size`` (1-409), ``font_color`` and ``fill`` (``#RRGGBB``), ``number_format`` (at
  most 255 characters), ``align`` (general, left, center, right), ``valign`` (top, center,
  bottom), ``wrap``, ``border`` (none, thin, medium, thick, double, dashed, dotted: all four
  sides of every cell) with ``border_color``, ``merge`` (true merges and keeps the top-left
  value, false unmerges every merge the range touches), ``column_width`` (0-255 characters,
  stored as Excel stores a width typed in its dialog) and ``row_height`` (0-409 points). Only
  the named properties change: font, fill, border and alignment are copied with the change,
  never replaced whole. A whole-column (``B:B``) or whole-row (``3:3``) range formats the
  used part of it; widths and heights apply to the columns and rows of the range.
- ``add_sheet``: ``name``, optional ``index``.
- ``rename_sheet``: ``sheet``, ``name``. Every reference to the old name is rewritten:
  formulas on every sheet, defined names, validation and conditional format formulas, chart
  series, and internal hyperlink locations.
- ``insert_rows``: ``row`` (1-1,048,576), ``count`` (1-10,000, default 1). Empty rows before
  ``row``, adjusted as Excel adjusts them: formulas on every sheet that point at this sheet,
  defined names, the print titles and print area, merges, row heights, data validations,
  conditional formats (ranges and formulas), tables, the auto filter, the hyperlinks of the
  moved cells, chart series and the freeze when it lies below ``row``. Refused when the
  sheet's last row plus ``count`` passes 1,048,576. openpyxl's own ``insert_rows`` moves
  the cells and adjusts none of these (measured, eleven of them), and it first makes a cell
  for every position of the used range below the row, so the move here is its own.
- ``freeze``: ``cell`` (``A1`` unfreezes).

Formulas come from model text, which a mail or a web page can steer, and go into a file the
person opens in Excel. So a formula written here is refused when it uses, outside a string
literal, a function that fetches from the network or runs a program when the file is opened
or recalculated (`REFUSED_FUNCTIONS`), a reference into another workbook or a path, a DDE
link, or ``LET`` and ``LAMBDA``, whose parameter names need an ``_xlpm.`` encoding this
writer does not produce. Its syntax is checked with openpyxl's tokenizer, which does not
balance parentheses on its own, so the balance is checked here. A function Excel added after
2007 is written with the prefix Excel stores it under (`FUTURE_FUNCTIONS`; ``FILTER`` and
``SORT`` as ``_xlfn._xlws.``), since written bare Excel shows ``#NAME?``. The table is what
LibreOffice 26.8.3.1 writes: one ``=NAME(1)`` per name of openpyxl's ``FORMULAE`` and of
Microsoft's list of such functions, imported from CSV with formulas evaluated
(``soffice --headless --infilter="CSV:44,34,76,1,,1033,false,false,false,false,false,0,true"
--convert-to xlsx``), read back on 2026-11-29; the names it writes with ``_xlfn.`` are the
table, and the Microsoft-listed names LibreOffice does not know are added from that list
(`_FUTURE_NOT_IN_LIBREOFFICE`). Any other unknown name is written as it is, with a warning.

Every save drops every cached formula value and asks the program that opens the file to
calculate on load (measured: ``<v>5</v>`` becomes empty, ``fullCalcOnLoad="1"``). So the same
request recalculates after the save (vaf/core/workbook_recalc.py): LibreOffice computes, and
only the values are written into the saved bytes, before the readback renders them;
``recalc`` says what it did and which formulas show an error, those in ``formula_cells``
(the formulas this edit wrote or rewrote) first. ``recalculate=False``, or the setting
``workbook_recalc`` ``off``, leaves the formula cells empty for a reader that does not
calculate.

The module is stdlib at import time; openpyxl is imported when a workbook is edited.
"""
from __future__ import annotations

import datetime as _dt
import gc
import hashlib
import io
import json
import math
import re
import zipfile
from dataclasses import dataclass, field
from typing import NamedTuple, Optional

from vaf.core.office_package import (OFFICE_OPEN_MAX_BYTES, XLSX_MAX_CELLS,
                                     XLSX_MAX_UNPACKED_BYTES, OfficeFileUnreadable,
                                     _checked_package, _import_openpyxl, _load_workbook,
                                     _package_reader)
from vaf.core.workbook_recalc import WorkbookRecalc

__all__ = ["FUTURE_FUNCTIONS", "MAX_CELLS_PER_EDIT", "MAX_OPERATIONS", "REFUSED_FUNCTIONS",
           "WorkbookEdit", "WorkbookOperationError", "check_operations", "edit_workbook",
           "parse_range", "rewrite_references"]

# ---- limits, each with its reason ---------------------------------------------------------

# One call carries at most this many operations and this much JSON: a model's list, applied
# to one load (a few hundred operations is a large table already).
MAX_OPERATIONS = 200
MAX_OPERATIONS_BYTES = 4 * 1024 * 1024
# Written plus formatted cells of one call. A cell costs about 1 KB in openpyxl once styled,
# so 100,000 stay far inside the worker's cap.
MAX_CELLS_PER_EDIT = 100_000
# Excel's own limits: the characters of a cell's text and of a formula.
MAX_TEXT = 32_767
MAX_FORMULA = 8_192
MAX_ROW = 1_048_576
MAX_COL = 16_384
MAX_INSERT = 10_000
MAX_NUMBER_FORMAT = 255
# What openpyxl's tokenizer may do with brackets in one formula (`_bracket_work`): at most
# this many bracket groups it reads (a structured reference is one, T[[#This Row],[Col]]
# included), and at most this many brackets those reads scan in all (each read scans every
# [ and ] in the rest of the formula). 64 references of the nested form scan about 12,500
# and cost 3.7 ms in one formula; 64 groups scanning 11,840 brackets before 8,000 more
# characters cost about 1.4 ms more than the same formula without them (measured).
MAX_BRACKET_GROUPS = 64
MAX_BRACKET_SCAN = 16_384
# Excel's largest number is 9.99999999999999E+307.
_EXCEL_NUMBER_MAX = 1e308
# The formulas `formula_cells` lists by name; the rest are counted.
FORMULA_CELLS_LISTED = 1_000
# The rows a readback shows past the first one touched.
READBACK_ROWS = 30
READBACK_DEFAULT_CHARS = 4_000
# What one line of `changes` or `warnings` may hold, so the worker's answer stays bounded.
_LINE_MAX = 300
_A1_MAX = 64

# Functions that reach a network service or run a program when the file is opened or
# recalculated in Excel; the formula policy refuses them outside a string literal.
REFUSED_FUNCTIONS = frozenset({
    "WEBSERVICE", "IMAGE", "RTD", "CALL", "REGISTER", "REGISTER.ID", "EXEC",
    "STOCKHISTORY", "TRANSLATE", "DETECTLANGUAGE",
    # LibreOffice's own DDE(): it saves it as a DDE link and opens one when the file opens.
    "DDE",
})
# Of those, the ones that fetch from a network service: the data can be fetched another way.
_NETWORK_FUNCTIONS = frozenset({"WEBSERVICE", "IMAGE", "STOCKHISTORY", "TRANSLATE",
                                "DETECTLANGUAGE"})
# Parameter names of these need an _xlpm. encoding this writer does not produce.
_UNENCODED = frozenset({"LET", "LAMBDA"})
# Written as _xlfn._xlws.NAME.
_XLWS = frozenset({"FILTER", "SORT"})
_FUTURE_IN_LIBREOFFICE = frozenset("""
ACOT ACOTH AGGREGATE ARABIC BAHTTEXT BASE BETA.DIST BETA.INV BINOM.DIST BINOM.INV BITAND
BITLSHIFT BITOR BITRSHIFT BITXOR CEILING.MATH CEILING.PRECISE CHISQ.DIST CHISQ.DIST.RT
CHISQ.INV CHISQ.INV.RT CHISQ.TEST CHOOSECOLS CHOOSEROWS COMBINA CONCAT CONFIDENCE.NORM
CONFIDENCE.T COT COTH COVARIANCE.P COVARIANCE.S CSC CSCH DAYS DECIMAL DROP ENCODEURL
ERF.PRECISE ERFC.PRECISE EXPAND EXPON.DIST F.DIST F.DIST.RT F.INV F.INV.RT F.TEST FILTERXML
FLOOR.MATH FLOOR.PRECISE FORECAST.ETS.SEASONALITY FORECAST.LINEAR GAMMA GAMMA.DIST GAMMA.INV
GAMMALN.PRECISE GAUSS HSTACK HYPGEOM.DIST IFNA IFS ISFORMULA ISOWEEKNUM LOGNORM.DIST
LOGNORM.INV MAXIFS MINIFS MODE.MULT MODE.SNGL MUNIT NEGBINOM.DIST NORM.DIST NORM.INV
NORM.S.DIST NORM.S.INV NUMBERVALUE PDURATION PERCENTILE.EXC PERCENTILE.INC PERCENTRANK.EXC
PERCENTRANK.INC PERMUTATIONA PHI POISSON.DIST QUARTILE.EXC QUARTILE.INC RANDARRAY RANK.AVG
RANK.EQ RRI SEC SECH SEQUENCE SHEET SHEETS SORTBY STDEV.P STDEV.S SWITCH T.DIST T.DIST.2T
T.DIST.RT T.INV T.INV.2T T.TEST TAKE TEXTAFTER TEXTBEFORE TEXTJOIN TEXTSPLIT TOCOL TOROW
UNICHAR UNICODE UNIQUE VAR.P VAR.S VSTACK WEIBULL.DIST WRAPCOLS WRAPROWS XLOOKUP XMATCH XOR
Z.TEST
""".split())
# Listed by Microsoft as stored with _xlfn., unknown to LibreOffice's import.
_FUTURE_NOT_IN_LIBREOFFICE = frozenset("""
ARRAYTOTEXT BINOM.DIST.RANGE BYCOL BYROW FIELDVALUE FORECAST.ETS FORECAST.ETS.CONFINT
FORECAST.ETS.STAT FORMULATEXT GROUPBY ISOMITTED MAKEARRAY MAP PERCENTOF PIVOTBY REDUCE
REGEXEXTRACT REGEXREPLACE REGEXTEST SCAN SKEW.P TRIMRANGE VALUETOTEXT
ANCHORARRAY SINGLE
""".split())
FUTURE_FUNCTIONS = _FUTURE_IN_LIBREOFFICE | _FUTURE_NOT_IN_LIBREOFFICE
# Known to LibreOffice and written by it without a prefix, though not in openpyxl's list.
_PLAIN_NOT_IN_OPENPYXL = frozenset(("IMCOSH", "IMCOT", "IMCSC", "IMCSCH", "IMSEC", "IMSECH",
                                    "IMSINH", "IMTAN"))
_PREFIXES = ("_XLFN._XLWS.", "_XLFN.", "_XLWS.", "_XLL.", "_XLUDF.", "_XLPM.")

_OPS = {
    "set_values": ({"start", "values"}, {"sheet"}),
    "format": ({"range"}, {"sheet", "bold", "italic", "underline", "strike", "font_size",
                           "font_color", "fill", "number_format", "align", "valign", "wrap",
                           "border", "border_color", "merge", "column_width", "row_height"}),
    "add_sheet": ({"name"}, {"index"}),
    "rename_sheet": ({"sheet", "name"}, set()),
    "insert_rows": ({"row"}, {"count", "sheet"}),
    "freeze": ({"cell"}, {"sheet"}),
}
_FORMAT_PROPS = _OPS["format"][1] - {"sheet"}
_ALIGN = ("general", "left", "center", "right")
_VALIGN = ("top", "center", "bottom")
_BORDERS = ("none", "thin", "medium", "thick", "double", "dashed", "dotted")
_COLOR = re.compile(r"#[0-9A-Fa-f]{6}")
_SHEET_FORBIDDEN = set(':\\/?*[]')
_ISO_DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_ISO_DATETIME = re.compile(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?")
# openpyxl refuses these in a cell's text (IllegalCharacterError); Excel cannot store them.
_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
# A loaded package's codes `_package_warnings` names, the vocabulary of `lost`.
LOSS_CODES = ("charts", "images", "shapes", "macros", "form_controls", "slicers",
              "external_links", "threaded_comments")


class WorkbookOperationError(ValueError):
    """An operation that cannot be applied: its text is "operation 3 (format): <reason>"
    (``index`` 0-based, the text counts from 1) and names no path. ``index`` and ``op`` are
    None for a problem of the list as a whole.

    For a caller that words the refusal itself (the grid editor, in the reader's language)
    the error also carries ``code``, one of `CODES`: why a cell's value was refused
    (``refused_function``, ``formula_invalid``, ``text_too_long``, ...), or ``other`` for
    anything that is not about one written value. ``cell`` is that cell (``"B7"``) and
    ``name`` the function a ``refused_function`` or ``unencoded_function`` names; both are
    "" when there is none. The English text stays the model's, with its advice."""

    CODES = ("refused_function", "unencoded_function", "another_workbook", "file_path",
             "dde_link", "hyperlink_target", "semicolon", "decimal_comma",
             "foreign_function", "hidden_character", "at_operator", "formula_too_long",
             "formula_empty", "formula_too_complex", "formula_invalid", "text_too_long",
             "control_character", "number_too_large", "value_type", "merged_cell", "other")

    def __init__(self, index: Optional[int], op: Optional[str], reason: str, *,
                 refusal: Optional[BaseException] = None):
        self.index = index
        self.op = op
        self.reason = reason
        code = getattr(refusal, "code", "other")
        self.code = code if code in self.CODES else "other"
        self.cell = _refused_cell(getattr(refusal, "cell", ""))
        self.name = _refused_name(getattr(refusal, "name", ""))
        if index is None:
            text = f"operations: {reason}"
        else:
            text = f"operation {index + 1} ({op or '?'}): {reason}"
        super().__init__(text)


class _Refusal(ValueError):
    """A value or formula refused for a reason a caller can word itself: ``code`` (one of
    `WorkbookOperationError.CODES`), the ``cell`` it was written to and the function
    ``name`` it names, when known. A ValueError, so every caller that catches one still
    does."""

    def __init__(self, code: str, message: str, *, cell: str = "", name: str = ""):
        super().__init__(message)
        self.code = code
        self.cell = cell
        self.name = name


def _refusal(error: BaseException, message: str, cell: str) -> _Refusal:
    """``error`` again with ``message`` and the cell it was written to, its code kept."""
    return _Refusal(getattr(error, "code", "formula_invalid"), message, cell=cell,
                    name=getattr(error, "name", ""))


_REFUSED_CELL = re.compile(r"[A-Z]{1,3}[1-9][0-9]{0,6}")
_REFUSED_NAME = re.compile(r"[A-Z0-9_.]{1,40}")


def _refused_cell(cell) -> str:
    return cell if isinstance(cell, str) and _REFUSED_CELL.fullmatch(cell) else ""


def _refused_name(name) -> str:
    return name if isinstance(name, str) and _REFUSED_NAME.fullmatch(name) else ""


def _not_recalculated() -> WorkbookRecalc:
    return WorkbookRecalc(state="skipped", reason_code="skipped",
                          reason="the caller asked for no calculation")


@dataclass
class WorkbookEdit:
    """What `edit_workbook` made. ``data`` is the saved workbook, which the caller writes;
    ``source_revision`` the SHA-256 of the bytes read (as `vaf.core.file_revision.revision_of`
    gives it), None for a new workbook. ``recalc`` is the recalculation after the save (a
    `WorkbookRecalc` whose own ``data`` is empty: the values are in ``data`` here)."""

    data: bytes
    source_revision: Optional[str]
    source_format: str
    sheets: list = field(default_factory=list)
    changes: list = field(default_factory=list)
    formula_cells: list = field(default_factory=list)
    formula_count: int = 0
    lost: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    readback: str = ""
    recalc: WorkbookRecalc = field(default_factory=_not_recalculated)


# ---- A1 --------------------------------------------------------------------------------------

class Area(NamedTuple):
    """A parsed A1 range: bounds from 1, ``kind`` ``cell``, ``range``, ``cols`` or ``rows``."""
    min_col: int
    min_row: int
    max_col: int
    max_row: int
    kind: str


_COL = r"\$?([A-Za-z]{1,3})"
_ROW = r"\$?([1-9][0-9]{0,6})"
_A1 = re.compile(rf"{_COL}{_ROW}(?::{_COL}{_ROW})?|{_COL}:{_COL}|{_ROW}:{_ROW}")


def _col_number(letters: str) -> int:
    number = 0
    for char in letters.upper():
        number = number * 26 + ord(char) - 64
    return number


def _col_letters(number: int) -> str:
    letters = ""
    while number:
        number, rest = divmod(number - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


def parse_range(text) -> Area:
    """One A1 cell, range, whole columns (``B:D``) or whole rows (``3:5``), ``$`` allowed, in
    any case, reversed bounds put in order. Columns go up to ``XFD`` and rows up to 1,048,576;
    a row with a leading zero is refused. ValueError otherwise. Not openpyxl's
    ``range_boundaries``, which reads ``A1:CV00000010000`` as 1,000,000 cells."""
    if not isinstance(text, str) or not 0 < len(text) <= _A1_MAX:
        raise ValueError("not an A1 range")
    match = _A1.fullmatch(text)
    if not match:
        raise ValueError(f"{_shown(text)} is not an A1 cell or range")
    c1, r1, c2, r2, cc1, cc2, rr1, rr2 = match.groups()
    if c1 is not None:
        cols = [_col_number(c1), _col_number(c2 or c1)]
        rows = [int(r1), int(r2 or r1)]
        kind = "range" if c2 is not None else "cell"
    elif cc1 is not None:
        cols, rows, kind = [_col_number(cc1), _col_number(cc2)], [1, MAX_ROW], "cols"
    else:
        cols, rows, kind = [1, MAX_COL], [int(rr1), int(rr2)], "rows"
    if max(cols) > MAX_COL:
        raise ValueError(f"{_shown(text)} is past the last column, XFD")
    if max(rows) > MAX_ROW:
        raise ValueError(f"{_shown(text)} is past the last row, {MAX_ROW:,}")
    return Area(min(cols), min(rows), max(cols), max(rows), kind)


def _a1(min_col, min_row, max_col, max_row) -> str:
    first = f"{_col_letters(min_col)}{min_row}"
    if (min_col, min_row) == (max_col, max_row):
        return first
    return f"{first}:{_col_letters(max_col)}{max_row}"


def _shown(value, limit: int = 40) -> str:
    """A value of the model's as an error quotes it: an ASCII repr, cut."""
    text = ascii(value)
    return text if len(text) <= limit else text[:limit - 4] + "...'"


# ---- formulas ------------------------------------------------------------------------------

def _tokens(text: str) -> list:
    from openpyxl.formula.tokenizer import Tokenizer
    return Tokenizer(text).items


# What the tokenizer folds into one whitespace token (it keeps the run's first character).
_SPACES = " \n"


def _spans(source: str, tokens) -> Optional[list]:
    """Each token's (start, end) in ``source``: a whitespace token takes the whole run of
    spaces and line breaks it stands for. None when the tokens do not cover the source
    exactly, which is a text this module leaves as it is."""
    pos, spans = 1, []
    for token in tokens:
        if token.type == "WHITE-SPACE":
            end = pos
            while end < len(source) and source[end] in _SPACES:
                end += 1
            if end == pos:
                return None
        else:
            if not source.startswith(token.value, pos):
                return None
            end = pos + len(token.value)
        spans.append((pos, end))
        pos = end
    return spans if pos == len(source) else None


def _joined(source: str, spans, changed: dict) -> str:
    """``source`` with the tokens in ``changed`` (index -> new text) replaced and every other
    byte as it was, the whitespace runs included."""
    out = [source[:1]]
    for index, (first, last) in enumerate(spans):
        out.append(changed[index] if index in changed else source[first:last])
    return "".join(out)


def _strip_quoted(text: str) -> str:
    """``text`` without its string literals and quoted sheet names: what a DDE ``|`` is
    looked for in when the tokenizer could not read the formula."""
    out, quote = [], None
    for char in text:
        if quote:
            if char == quote:
                quote = None
            continue
        if char in "\"'":
            quote = char
            continue
        out.append(char)
    return "".join(out)


def _bracket_work(text: str) -> tuple:
    """(the bracket groups openpyxl's tokenizer will read in ``text``, the brackets those
    reads scan in all), in one pass that reads the formula as the tokenizer does.

    The tokenizer (openpyxl/formula/tokenizer.py, `_parse`) hands a ``"`` or ``'`` to
    `_parse_string`, whose pattern (a doubled quote inside) consumes the literal or the
    quoted name whole, brackets and the other quote kind included; a ``[`` to
    `_parse_brackets`, which ignores quotes, collects every ``[`` and ``]`` in the rest of
    the formula, sorts them and ends the group where they balance; a ``#`` to `_parse_error`,
    which consumes an error code or raises. Each group read costs the brackets in the rest
    of the formula, so the work is quadratic in the groups (8,000 characters of ``[]``:
    3.0 s for one formula) and a string literal full of brackets after a few groups costs
    each of them its length (64 groups and 8,000 ``]`` in a string: about 100 ms). The
    count stops where the tokenizer would raise, so it never counts less than the tokenizer
    reads. The patterns and the error codes are the tokenizer's own."""
    from openpyxl.formula.tokenizer import Tokenizer
    strings, errors = Tokenizer.STRING_REGEXES, Tokenizer.ERROR_CODES
    length = len(text)
    # The brackets from each position to the end: what a group read there scans.
    after = [0] * (length + 1)
    for index in range(length - 1, -1, -1):
        after[index] = after[index + 1] + (text[index] in "[]")
    groups = scanned = 0
    index = 1 if text.startswith("=") else length
    while index < length:
        char = text[index]
        if char in strings:
            match = strings[char].match(text, index)
            if match is None:
                break                        # an unterminated literal: the tokenizer raises
            index = match.end()
        elif char == "[":
            groups += 1
            scanned += after[index]
            depth, end = 0, None
            for position in range(index, length):
                if text[position] == "[":
                    depth += 1
                elif text[position] == "]":
                    depth -= 1
                    if depth == 0:
                        end = position
                        break
            if end is None:
                break                        # an unmatched [: the tokenizer raises
            index = end + 1
        elif char == "#":
            code = next((code for code in errors if text.startswith(code, index)), None)
            if code is None:
                break                        # no error code: the tokenizer raises
            index += len(code)
        else:
            index += 1
    return groups, scanned


def _hidden_character(text: str) -> Optional[str]:
    """The first character outside a string literal that is whitespace other than a space
    or a line break, or an invisible format character (Unicode Cf): such a character can sit
    inside a function's token, where a name check would not see the function. Both kinds of
    quote are followed: a ``"`` inside a quoted sheet name (``'a"b'!A1``) is part of the name
    and opens no string."""
    import unicodedata
    quote = None
    for char in text:
        if quote == '"':
            if char == '"':
                quote = None
            continue
        if quote == "'":
            if char == "'":
                quote = None
        elif char in "\"'":
            quote = char
            continue
        if (char.isspace() and char not in _SPACES) or unicodedata.category(char) == "Cf":
            return char
    return None


_OPERAND = re.compile(r"(?P<at>@?)(?:(?P<prefix>'(?:[^']|'')+'|[^'!]+)!)?(?P<body>.+)",
                      re.S)
# One sheet or workbook qualifier, matched at a position (never searched for: an unanchored
# search over [^'!:]+ was quadratic, 372 ms for one 8,191-character name).
_QUALIFIER = re.compile(r"('(?:[^']|'')+'|[^'!:]+)!")
# A function's name as Excel stores it: letters, digits, "_" and ".". A name of any other
# character (a Hangul filler, a combining mark) could hide a refused function.
_FUNCTION_NAME = re.compile(r"[A-Za-z0-9_.]+")
_CELL = re.compile(r"(\$?)([A-Za-z]{1,3})(\$?)([0-9]+)")
_ROWREF = re.compile(r"(\$?)([0-9]+)")
_COLREF = re.compile(r"(\$?)([A-Za-z]{1,3})")
_PLAIN_SHEET = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")
_CELL_LIKE = re.compile(r"[A-Za-z]{1,3}[0-9]+|[Rr][0-9]*[Cc]?[0-9]*|[Cc][0-9]*")
# A drive in a quoted qualifier: a letter and a colon before a slash, or before a file name
# with an extension ('C:book.xlsx'). 'A:B' is a 3D reference between two sheets.
_DRIVE_SLASH = re.compile(r"'[A-Za-z]:[\\/]")
_DRIVE_FILE = re.compile(r"'[A-Za-z]:[^']*\.")
# HYPERLINK's target: written as text, to the web, a mail address or a place in the file.
_LINK_TARGETS = ("https://", "http://", "mailto:", "#")
_SEMICOLON = ("uses ; between arguments: write formulas as the file stores them, with commas "
              "and English function names (=SUM(A1,A2), not =SUMME(A1;A2))")


def _function_name(value: str) -> tuple:
    """A FUNC OPEN token's (lead, name): ``A1:INDEX(`` is a reference, a colon and the
    function, so the reference is ``A1:`` and the name ``INDEX``."""
    name = value[:-1]
    lead = ""
    if ":" in name:
        cut = name.rindex(":") + 1
        lead, name = name[:cut], name[cut:]
    return lead, name


def _base_name(name: str) -> str:
    """A function's name as the policy compares it: upper case, without ``@``, whitespace,
    invisible characters and every storage prefix, stacked ones included
    (``_xlfn._xlfn.WEBSERVICE``)."""
    import unicodedata
    upper = "".join(char for char in name.upper().lstrip("@")
                    if not char.isspace() and unicodedata.category(char) != "Cf")
    stripped = True
    while stripped:
        stripped = False
        for prefix in _PREFIXES:
            if upper.startswith(prefix):
                upper = upper[len(prefix):]
                stripped = True
    return upper


def _quote_sheet(name: str) -> str:
    """A sheet name as a reference prefix: bare when it is a plain name that cannot be read
    as a cell or a boolean, otherwise quoted with ``'`` doubled."""
    if _PLAIN_SHEET.fullmatch(name) and not _CELL_LIKE.fullmatch(name) \
            and name.upper() not in ("TRUE", "FALSE"):
        return name
    return "'" + name.replace("'", "''") + "'"


def _unquoted(prefix: str) -> str:
    return prefix[1:-1].replace("''", "'") if prefix.startswith("'") else prefix


def _prefix_name(prefix: str) -> Optional[str]:
    """The sheet a prefix names, or None for a 3D or external prefix."""
    name = _unquoted(prefix)
    if ":" in name or "[" in name or "]" in name:
        return None
    return name


def _pieces(text: str) -> list:
    """``text`` split at every ``:`` outside a quoted sheet name: each end of a range, each
    sheet of a 3D prefix. One pass."""
    out, start, quoted = [], 0, False
    for index, char in enumerate(text):
        if char == "'":
            quoted = not quoted
        elif char == ":" and not quoted:
            out.append(text[start:index])
            start = index + 1
    out.append(text[start:])
    return out


def _qualifiers(text: str):
    """Every qualifier of a reference, in one pass, for the drive rule: each piece between
    top-level colons is split at every ``!`` outside a quoted name, and every segment before
    the last is a qualifier, an empty one (``=!A1``, ``!!``) and ``''`` included; the last is
    one too when it is quoted whole. Brackets and slashes are judged over the whole text
    before the last ``!`` instead (`_check_qualifiers`), which no quote can split."""
    for piece in _pieces(text):
        start, quoted = 0, False
        for index, char in enumerate(piece):
            if char == "'":
                quoted = not quoted
            elif char == "!" and not quoted:
                yield piece[start:index]
                start = index + 1
        if piece[start:].startswith("'"):
            yield piece[start:]


_ANOTHER_WORKBOOK = ("refers to another workbook, which Excel would open or update; that is "
                     "refused here. Copy the values you need into this workbook instead")


# Sheet names compare by this writer's own rule, deliberately narrower than LibreOffice's
# (which also folds letters outside ASCII): ASCII letters ignoring case, every other
# character exactly. A span end that matches a sheet only by a wider fold is then refused as
# a path, never taken for a sheet (str.casefold would make "SS" the sheet "ß" and the Kelvin
# sign the letter k).
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _sheet_key(name: str) -> str:
    return name.translate(_ASCII_LOWER)


def _sheet_span(qualifier: str, sheets) -> bool:
    """Whether a quoted ``'A:B.2026'`` is a 3D span between two sheets of the workbook rather
    than a drive and a file name: both ends must be sheets. Only the workbook knows
    (``sheets``, keyed by `_sheet_key`)."""
    if sheets is None:
        return False
    first, _, last = _unquoted(qualifier).partition(":")
    return _sheet_key(first) in sheets and _sheet_key(last) in sheets


def _check_qualifiers(text: str, sheets=None) -> None:
    """Every qualifier in a piece of a formula: none may name another workbook, a path or a
    DDE server. ``sheets`` (the workbook's sheet names, case-folded) tells a 3D span whose
    end has a dot in its name from a drive and a file name; without it such a qualifier is
    left for the worker, which knows the sheets, to decide."""
    # Everything before the last "!" is qualifier text, whatever its quotes say (an odd
    # quote must not hide a qualifier), and so is an operand quoted whole. No sheet name
    # holds [ ] \ or /, and a structured reference's bracket comes after the last "!".
    last = text.rfind("!")
    head = text[:last] if last >= 0 else (text if text.startswith("'") else "")
    if "[" in head or "]" in head:
        raise _Refusal("another_workbook", _ANOTHER_WORKBOOK)
    path = "\\" in head or "/" in head
    for qualifier in _qualifiers(text):
        if path:
            break
        drive = _DRIVE_FILE.match(qualifier) and (sheets is not None
                                                  and not _sheet_span(qualifier, sheets))
        path = bool(_DRIVE_SLASH.match(qualifier) or drive)
    if path:
        raise _Refusal("file_path", "refers to a file path, which Excel would open; that is "
                       "refused here. Copy the values you need into this workbook instead")
    if "|" in _strip_quoted(text):
        raise _Refusal("dde_link", "holds a DDE link (|), which runs a program when the file "
                       "is opened; that is refused here. Write the values instead")


def _next_solid(tokens, index: int) -> int:
    while index < len(tokens) and tokens[index].type == "WHITE-SPACE":
        index += 1
    return index


def _check_hyperlink(tokens, index: int) -> None:
    """HYPERLINK(target, ...): the target must be one text literal to the web, a mail address
    or a place in the workbook. A computed target can carry the sheet's data to a host, and a
    file or share path makes Windows send the account's login, on the person's click."""
    first = _next_solid(tokens, index + 1)
    after = _next_solid(tokens, first + 1)
    ok = (first < len(tokens) and tokens[first].type == "OPERAND"
          and tokens[first].subtype == "TEXT" and after < len(tokens)
          and ((tokens[after].type == "SEP" and tokens[after].value == ",")
               or tokens[after].subtype == "CLOSE"))
    if ok:
        target = tokens[first].value[1:-1].replace('""', '"').strip().lower()
        ok = target.startswith(_LINK_TARGETS)
    if not ok:
        raise _Refusal("hyperlink_target",
                       "uses HYPERLINK with a target that is not one plain web, mail or "
                         'in-workbook address written as text (=HYPERLINK("https://...", '
                         '"label")); a computed or file target is refused here')


def _policy(tokens, sheets=None) -> None:
    """Refuse a formula that reaches outside the file (see the module docstring); ValueError
    with the reason."""
    arrays = 0
    # What each open parenthesis, function or array is: a "," directly inside a function is
    # an argument separator, inside an array a column, inside a parenthesis a union, and at
    # the top level a German decimal comma written into the file (=SUM(A1:A3)*1,19).
    opened: list = []
    for index, token in enumerate(tokens):
        if token.type == "ARRAY":
            arrays += 1 if token.subtype == "OPEN" else -1
        if token.subtype == "OPEN":
            opened.append(token.type)
        elif token.subtype == "CLOSE" and opened:
            opened.pop()
        if token.type == "SEP" and token.value == ";" and arrays <= 0:
            raise _Refusal("semicolon", _SEMICOLON)
        # The tokenizer reads that top-level comma as the union operator.
        if token.value == "," and token.type in ("SEP", "OPERATOR-INFIX") and not opened:
            raise _Refusal("decimal_comma", "has a comma outside a function's arguments, "
                           "which is not a decimal mark: write decimals with a point (1.19, "
                           "not 1,19)")
        if token.type == "FUNC" and token.subtype == "OPEN" and token.value.endswith("("):
            lead, name = _function_name(token.value)
            if "!" in name:
                raise _Refusal("foreign_function", "calls a function of another sheet or "
                               "workbook, which this writer does not allow")
            _check_qualifiers(lead, sheets)
            if not _FUNCTION_NAME.fullmatch(name.lstrip("@")):
                raise _Refusal("hidden_character",
                               f"calls a function named {_shown(name, 40)}, which holds a "
                                 "character no Excel function name has; retype the name (an "
                                 "invisible character was probably pasted with it)")
            base = _base_name(name)
            if base in REFUSED_FUNCTIONS:
                advice = ("Fetch the data with webfetch and write the values instead"
                          if base in _NETWORK_FUNCTIONS else "Write the values instead")
                raise _Refusal("refused_function",
                               f"uses {base}, which reaches a network service or runs a "
                               "program when the file is opened in Excel; that is refused "
                               f"here. {advice}", name=base)
            if base in _UNENCODED:
                raise _Refusal("unencoded_function", f"uses {base}, whose parameter names this "
                               "writer cannot store; write the formula without it", name=base)
            if base == "HYPERLINK":
                _check_hyperlink(tokens, index)
        if token.type == "OPERAND" and token.subtype == "RANGE":
            value = token.value
            if value.startswith("@"):
                raise _Refusal("at_operator", "uses the @ operator, which Excel stores in "
                               "another form; write the formula without it")
            match = _OPERAND.fullmatch(value)
            body = _base_name(match.group("body") if match else value)
            if body in REFUSED_FUNCTIONS | _UNENCODED:
                raise _Refusal("refused_function" if body in REFUSED_FUNCTIONS
                               else "unencoded_function", f"names {body}, a function refused "
                               "here", name=body)
            _check_qualifiers(value, sheets)
            if value.startswith("[") and "!" in value:
                raise _Refusal("another_workbook", _ANOTHER_WORKBOOK)


def _stray_operator(tokens) -> Optional[str]:
    """The first infix operator that does not follow a value (an operand, a closing
    parenthesis or a postfix ``%``), or None. The tokenizer reads ``==1``, ``=1==2`` and
    ``=A1&&B1`` without complaint; Excel repairs them."""
    previous = None
    for token in tokens:
        if token.type == "WHITE-SPACE":
            continue
        if token.type == "OPERATOR-INFIX" and not (
                previous is not None and (previous.type in ("OPERAND", "OPERATOR-POSTFIX")
                                          or previous.subtype == "CLOSE")):
            return token.value
        previous = token
    return None


def _balanced(tokens) -> bool:
    depth = 0
    for token in tokens:
        if token.subtype == "OPEN":
            depth += 1
        elif token.subtype == "CLOSE":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def prepare_formula(text: str, sheets=None) -> tuple:
    """A formula the model wrote, as it is stored: (text, warnings). The syntax and the
    policy checks, then the prefixes of functions Excel added after 2007. ValueError with
    the reason for a refused one. ``sheets``, the workbook's sheet names case-folded, decides
    the one qualifier only the workbook can (a quoted 3D span whose end has a dot in its
    name, or a drive and a file name); without it that qualifier passes here and the worker
    decides."""
    from openpyxl.formula.tokenizer import TokenizerError
    from openpyxl.utils import FORMULAE
    if len(text) > MAX_FORMULA:
        raise _Refusal("formula_too_long", f"is longer than Excel's {MAX_FORMULA:,} characters")
    if not text[1:].strip():
        raise _Refusal("formula_empty", "is empty")
    groups, scanned = _bracket_work(text)
    if groups > MAX_BRACKET_GROUPS or scanned > MAX_BRACKET_SCAN:
        raise _Refusal("formula_too_complex", f"holds {groups:,} bracket groups whose reading would scan "
                         f"{scanned:,} brackets, more than {MAX_BRACKET_GROUPS} groups or "
                         f"{MAX_BRACKET_SCAN:,} brackets: a structured reference is one "
                         "group; write the references with cell ranges or in fewer formulas")
    hidden = _hidden_character(text)
    if hidden is not None:
        raise _Refusal("hidden_character",
                       f"holds the character U+{ord(hidden):04X} outside a text; retype "
                         "the formula with plain spaces and line breaks (an invisible "
                         "character was probably pasted with it)")
    try:
        tokens = _tokens(text)
    except TokenizerError as e:
        if "|" in _strip_quoted(text):
            raise _Refusal("dde_link", "holds a DDE link (|), which runs a program when the "
                           "file is opened; that is refused here. Write the values "
                           "instead") from None
        raise _Refusal("formula_invalid", f"is not valid: {_reason_text(e)}") from None
    except Exception:
        raise _Refusal("formula_invalid", "is not valid") from None
    spans = _spans(text, tokens)
    if spans is None:
        raise _Refusal("formula_invalid", "is not valid")
    if not _balanced(tokens):
        raise _Refusal("formula_invalid", "is not valid: its parentheses or braces do not match")
    last = next((t for t in reversed(tokens) if t.type != "WHITE-SPACE"), None)
    if last is None:
        raise _Refusal("formula_empty", "is empty")
    if last.type in ("OPERATOR-INFIX", "OPERATOR-PREFIX") or last.type == "SEP":
        raise _Refusal("formula_invalid", "is not valid: it ends with an operator")
    stray = _stray_operator(tokens)
    if stray is not None:
        raise _Refusal("formula_invalid",
                       f"is not valid: the operator {stray} stands where a value belongs")
    _policy(tokens, sheets)
    warnings = []
    changed: dict = {}
    for index, token in enumerate(tokens):
        if not (token.type == "FUNC" and token.subtype == "OPEN"
                and token.value.endswith("(")):
            continue
        lead, name = _function_name(token.value)
        if name.startswith("@"):
            continue
        if name.upper().startswith(_PREFIXES):
            # Already stored with a prefix: kept as written, warned when what is under the
            # prefixes (stacked ones too) is no function Excel or LibreOffice knows.
            under = _base_name(name)
            if under not in FORMULAE and under not in FUTURE_FUNCTIONS and under not in _XLWS \
                    and under not in _PLAIN_NOT_IN_OPENPYXL:
                warnings.append(f"unknown function {_shown(name.upper(), 40)}: Excel may show "
                                "#NAME?")
            continue
        base = name.upper()
        if base in _XLWS:
            changed[index] = f"{lead}_xlfn._xlws.{base}("
        elif base in FUTURE_FUNCTIONS:
            changed[index] = f"{lead}_xlfn.{base}("
        elif base not in FORMULAE and base not in _PLAIN_NOT_IN_OPENPYXL:
            warnings.append(f"unknown function {_shown(base, 40)}: Excel may show #NAME? "
                            "(function names are written in English: SUM, not SUMME)")
    if not changed:
        return text, warnings
    return _joined(text, spans, changed), warnings


def _reason_text(error) -> str:
    text = str(error)
    text = "".join(char for char in text if char.isprintable())
    return text[:120]


class _Insert(NamedTuple):
    sheet: str
    row: int
    count: int
    # The workbook's sheets in order, case-folded, when known: whether a 3D reference spans
    # the inserting sheet.
    order: tuple = ()


def _shift_rows(first: int, last: int, insert: _Insert):
    """The insert rule for rows ``first..last`` (Excel's): a row at or below the inserted
    one gains ``count``, a range spanning it grows, the end is clamped at the last row, and
    None when the start passes it."""
    row, count = insert.row, insert.count
    if last < row:
        return first, last
    if first >= row:
        first += count
        if first > MAX_ROW:
            return None
    return first, min(last + count, MAX_ROW)


def _shift_body(body: str, insert: _Insert) -> Optional[str]:
    """``body`` (a cell, a range, whole rows or whole columns) after the insert, the ``$``
    markers and the letters as written; "#REF!" when it moves off the sheet; None when it is
    not a reference this rule moves (a name, a structured reference)."""
    parts = body.split(":")
    if len(parts) == 1:
        cell = _CELL.fullmatch(body)
        if not cell or not _is_ref(cell.group(2), cell.group(4)):
            return None
        row = int(cell.group(4))
        moved = _shift_rows(row, row, insert)
        if moved is None:
            return "#REF!"
        return f"{cell.group(1)}{cell.group(2)}{cell.group(3)}{moved[0]}"
    if len(parts) != 2:
        return None
    a, b = parts
    ca, cb = _CELL.fullmatch(a), _CELL.fullmatch(b)
    if ca and cb:
        if not (_is_ref(ca.group(2), ca.group(4)) and _is_ref(cb.group(2), cb.group(4))):
            return None
        r1, r2 = int(ca.group(4)), int(cb.group(4))
        low, high = min(r1, r2), max(r1, r2)
        moved = _shift_rows(low, high, insert)
        if moved is None:
            return "#REF!"
        n1, n2 = (moved if r1 <= r2 else (moved[1], moved[0]))
        return (f"{ca.group(1)}{ca.group(2)}{ca.group(3)}{n1}:"
                f"{cb.group(1)}{cb.group(2)}{cb.group(3)}{n2}")
    ra, rb = _ROWREF.fullmatch(a), _ROWREF.fullmatch(b)
    if ra and rb:
        r1, r2 = int(ra.group(2)), int(rb.group(2))
        if not (_row_ok(ra.group(2)) and _row_ok(rb.group(2))):
            return None
        low, high = min(r1, r2), max(r1, r2)
        moved = _shift_rows(low, high, insert)
        if moved is None:
            return "#REF!"
        n1, n2 = (moved if r1 <= r2 else (moved[1], moved[0]))
        return f"{ra.group(1)}{n1}:{rb.group(1)}{n2}"
    if _COLREF.fullmatch(a) and _COLREF.fullmatch(b):
        return body
    return None


def _row_ok(digits: str) -> bool:
    return digits[0] != "0" and int(digits) <= MAX_ROW


def _is_ref(letters: str, digits: str) -> bool:
    return _col_number(letters) <= MAX_COL and _row_ok(digits)


def _target_of(rename, insert) -> Optional[str]:
    return rename[0] if rename is not None else insert.sheet if insert is not None else None


def _rewrite_3d(at, prefix, body, rename, insert, notes) -> Optional[str]:
    """A 3D reference (``Sheet1:Sheet3!A1``): a renamed end sheet is renamed, as Excel does.
    On an insert it is left, and named: which sheets lie between its ends is the workbook's
    order, which a text alone does not carry."""
    first, _, last = _unquoted(prefix).partition(":")
    if insert is not None:
        order = insert.order
        ends = (first.casefold(), last.casefold())
        if order and all(end in order for end in ends) and insert.sheet.casefold() in order:
            low, high = sorted(order.index(end) for end in ends)
            if not low <= order.index(insert.sheet.casefold()) <= high:
                return None
        notes.append(f"the 3D reference {_shown(at + prefix + '!' + body, 60)} was left as "
                     "it is")
        return None
    if rename is None:
        return None
    old, new = rename
    ends = [new if end.casefold() == old.casefold() else end for end in (first, last)]
    if ends == [first, last]:
        return None
    joined = f"{ends[0]}:{ends[1]}"
    needs = any(_quote_sheet(end) != end for end in ends)
    quoted = "'" + joined.replace("'", "''") + "'" if needs else joined
    return f"{at}{quoted}!{body}"


def _rewrite_operand(value: str, home: Optional[str], rename, insert,
                     notes: list) -> Optional[str]:
    """One RANGE operand after the rename or the insert, or None when it stays as it is. An
    operand naming the sheet that this rule cannot move is named in ``notes``."""
    match = _OPERAND.fullmatch(value)
    if not match:
        return None
    at, prefix, body = match.group("at"), match.group("prefix"), match.group("body")
    if prefix is not None and "[" not in prefix and "]" not in prefix \
            and ":" in _unquoted(prefix):
        return _rewrite_3d(at, prefix, body, rename, insert, notes)
    if prefix is not None:
        sheet = _prefix_name(prefix)
        if sheet is None:
            return None
    else:
        sheet = home
    if sheet is None:
        return None
    second = None
    if "!" in body:
        # Both ends qualified (Data!A1:Data!B5): one range when both name the same sheet.
        end = re.fullmatch(r"(?P<c1>[^:!']+):(?P<p2>'(?:[^']|'')+'|[^'!]+)!(?P<c2>[^:!']+)",
                           body)
        target = _target_of(rename, insert)
        if end is None or _prefix_name(end.group("p2")) is None \
                or _prefix_name(end.group("p2")).casefold() != sheet.casefold():
            if target is not None and _mentions(value, target):
                notes.append(f"the reference {_shown(at + (prefix or '') + body, 60)} was "
                             "left as it is")
            return None
        second = end.group("p2")
        body = f"{end.group('c1')}:{end.group('c2')}"
    new_prefix, new_second = prefix, second
    new_body = body
    if rename is not None and prefix is not None and sheet.casefold() == rename[0].casefold():
        new_prefix = _quote_sheet(rename[1])
        if second is not None:
            new_second = new_prefix
    if insert is not None and sheet.casefold() == insert.sheet.casefold():
        shifted = _shift_body(body, insert)
        if shifted is not None:
            new_body = shifted
    if new_prefix == prefix and new_second == second and new_body == body:
        return None
    if second is not None and new_body != "#REF!":
        c1, c2 = new_body.split(":")
        new_body = f"{c1}:{new_second}!{c2}"
    return at + (f"{new_prefix}!" if new_prefix is not None else "") + new_body


def _rewrite(text: str, home: Optional[str], rename=None, insert=None,
             is_formula: bool = True, notes: Optional[list] = None) -> tuple:
    """(the rewritten text or None when nothing changed, False when the text could not be
    read and was left as it is). Only the references change: every other byte, whitespace
    runs included, stays as written."""
    from openpyxl.formula.tokenizer import TokenizerError
    notes = [] if notes is None else notes
    if rename is None and insert is None:
        return None, True
    source = text if is_formula else "=" + text
    if not source.startswith("="):
        return None, True
    try:
        tokens = _tokens(source)
    except (TokenizerError, Exception):
        return None, False
    spans = _spans(source, tokens)
    if spans is None:
        return None, False
    changed: dict = {}
    for index, token in enumerate(tokens):
        if token.type == "OPERAND" and token.subtype == "RANGE":
            new = _rewrite_operand(token.value, home, rename, insert, notes)
        elif token.type == "FUNC" and token.subtype == "OPEN" and ":" in token.value:
            lead, name = _function_name(token.value)
            new = _rewrite_operand(lead[:-1], home, rename, insert, notes)
            if new is not None:
                new = f"{new}:{name}("
        else:
            continue
        if new is not None:
            changed[index] = new
    if not changed:
        return None, True
    out = _joined(source, spans, changed)
    return (out if is_formula else out[1:]), True


def rewrite_references(text: str, home_sheet: Optional[str], *, rename=None, insert=None,
                       is_formula: bool = True) -> str:
    """``text`` with its references adjusted for a sheet rename (``rename=(old, new)``) or a
    row insert (``insert=(sheet, row, count)``): a reference to ``old`` gets the new prefix,
    quoted when it needs it; a row at or below ``row`` on ``sheet`` gains ``count``, a range
    spanning it grows, an end past row 1,048,576 is clamped and a start past it becomes
    ``#REF!``. ``home_sheet`` is the sheet an unqualified reference points at (None leaves
    unqualified ones alone). Sheet names compare ignoring case. A range qualified at both
    ends (``Data!A1:Data!B5``) moves as one range; a 3D reference (``Sheet1:Sheet3!A1``) has
    a renamed end sheet renamed and is left on an insert. Names, structured references,
    external references and text (``INDIRECT``'s too) are left as they are, as Excel leaves
    them. ``is_formula=False`` reads a text without its ``=`` (a defined name, a validation
    formula, a chart reference). Only references change; every other byte, whitespace runs
    included, stays. A text the tokenizer cannot read, and one where nothing applies, comes
    back unchanged, the same object."""
    if insert is not None:
        insert = _Insert(*insert)
    new, _ok = _rewrite(text, home_sheet, rename, insert, is_formula)
    return text if new is None else new


# ---- validation ----------------------------------------------------------------------------

def _int(value, low: int, high: int, what: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{what} must be a whole number from {low:,} to {high:,}")
    return value


def _finite(value) -> bool:
    """A JSON number Excel can store: an int is compared before any conversion (a 401-digit
    one overflows a float), a float must be finite."""
    if type(value) is int:
        return abs(value) < _EXCEL_NUMBER_MAX
    return type(value) is float and math.isfinite(value) and abs(value) < _EXCEL_NUMBER_MAX


def _number(value, low: float, high: float, what: str) -> float:
    if type(value) not in (int, float) or not _finite(value) or not low <= value <= high:
        raise ValueError(f"{what} must be a number from {low:g} to {high:g}")
    return float(value)


def _number_format_readable(fmt: str) -> None:
    """A number format the display formatter reads (vaf/core/excel_numfmt.py), with at most
    Excel's four sections: an unterminated quote or a dangling escape in styles.xml is
    content Excel repairs on opening."""
    from vaf.core.excel_numfmt import DEFAULT_PALETTE, _parse
    try:
        sections = _parse(fmt, DEFAULT_PALETTE, "en")
    except Exception as e:
        reason = _reason_text(e) or "it cannot be read"
        raise ValueError(f"number_format {_shown(fmt)} is not a format Excel reads "
                         f"({reason})") from None
    if len(sections) > 4:
        raise ValueError("number_format has at most four sections (positive; negative; zero; "
                         "text)")


def _bool(value, what: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{what} must be true or false")
    return value


def _color(value, what: str) -> str:
    if not isinstance(value, str) or not _COLOR.fullmatch(value):
        raise ValueError(f"{what} must be a colour like #D9D9D9")
    return value[1:].upper()


def _choice(value, choices, what: str) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ValueError(f"{what} must be one of {', '.join(choices)}")
    return value


def check_sheet_name(name) -> str:
    """A sheet name Excel accepts: 1 to 31 characters, none of ``: \\ / ? * [ ]``, not
    starting or ending with ``'``, not ``History``. ValueError otherwise (uniqueness is the
    workbook's to check)."""
    if not isinstance(name, str) or not 0 < len(name) <= 31:
        raise ValueError("a sheet name has 1 to 31 characters")
    if set(name) & _SHEET_FORBIDDEN:
        raise ValueError("a sheet name holds none of : \\ / ? * [ ]")
    if name.startswith("'") or name.endswith("'"):
        raise ValueError("a sheet name does not start or end with '")
    if name.casefold() == "history":
        raise ValueError("History is a name Excel keeps for itself")
    if not name.isprintable():
        raise ValueError("a sheet name holds no control characters")
    return name


def _sheet_field(op: dict, required: bool):
    sheet = op.get("sheet")
    if sheet is None and not required:
        return None
    if not isinstance(sheet, str) or not 0 < len(sheet) <= 255:
        raise ValueError("sheet must be the name of a sheet")
    return sheet


def _cell_value(value, where: str):
    """A set_values entry, checked: what it is stored as is decided in `_store`."""
    if value is None or type(value) is bool:
        return
    if type(value) in (int, float):
        if not _finite(value):
            raise _Refusal("number_too_large", f"{where}: a number must be finite and below "
                           "1E+308, Excel's largest", cell=where)
        return
    if not isinstance(value, str):
        raise _Refusal("value_type", f"{where}: a value is a number, true or false, text, "
                       "\"\" or null", cell=where)
    if value.startswith("="):
        try:
            prepare_formula(value)
        except ValueError as e:
            raise _refusal(e, f"{where}: the formula {e}", where) from None
        return
    text = value[1:] if value.startswith("'") else value
    if len(text) > MAX_TEXT:
        raise _Refusal("text_too_long", f"{where}: a text is at most Excel's {MAX_TEXT:,} "
                       "characters", cell=where)
    bad = _ILLEGAL.search(text)
    if bad:
        raise _Refusal("control_character", f"{where}: the text holds the control character "
                       f"U+{ord(bad.group(0)):04X}, which Excel cannot store", cell=where)


def _rows_of(values) -> list:
    """``values`` as rows: a list of rows, or a list of plain values as one row."""
    if not isinstance(values, list) or not values:
        raise ValueError("values must be a list of rows")
    if all(not isinstance(item, list) for item in values):
        return [values]
    if not all(isinstance(item, list) for item in values):
        raise ValueError("values must be a list of rows (lists), or one row of values")
    return values


def _check_one(op: dict) -> int:
    """One operation's fields, checked; the cells it is known to touch before the workbook
    is loaded (an explicit range; whole columns and rows are counted in the worker)."""
    kind = op.get("op")
    if not isinstance(kind, str) or kind not in _OPS:
        raise ValueError(f"op must be one of {', '.join(_OPS)}")
    required, optional = _OPS[kind]
    unknown = sorted(set(op) - required - optional - {"op"}, key=str)
    if unknown:
        raise ValueError(f"unknown field {_shown(unknown[0])}; {kind} takes "
                         f"{', '.join(sorted(required | optional))}")
    missing = sorted(required - set(op))
    if missing:
        raise ValueError(f"{missing[0]} is missing")
    if kind == "set_values":
        _sheet_field(op, False)
        start = parse_range(op["start"])
        if start.kind != "cell":
            raise ValueError("start must be one cell, the top-left of the block")
        rows = _rows_of(op["values"])
        width = max(len(row) for row in rows)
        if start.min_row + len(rows) - 1 > MAX_ROW or start.min_col + width - 1 > MAX_COL:
            raise ValueError("the block runs past the last row or column of a sheet")
        cells = 0
        for r, row in enumerate(rows):
            for c, value in enumerate(row):
                _cell_value(value, _a1(start.min_col + c, start.min_row + r,
                                       start.min_col + c, start.min_row + r))
                cells += value is not None
        return cells
    if kind == "format":
        _sheet_field(op, False)
        area = parse_range(op["range"])
        props = set(op) & _FORMAT_PROPS
        if not props:
            raise ValueError("name at least one property to change: "
                             + ", ".join(sorted(_FORMAT_PROPS)))
        for name in ("bold", "italic", "underline", "strike", "wrap", "merge"):
            if name in op:
                _bool(op[name], name)
        if "font_size" in op:
            _number(op["font_size"], 1, 409, "font_size")
        for name in ("font_color", "fill", "border_color"):
            if name in op:
                _color(op[name], name)
        if "number_format" in op:
            fmt = op["number_format"]
            if not isinstance(fmt, str) or not 0 < len(fmt) <= MAX_NUMBER_FORMAT \
                    or not fmt.isprintable():
                raise ValueError(f"number_format must be a text of 1 to {MAX_NUMBER_FORMAT} "
                                 "characters")
            _number_format_readable(fmt)
        if "align" in op:
            _choice(op["align"], _ALIGN, "align")
        if "valign" in op:
            _choice(op["valign"], _VALIGN, "valign")
        if "border" in op:
            _choice(op["border"], _BORDERS, "border")
        if "border_color" in op and "border" not in op:
            raise ValueError("border_color goes with border")
        if "column_width" in op:
            _number(op["column_width"], 0, 255, "column_width")
        if "row_height" in op:
            _number(op["row_height"], 0, 409, "row_height")
        if op.get("merge") is not None and area.kind in ("cols", "rows"):
            raise ValueError("merge needs a range of cells, not whole columns or rows")
        styled = props - {"column_width", "row_height", "merge"}
        if styled and area.kind in ("cell", "range"):
            return (area.max_col - area.min_col + 1) * (area.max_row - area.min_row + 1)
        return 0
    if kind == "add_sheet":
        check_sheet_name(op["name"])
        if "index" in op:
            _int(op["index"], 0, 10_000, "index")
        return 0
    if kind == "rename_sheet":
        _sheet_field(op, True)
        check_sheet_name(op["name"])
        return 0
    if kind == "insert_rows":
        _sheet_field(op, False)
        _int(op["row"], 1, MAX_ROW, "row")
        if "count" in op:
            _int(op["count"], 1, MAX_INSERT, "count")
        return 0
    _sheet_field(op, False)
    if parse_range(op["cell"]).kind != "cell":
        raise ValueError("cell must be one cell, the top-left cell of the part that scrolls")
    return 0


def check_operations(operations) -> None:
    """Every operation checked before any worker starts: 1 to `MAX_OPERATIONS`, at most
    4 MB of JSON, every field known and of its type, every A1 strict, every formula through
    the syntax and policy checks, at most `MAX_CELLS_PER_EDIT` cells in explicit ranges.
    Raises `WorkbookOperationError` naming the first operation that fails."""
    if not isinstance(operations, list):
        raise WorkbookOperationError(None, None, "must be a list of operations")
    if not 0 < len(operations) <= MAX_OPERATIONS:
        raise WorkbookOperationError(None, None,
                                     f"give 1 to {MAX_OPERATIONS} operations in one call")
    try:
        size = len(json.dumps(operations, ensure_ascii=False, allow_nan=False).encode("utf-8"))
    except (ValueError, TypeError, RecursionError):
        raise WorkbookOperationError(None, None, "must be plain JSON values") from None
    if size > MAX_OPERATIONS_BYTES:
        raise WorkbookOperationError(None, None, "are more than 4 MB of JSON")
    cells = 0
    for index, op in enumerate(operations):
        name = op.get("op") if isinstance(op, dict) else None
        label = name if isinstance(name, str) and name in _OPS else None
        if not isinstance(op, dict):
            raise WorkbookOperationError(index, None, "must be an object with an op field")
        try:
            cells += _check_one(op)
        except ValueError as e:
            raise WorkbookOperationError(index, label, str(e), refusal=e) from None
        if cells > MAX_CELLS_PER_EDIT:
            raise WorkbookOperationError(index, label,
                                         f"one call writes and formats at most "
                                         f"{MAX_CELLS_PER_EDIT:,} cells")


# ---- applying ------------------------------------------------------------------------------

def _line(text: str) -> str:
    text = "".join(char if char.isprintable() else "?" for char in text)
    return text if len(text) <= _LINE_MAX else text[:_LINE_MAX - 3] + "..."


def _counted(number: int, word: str) -> str:
    return f"{number:,} {word}" + ("" if number == 1 else "s")


def _name(title: str) -> str:
    """A sheet name as the answer's lines quote it: one ASCII JSON string."""
    return json.dumps(title[:60])


class _Applied:
    """What the operations did, collected while they run."""

    def __init__(self):
        self.changes: list = []
        self.warnings: list = []
        self.cells = 0
        self.formula_ids: set = set()
        self.formula_list: list = []
        self.touched = None
        self.wide = False

    def formula(self, ws, cell) -> None:
        key = id(cell)
        if key in self.formula_ids:
            return
        self.formula_ids.add(key)
        if len(self.formula_list) <= FORMULA_CELLS_LISTED:
            self.formula_list.append((ws, cell))

    def warn(self, text: str) -> None:
        if len(self.warnings) < 1_000:
            self.warnings.append(_line(text))

    def touch(self, ws, first: int, last: int, last_col: int) -> None:
        self.touched = (ws, first, last)
        if last_col > 200:
            self.wide = True


def _sheet(wb, op: dict):
    name = op.get("sheet")
    if name is None:
        ws = wb.active
        if ws is None:
            raise ValueError("the workbook has no active sheet; name one with sheet")
    else:
        ws = _find_sheet(wb, name)
    from openpyxl.worksheet.worksheet import Worksheet
    if not isinstance(ws, Worksheet):
        raise ValueError(f"sheet {_name(ws.title)} is a chart; name a worksheet")
    return ws


def _find_sheet(wb, name: str):
    if name in wb.sheetnames:
        return wb[name]
    folded = [title for title in wb.sheetnames if title.casefold() == name.casefold()]
    if len(folded) == 1:
        return wb[folded[0]]
    from vaf.core.workbook_model import _asked_name, _sheets_named
    prefix = f"no sheet named {_asked_name(name)}"
    raise ValueError(prefix + _sheets_named(wb.sheetnames, _LINE_MAX - 40 - len(prefix)))


def _check_unique(wb, name: str, keep=None) -> None:
    for ws in wb._sheets:
        if ws is not keep and ws.title.casefold() == name.casefold():
            raise ValueError(f"the workbook already has a sheet named {_name(ws.title)}")


def _store(cell, value, applied: _Applied, ws, sheets=None) -> None:
    """One set_values entry into ``cell`` (see the module docstring for the typing)."""
    if type(value) is bool or type(value) in (int, float):
        cell.value = value
        return
    if value == "":
        cell.value = None
        return
    if value.startswith("="):
        text, warnings = prepare_formula(value, sheets)
        for warning in warnings:
            applied.warn(f"{ws.title}!{cell.coordinate}: {warning}")
        cell.value = text
        applied.formula(ws, cell)
        return
    if value.startswith("'"):
        cell.value = value[1:]
        cell.data_type = "s"
        cell.quotePrefix = True
        return
    moment = _iso_moment(value)
    if moment is not None:
        before = cell.number_format
        cell.value = moment
        if before == "General":
            cell.number_format = "m/d/yy h:mm" if isinstance(moment, _dt.datetime) \
                else "mm-dd-yy"
        else:
            cell.number_format = before
        return
    cell.value = value
    # A text that starts with "=" only reaches here through the "'" prefix above; openpyxl
    # would read any other such text as a formula.
    cell.data_type = "s"


def _iso_moment(text: str):
    if len(text) == 10:
        match = _ISO_DATE.fullmatch(text)
        if match:
            try:
                value = _dt.date(*map(int, match.groups()))
            except ValueError:
                return None
            return value if value.year >= 1900 else None
    if 16 <= len(text) <= 19:
        match = _ISO_DATETIME.fullmatch(text)
        if match:
            parts = [int(part) if part else 0 for part in match.groups()]
            try:
                value = _dt.datetime(*parts)
            except ValueError:
                return None
            return value if value.year >= 1900 else None
    return None


def _set_values(wb, op: dict, applied: _Applied) -> str:
    from openpyxl.cell.cell import MergedCell
    ws = _sheet(wb, op)
    start = parse_range(op["start"])
    rows = _rows_of(op["values"])
    sheets = frozenset(_sheet_key(title) for title in wb.sheetnames)
    written = formulas = 0
    width = 0
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            if value is None:
                continue
            target_row, target_col = start.min_row + r, start.min_col + c
            existing = ws._cells.get((target_row, target_col))
            if isinstance(existing, MergedCell):
                owner = next((m for m in ws.merged_cells.ranges
                              if m.min_row <= target_row <= m.max_row
                              and m.min_col <= target_col <= m.max_col), None)
                where = _a1(target_col, target_row, target_col, target_row)
                inside = owner.coord if owner is not None else "a merge"
                raise _Refusal("merged_cell", f"{where} is inside the merged cells {inside}; "
                               "write its top-left cell", cell=where)
            cell = ws.cell(target_row, target_col)
            try:
                _store(cell, value, applied, ws, sheets)
            except ValueError as e:
                if not (isinstance(value, str) and value.startswith("=")):
                    raise
                # Named by its cell, as the check before the worker names it.
                where = _a1(target_col, target_row, target_col, target_row)
                raise _refusal(e, f"{where}: the formula {e}", where) from None
            written += 1
            formulas += isinstance(value, str) and value.startswith("=")
            width = max(width, c + 1)
    applied.cells += written
    _budget(applied)
    last_row = start.min_row + len(rows) - 1
    last_col = start.min_col + max(width, 1) - 1
    applied.touch(ws, start.min_row, last_row, last_col)
    where = _a1(start.min_col, start.min_row, last_col, last_row)
    note = f" ({_counted(formulas, 'formula')})" if formulas else ""
    return f"set_values: wrote {_counted(written, 'cell')} in {_name(ws.title)} {where}{note}"


def _budget(applied: _Applied) -> None:
    if applied.cells > MAX_CELLS_PER_EDIT:
        raise ValueError(f"one call writes and formats at most {MAX_CELLS_PER_EDIT:,} cells")


def _width_stored(chars: float) -> float:
    """The width Excel stores for ``chars`` characters typed in its dialog: the digits plus
    5 px of padding at Calibri 11's 7 px digit, in 1/256 of a character."""
    if chars <= 0:
        return 0.0
    return math.floor((chars * 7 + 5) / 7 * 256) / 256


def _format(wb, op: dict, applied: _Applied) -> str:
    from copy import copy

    from openpyxl.styles import Color, PatternFill, Side
    ws = _sheet(wb, op)
    area = parse_range(op["range"])
    min_col, min_row, max_col, max_row = area.min_col, area.min_row, area.max_col, area.max_row
    if area.kind == "cols":
        max_row = max(1, ws.max_row)
    elif area.kind == "rows":
        max_col = max(1, ws.max_column)
    said = []
    if "column_width" in op:
        width = _width_stored(float(op["column_width"]))
        for dim in _column_dimensions(ws, min_col, max_col):
            dim.width = width
            dim.hidden = width == 0
        said.append(f"column width {float(op['column_width']):g}")
    if "row_height" in op:
        height = float(op["row_height"])
        for row in range(min_row, max_row + 1):
            ws.row_dimensions[row].height = height
            ws.row_dimensions[row].hidden = height == 0
        said.append(f"row height {height:g}")
    if "merge" in op:
        said.append(_merge(ws, op["merge"], min_col, min_row, max_col, max_row, applied))
    styled = {k: op[k] for k in op if k in _FORMAT_PROPS
              and k not in ("column_width", "row_height", "merge")}
    if styled:
        count = (max_col - min_col + 1) * (max_row - min_row + 1)
        applied.cells += count
        _budget(applied)
        font_keys = {"bold", "italic", "underline", "strike", "font_size", "font_color"}
        side = None
        if "border" in styled:
            style = None if styled["border"] == "none" else styled["border"]
            color = Color(rgb="FF" + _color(styled["border_color"], "border_color")) \
                if "border_color" in styled and style else None
            side = Side(style=style, color=color)
        fill = None
        if "fill" in styled:
            rgb = "FF" + _color(styled["fill"], "fill")
            fill = PatternFill(fill_type="solid", start_color=rgb, end_color=rgb)
        for row in range(min_row, max_row + 1):
            for col in range(min_col, max_col + 1):
                cell = ws.cell(row, col)
                if font_keys & styled.keys():
                    # A cell without a style of its own shows the workbook's default
                    # font; the change starts from it, never from a bare Font().
                    font = copy(cell.font)
                    if "bold" in styled:
                        font.bold = styled["bold"]
                    if "italic" in styled:
                        font.italic = styled["italic"]
                    if "underline" in styled:
                        font.underline = "single" if styled["underline"] else None
                    if "strike" in styled:
                        font.strike = styled["strike"]
                    if "font_size" in styled:
                        font.size = float(styled["font_size"])
                    if "font_color" in styled:
                        font.color = Color(rgb="FF" + _color(styled["font_color"],
                                                              "font_color"))
                    cell.font = font
                if fill is not None:
                    cell.fill = fill
                if side is not None:
                    border = copy(cell.border)
                    border.left = border.right = border.top = border.bottom = side
                    cell.border = border
                if {"align", "valign", "wrap"} & styled.keys():
                    alignment = copy(cell.alignment)
                    if "align" in styled:
                        alignment.horizontal = styled["align"]
                    if "valign" in styled:
                        alignment.vertical = styled["valign"]
                    if "wrap" in styled:
                        alignment.wrap_text = styled["wrap"]
                    cell.alignment = alignment
                if "number_format" in styled:
                    cell.number_format = styled["number_format"]
        said.append(", ".join(_described(k, v) for k, v in styled.items()))
    applied.touch(ws, min_row, min(max_row, min_row + READBACK_ROWS), max_col)
    where = _a1(min_col, min_row, max_col, max_row) if area.kind in ("cell", "range") \
        else op["range"].replace("$", "").upper()
    return f"format: {_name(ws.title)} {where}: " + "; ".join(said)


def _column_dimensions(ws, low: int, high: int) -> list:
    """The column dimensions that cover exactly the columns ``low..high``, none overlapping
    another. A file keeps neighbouring columns of one width as one ``<col min max>``; such a
    group crossing the range is split at its edges into pieces with the same properties, a
    group inside it is kept whole, and the columns no dimension covers get one. Asking
    ``ws.column_dimensions[letter]`` instead adds a second ``<col>`` over the group, which
    Excel repairs on opening (the group's width also lands on its other columns)."""
    from copy import copy

    from openpyxl.utils.cell import column_index_from_string
    from openpyxl.worksheet.dimensions import ColumnDimension
    dims = ws.column_dimensions
    covered = []
    for key, dim in list(dims.items()):
        first = dim.min or column_index_from_string(key)
        last = dim.max or first
        if last < low or first > high:
            continue
        del dims[key]
        for start, end in ((first, low - 1), (max(first, low), min(last, high)),
                           (high + 1, last)):
            if start > end:
                continue
            piece = copy(dim)
            piece.index, piece.min, piece.max = _col_letters(start), start, end
            dims[piece.index] = piece
            if low <= start <= high:
                covered.append((start, end))
    gaps, column = [], low
    for start, end in sorted(covered):
        if column < start:
            gaps.append((column, start - 1))
        column = end + 1
    if column <= high:
        gaps.append((column, high))
    for start, end in gaps:
        dims[_col_letters(start)] = ColumnDimension(ws, index=_col_letters(start), min=start,
                                                    max=end)
    return [dim for dim in dims.values() if low <= (dim.min or 0) <= high]


def _described(key: str, value) -> str:
    if type(value) is bool:
        return key if value else f"not {key}"
    return f"{key} {value}"


def _merge(ws, merge: bool, min_col, min_row, max_col, max_row, applied) -> str:
    from openpyxl.worksheet.cell_range import CellRange
    wanted = CellRange(min_col=min_col, min_row=min_row, max_col=max_col, max_row=max_row)
    overlapping = [m for m in ws.merged_cells.ranges if not m.isdisjoint(wanted)]
    if not merge:
        for mcr in overlapping:
            ws.unmerge_cells(mcr.coord)
        return f"unmerged {_counted(len(overlapping), 'merge')}"
    if (min_col, min_row) == (max_col, max_row):
        raise ValueError("merge needs a range of more than one cell")
    if any(m.coord == wanted.coord for m in overlapping):
        return "merged (already)"
    if overlapping:
        raise ValueError(f"the range overlaps the merged cells {overlapping[0].coord}; "
                         "unmerge them first")
    # openpyxl makes a placeholder for every position of the merge.
    applied.cells += (max_col - min_col + 1) * (max_row - min_row + 1)
    _budget(applied)
    dropped = sum(1 for (r, c), cell in ws._cells.items()
                  if min_row <= r <= max_row and min_col <= c <= max_col
                  and (r, c) != (min_row, min_col) and cell.value is not None)
    ws.merge_cells(wanted.coord)
    if dropped:
        applied.warn(f"merging {ws.title}!{wanted.coord} dropped the values of "
                     f"{_counted(dropped, 'cell')}; only the top-left value is kept")
    return "merged"


def _add_sheet(wb, op: dict, applied: _Applied) -> str:
    name = check_sheet_name(op["name"])
    _check_unique(wb, name)
    index = op.get("index")
    ws = wb.create_sheet(title=name, index=None if index is None else min(index, len(wb._sheets)))
    return f"add_sheet: added sheet {_name(ws.title)} at position {wb._sheets.index(ws) + 1}"


def _rename_sheet(wb, op: dict, applied: _Applied) -> str:
    ws = _find_sheet(wb, op["sheet"])
    name = check_sheet_name(op["name"])
    _check_unique(wb, name, keep=ws)
    old = ws.title
    if old == name:
        return f"rename_sheet: {_name(old)} already has that name"
    if old.casefold() == name.casefold():
        # openpyxl's title setter counts the sheet's own name as taken and would answer
        # DATA1 for Data -> DATA: through a name no sheet has, then the asked one.
        spare = next(f"vaf rename {n}" for n in range(len(wb._sheets) + 1)
                     if all(f"vaf rename {n}" != other.casefold() for other in
                            (t.casefold() for t in wb.sheetnames)))
        ws.title = spare
    ws.title = name
    if ws.title != name:
        raise ValueError(f"the sheet could not be named {_name(name)}")
    count = _rewrite_workbook(wb, applied, rename=(old, name))
    return (f"rename_sheet: renamed {_name(old)} to {_name(name)}; rewrote "
            f"{_counted(count, 'reference')}")


def _all_formula_cells(wb):
    from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula
    from openpyxl.worksheet.worksheet import Worksheet
    from openpyxl.cell.cell import MergedCell
    for ws in wb._sheets:
        if not isinstance(ws, Worksheet):
            continue
        for cell in ws._cells.values():
            if isinstance(cell, MergedCell):
                continue
            value = cell._value
            if cell.data_type == "f" or isinstance(value, (ArrayFormula, DataTableFormula)):
                yield ws, cell


def _mentions(text: str, name: str) -> bool:
    folded = text.casefold()
    return name.casefold() in folded or name.replace("'", "''").casefold() in folded


def _rewrite_text(text, home, applied, where, *, rename=None, insert=None, is_formula=True,
                  target_name=None):
    """``text`` rewritten, or None when it stays; a text that could not be read is named in
    the warnings. Skipped untokenized when it cannot name the sheet."""
    if not isinstance(text, str) or not text:
        return None
    # A 3D reference (Sheet1:Sheet3!B9) can span the inserting sheet without naming it.
    if target_name is not None and not _mentions(text, target_name) \
            and not (insert is not None and "!" in text and ":" in text):
        return None
    notes: list = []
    new, ok = _rewrite(text, home, rename, insert, is_formula, notes)
    if not ok:
        applied.warn(f"{where}: a formula could not be read and was left as it is")
    for note in notes:
        applied.warn(f"{where}: {note}")
    return new


def _rewrite_workbook(wb, applied: _Applied, *, rename=None, insert=None) -> int:
    """Every reference in the workbook after a rename or an insert: cell formulas, defined
    names, validation and conditional format formulas, chart series, internal hyperlink
    locations. The count of texts that changed."""
    from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula
    from openpyxl.worksheet.worksheet import Worksheet
    count = 0
    target = rename[0] if rename is not None else insert.sheet
    for ws, cell in _all_formula_cells(wb):
        on_target = insert is not None and ws.title.casefold() == insert.sheet.casefold()
        name = None if on_target else target
        value = cell._value
        where = f"{ws.title}!{cell.coordinate}"
        if isinstance(value, DataTableFormula):
            applied.warn(f"{where}: a data table formula was left as it is")
            continue
        if isinstance(value, ArrayFormula):
            new = _rewrite_text(value.text, ws.title, applied, where, rename=rename,
                                insert=insert, target_name=name)
            if on_target and value.ref:
                ref = _rewrite_text(value.ref, ws.title, applied, where, insert=insert,
                                    is_formula=False)
                if ref is not None:
                    value.ref = ref
                    count += 1
            if new is not None:
                value.text = new
                count += 1
                applied.formula(ws, cell)
            continue
        new = _rewrite_text(value, ws.title, applied, where, rename=rename, insert=insert,
                            target_name=name)
        if new is not None:
            cell._value = new
            count += 1
            applied.formula(ws, cell)
    for scope, names in [(None, wb.defined_names)] + [
            (ws.title, ws.defined_names) for ws in wb._sheets
            if isinstance(getattr(ws, "defined_names", None), dict)]:
        for defined in names.values():
            new = _rewrite_text(defined.attr_text, scope, applied, f"defined name "
                                f"{defined.name}", rename=rename, insert=insert,
                                is_formula=False, target_name=target)
            if new is not None:
                defined.attr_text = new
                count += 1
    for ws in wb._sheets:
        if isinstance(ws, Worksheet):
            for dv in ws.data_validations.dataValidation:
                for attr in ("formula1", "formula2"):
                    new = _rewrite_text(getattr(dv, attr), ws.title, applied,
                                        f"{ws.title} validation", rename=rename, insert=insert,
                                        is_formula=False)
                    if new is not None:
                        setattr(dv, attr, new)
                        count += 1
            for cf in ws.conditional_formatting:
                for rule in cf.rules:
                    formulas = list(rule.formula or ())
                    for i, text in enumerate(formulas):
                        new = _rewrite_text(text, ws.title, applied,
                                            f"{ws.title} conditional format", rename=rename,
                                            insert=insert, is_formula=False)
                        if new is not None:
                            formulas[i] = new
                            count += 1
                    if formulas != list(rule.formula or ()):
                        rule.formula = formulas
            # Internal hyperlinks go to a place in the workbook: after a rename they name
            # the new sheet, after an insert they go where the cell they named went.
            for cell in ws._cells.values():
                link = getattr(cell, "_hyperlink", None)
                if link is None:
                    continue
                if link.location:
                    new = _rewrite_text(link.location, ws.title, applied, "a hyperlink",
                                        rename=rename, insert=insert, is_formula=False)
                    if new is not None:
                        link.location = new
                        count += 1
                elif isinstance(link.target, str) and link.target.startswith("#"):
                    new = _rewrite_text(link.target[1:], ws.title, applied, "a hyperlink",
                                        rename=rename, insert=insert, is_formula=False)
                    if new is not None:
                        link.target = "#" + new
                        count += 1
        for chart in getattr(ws, "_charts", ()):
            count += _rewrite_chart(chart, applied, rename=rename, insert=insert)
    return count


def _rewrite_chart(chart, applied, *, rename=None, insert=None) -> int:
    count = 0
    # A loaded chart lists itself among its plot's charts (openpyxl's read_chart): each
    # once, or a reference would be shifted twice.
    charts = {id(one): one for one in [chart] + list(getattr(chart, "_charts", ()) or ())}
    for one in charts.values():
        for series in getattr(one, "series", ()) or ():
            for attr in ("val", "cat", "xVal", "yVal", "bubbleSize", "tx"):
                source = getattr(series, attr, None)
                if source is None:
                    continue
                for kind in ("numRef", "strRef", "multiLvlStrRef"):
                    ref = getattr(source, kind, None)
                    if ref is None or not getattr(ref, "f", None):
                        continue
                    new = _rewrite_text(ref.f, None, applied, "a chart series", rename=rename,
                                        insert=insert, is_formula=False)
                    if new is not None:
                        ref.f = new
                        count += 1
    return count


def _shift_range_text(text: str, insert: _Insert) -> Optional[str]:
    """A space-separated list of plain ranges (an sqref) after the insert; "" when every
    range moved off the sheet."""
    out = []
    for part in text.split():
        moved = _shift_body(part, insert)
        if moved is None:
            out.append(part)
        elif moved != "#REF!":
            out.append(moved)
    return " ".join(out)


def _insert_rows(wb, op: dict, applied: _Applied) -> str:
    from openpyxl.cell.cell import MergedCell
    from openpyxl.worksheet.cell_range import MultiCellRange
    ws = _sheet(wb, op)
    row = op["row"]
    count = op.get("count", 1)
    last = ws.max_row if ws._cells else 0
    if last >= row and last + count > MAX_ROW:
        raise ValueError(f"the sheet's last row ({last:,}) would pass row {MAX_ROW:,}")
    insert = _Insert(ws.title, row, count, tuple(t.casefold() for t in wb.sheetnames))
    # A merge spanning the inserted rows grows by a placeholder for every new position.
    applied.cells += sum(count * (m.max_col - m.min_col + 1) for m in ws.merged_cells.ranges
                         if m.min_row < row <= m.max_row)
    _budget(applied)
    # The cells, from the bottom up: no cell lands on one not yet moved. Not openpyxl's
    # insert_rows, which first makes a cell for every position of the used range below.
    moved = sorted((key for key in ws._cells if key[0] >= row), reverse=True)
    for key in moved:
        cell = ws._cells.pop(key)
        cell.row = key[0] + count
        ws._cells[(cell.row, key[1])] = cell
        link = getattr(cell, "_hyperlink", None)
        if link is not None:
            link.ref = cell.coordinate
    # Row heights and the other row properties move with their rows.
    # A row's properties pushed past the last row are dropped, as Excel drops the formatting
    # of the rows it pushes off the sheet (cells there were refused above).
    dims = ws.row_dimensions
    for index in sorted((k for k in list(dims.keys()) if k >= row), reverse=True):
        dim = dims.pop(index)
        if index + count > MAX_ROW:
            continue
        dim.index = index + count
        dims[index + count] = dim
    # Merges: moved, or grown when they span the inserted rows (new MergedCells there).
    ranges = list(ws.merged_cells.ranges)
    for mcr in ranges:
        shifted = _shift_rows(mcr.min_row, mcr.max_row, insert)
        if shifted is None:
            continue
        grew = mcr.min_row < row <= mcr.max_row
        mcr.min_row, mcr.max_row = shifted
        if grew:
            for r in range(row, row + count):
                for c in range(mcr.min_col, mcr.max_col + 1):
                    if (r, c) not in ws._cells:
                        ws._cells[(r, c)] = MergedCell(ws, row=r, column=c)
    ws.merged_cells.ranges = set(ranges)
    # Data validations and conditional formats: their ranges (formulas below).
    kept = []
    for dv in ws.data_validations.dataValidation:
        new = _shift_range_text(str(dv.sqref), insert)
        if new != str(dv.sqref):
            dv.sqref = MultiCellRange(new)
        if new:
            kept.append(dv)
    ws.data_validations.dataValidation = kept
    _shift_conditional_formats(ws, insert)
    for table in ws.tables.values():
        new = _shift_range_text(table.ref, insert)
        if new and new != table.ref:
            table.ref = new
            if table.autoFilter is not None and table.autoFilter.ref:
                table.autoFilter.ref = new
    if ws.auto_filter.ref:
        new = _shift_range_text(ws.auto_filter.ref, insert)
        if new != ws.auto_filter.ref:
            ws.auto_filter.ref = new or None
    if ws._print_rows is not None:
        shifted = _shift_rows(ws._print_rows.min_row, ws._print_rows.max_row, insert)
        if shifted is not None:
            ws._print_rows.min_row, ws._print_rows.max_row = shifted
    if ws._print_area is not None and ws._print_area.ranges:
        kept = []
        for cr in ws._print_area.ranges:
            shifted = _shift_rows(cr.min_row, cr.max_row, insert)
            if shifted is not None:
                cr.min_row, cr.max_row = shifted
                kept.append(cr)
        ws._print_area.ranges = set(kept)
    frozen = ws.freeze_panes
    if frozen:
        area = parse_range(frozen)
        if area.min_row > row:
            ws.freeze_panes = _a1(area.min_col, area.min_row + count, area.min_col,
                                  area.min_row + count)
    rewritten = _rewrite_workbook(wb, applied, insert=insert)
    applied.touch(ws, row, row + min(count, READBACK_ROWS), 1)
    return (f"insert_rows: inserted {_counted(count, 'row')} before row {row} of "
            f"{_name(ws.title)}; moved {_counted(len(moved), 'cell')} and rewrote "
            f"{_counted(rewritten, 'reference')}")


def _shift_conditional_formats(ws, insert: _Insert) -> None:
    from collections import OrderedDict

    from openpyxl.formatting.formatting import ConditionalFormatting
    old = ws.conditional_formatting._cf_rules
    rebuilt: OrderedDict = OrderedDict()
    for cf, rules in old.items():
        sqref = _shift_range_text(str(cf.sqref), insert)
        if not sqref:
            continue
        key = cf if sqref == str(cf.sqref) else ConditionalFormatting(sqref=sqref,
                                                                       pivot=cf.pivot)
        rebuilt.setdefault(key, []).extend(rules)
    ws.conditional_formatting._cf_rules = rebuilt


def _freeze(wb, op: dict, applied: _Applied) -> str:
    ws = _sheet(wb, op)
    area = parse_range(op["cell"])
    coord = _a1(area.min_col, area.min_row, area.min_col, area.min_row)
    ws.freeze_panes = coord
    if coord == "A1":
        return f"freeze: unfroze {_name(ws.title)}"
    parts = []
    if area.min_row > 1:
        parts.append(f"rows 1-{area.min_row - 1}")
    if area.min_col > 1:
        parts.append(f"columns A-{_col_letters(area.min_col - 1)}")
    return f"freeze: froze {' and '.join(parts)} of {_name(ws.title)}"


_APPLY = {"set_values": _set_values, "format": _format, "add_sheet": _add_sheet,
          "rename_sheet": _rename_sheet, "insert_rows": _insert_rows, "freeze": _freeze}


def apply_operations(wb, operations) -> _Applied:
    """Every operation on the live workbook ``wb``, in order; the first that fails raises
    `WorkbookOperationError` and the caller saves nothing. Internal: the edit runs in the
    worker through `edit_workbook`."""
    applied = _Applied()
    for index, op in enumerate(operations):
        kind = op.get("op")
        try:
            applied.changes.append(_line(_APPLY[kind](wb, op, applied)))
        except WorkbookOperationError:
            raise
        except MemoryError:
            raise
        except ValueError as e:
            raise WorkbookOperationError(index, kind, _line(str(e)), refusal=e) from None
        except Exception as e:
            raise WorkbookOperationError(index, kind, "could not be applied to this "
                                         "workbook") from e
    return applied


# ---- the edit, in the worker or in-process ------------------------------------------------

_HINT = "Continue with read_file on this file: sheet={sheet}, start_line={row}."


def _cell_name(ws, cell) -> str:
    return _line(f"{_quote_sheet(ws.title)}!{cell.coordinate}")


def _codes(data: bytes, names) -> list:
    from vaf.core.workbook_model import _package_warnings
    return [code for code, _severity, _message in _package_warnings(data, names)]


def _edit_local(data: bytes, request: dict, max_unpacked_bytes: int,
                max_cells: int, *, deadline: Optional[float] = None,
                in_worker: bool = False) -> tuple:
    """The edit on the package bytes, in this process: the body the worker runs. ONE
    ``edit``-mode load (or a new workbook), the operations, one save, the recalculation
    (``request["recalc"]``, see vaf/core/workbook_recalc.py; ``deadline`` is the request's
    end, None in-process), then the readback from the bytes with the values. Returns (the
    answer's fields, the saved bytes)."""
    from vaf.core.workbook_model import _source_format, _text_request, _workbook_text_local
    openpyxl = _import_openpyxl()
    max_out = int(request["max_out"])
    if request["new"]:
        wb = openpyxl.Workbook()
        wb.active.title = "Sheet1"
        before: list = []
        source_format = "xlsx"
    else:
        names = _checked_package(data, "edit", max_unpacked_bytes, max_cells)
        wb = _load_workbook(openpyxl, data, "edit", names)
        before = _codes(data, names)
        source_format = _source_format(data, names)
    del data
    applied = apply_operations(wb, request["operations"])
    formula_count = sum(1 for _ in _all_formula_cells(wb))
    listed = [_cell_name(ws, cell) for ws, cell in applied.formula_list[:FORMULA_CELLS_LISTED]
              if cell.parent is ws and ws in wb._sheets]
    if len(applied.formula_ids) > FORMULA_CELLS_LISTED:
        listed.append(f"+{len(applied.formula_ids) - FORMULA_CELLS_LISTED:,} more")
    touched = applied.touched
    readback_request = None
    # (the sheet, the last row asked, the sheet's last row): rows after the readback.
    after_rows = None
    chars = int(request["readback_chars"] or 0)
    if chars:
        if touched is not None and touched[0] in wb._sheets:
            ws, first, last = touched
            last = min(last, first + READBACK_ROWS)
            readback_request = _text_request(ws.title, first, last, chars, "en", _HINT)
            after_rows = (ws.title, last, ws.max_row)
        else:
            readback_request = _text_request(None, 1, None, chars, "en", _HINT)
    sheets = list(wb.sheetnames)
    # Plain values from here on: a sheet or a cell still referenced keeps the whole
    # workbook alive through the readback's own load, in the same capped worker.
    changes, warnings, wide = applied.changes, list(applied.warnings), applied.wide
    del applied, touched
    ws = None
    buffer = io.BytesIO()
    try:
        wb.save(buffer)
    except MemoryError:
        raise
    except Exception as e:
        raise OfficeFileUnreadable("not a valid Excel file: the edited workbook could not be "
                                   "saved", "invalid") from e
    # The calculator's copy comes from this same workbook, saved once more by openpyxl after
    # the person's save (no second load): LibreOffice reads only what openpyxl wrote. A save
    # already over the limit is refused below, so it is not prepared first.
    from vaf.core.workbook_recalc import _recalc_local, prepared_for
    recalculator = request.get("recalc") or {"state": "skipped", "reason": "skipped"}
    prepared = None
    if buffer.tell() <= max_out:
        prepared, recalculator = prepared_for(recalculator, wb, deadline)
    del wb, ws
    gc.collect()
    out = buffer.getvalue()
    del buffer
    if len(out) > max_out:
        raise OfficeFileUnreadable(f"too large to save here (over {max_out >> 20} MB)",
                                   "too_large")
    with zipfile.ZipFile(io.BytesIO(out)) as zf:
        after = set(_codes(out, frozenset(zf.namelist())))
    lost = [code for code in before if code not in after]
    # The values, before the readback renders the saved bytes: the save left every formula
    # empty. A failed recalculation keeps the save and says why.
    out, recalc = _recalc_local(
        out, recalculator, prepared, max_bytes=max_out,
        max_unpacked_bytes=max_unpacked_bytes, max_cells=max_cells, deadline=deadline,
        written=[name for name in listed if not name.startswith("+")], in_worker=in_worker)
    prepared = None
    if wide:
        warnings.append("columns past GR (the 200th) are not shown in the readback or by "
                        "read_file; what was written there is saved")
    readback = ""
    if readback_request is not None:
        try:
            readback = _workbook_text_local(out, readback_request, max_unpacked_bytes,
                                            max_cells)
            readback = _continued(readback, after_rows, chars)
        except Exception as e:
            reason = str(e) if isinstance(e, (OfficeFileUnreadable, KeyError)) else ""
            warnings.append(_line("the changed rows could not be shown here"
                                  + (f" ({reason})" if reason else "")
                                  + "; the edit is saved"))
            readback = ""
    answer = {"sheets": sheets, "changes": changes, "formula_cells": listed,
              "formula_count": formula_count, "lost": lost, "warnings": warnings[:1_000],
              "readback": readback, "size": len(out), "source_format": source_format,
              "recalc": recalc}
    return answer, out


def _continued(readback: str, after_rows, chars: int) -> str:
    """The readback, with the line `workbook_text` ends a cut window with when rows follow
    the ones asked: the readback asks at most 31 rows, so a longer sheet would otherwise end
    without saying where to go on. In the same words, so it parses the same."""
    if not after_rows or not readback:
        return readback
    from vaf.core.workbook_model import _hint, _hint_template, _text_quote
    name, last, max_row = after_rows
    if max_row <= last or readback.rsplit("\n", 1)[-1].startswith("[Rows "):
        return readback
    lines = readback.split("\n")
    following = last + 1

    def closing(row: int) -> str:
        return (f"[Rows {row}-{max_row} of {_text_quote(name)} not shown. "
                f"{_hint(_hint_template(_HINT), name, row)}]")

    # Room for the line: the last rows shown give way, and the line then names the first
    # of them, so the next call always starts at the first row not shown.
    while sum(len(line) + 1 for line in lines) + len(closing(following)) > chars:
        row = re.match(r"(\d+) \| ", lines[-1]) if len(lines) > 1 else None
        if row is None or not any(re.match(r"\d+ \| ", line) for line in lines[:-1]):
            return readback
        following = int(row.group(1))
        lines.pop()
    return "\n".join(lines + [closing(following)])


def edit_workbook(path, operations, *, readback_chars: int = READBACK_DEFAULT_CHARS,
                  recalculate: bool = True, max_bytes: int = OFFICE_OPEN_MAX_BYTES,
                  max_unpacked_bytes: int = XLSX_MAX_UNPACKED_BYTES,
                  max_cells: int = XLSX_MAX_CELLS, queue_key=None) -> WorkbookEdit:
    """``operations`` applied to the workbook at ``path`` (None: a new workbook with one
    sheet, ``Sheet1``), saved once, all or nothing, in the workbook worker; the result's
    ``data`` is the saved workbook, which the caller writes (this function writes no file).
    ``path`` may be an open binary file instead: seekable, read from its start, left open.

    ``readback_chars`` (0 for none, otherwise clamped to 2,000..200,000) bounds the
    readback: the `workbook_text` rendering, in en, of the rows the last row-touching
    operation touched (at most 31), from the saved bytes, or the overview when no
    operation touched rows. ``queue_key`` is the person the edit waits for in the
    ``workbook`` queue.

    ``recalculate`` (default True) fills the values LibreOffice can calculate here after the
    save, in the same worker request (`vaf.recalculate_workbook`'s body, by the setting
    ``workbook_recalc``); ``recalc`` reports it, and a failed recalculation never fails the
    edit.

    Raises `WorkbookOperationError` (a ValueError) for an operation that cannot be applied,
    before any worker starts when the list itself is malformed; `OfficeFileUnreadable` for a
    file over a cap or not a workbook, and with reason ``too_large`` for a save over
    ``max_bytes``; `vaf.QueueBusy` and `vaf.ReaderUnavailable` as the readers do; ImportError
    naming ``vaf[docs]`` without openpyxl; and the OSError of reading the file."""
    _import_openpyxl()
    check_operations(operations)
    operations = json.loads(json.dumps(operations))
    if type(readback_chars) is not int or readback_chars < 0:
        raise ValueError("readback_chars is a whole number, 0 for no readback")
    from vaf.core.workbook_model import _clamp_chars
    chars = _clamp_chars(readback_chars) if readback_chars else 0
    if type(recalculate) is not bool:
        raise ValueError("recalculate is True or False")
    request = {"operations": operations, "new": path is None, "readback_chars": chars,
               "max_out": int(max_bytes)}
    from vaf.core import workbook_pool
    from vaf.core.workbook_recalc import from_report, recalc_request, recalc_slot
    held: dict = {}

    def run(source):
        if not workbook_pool.isolated():
            data = source() if callable(source) else source
            held["revision"] = hashlib.sha256(data).hexdigest() if path is not None else None
            return _edit_local(data, request, max_unpacked_bytes, max_cells)

        def read() -> bytes:
            data = source() if callable(source) else source
            held["revision"] = hashlib.sha256(data).hexdigest() if path is not None else None
            return data

        return workbook_pool.edit_package(read, request, max_unpacked_bytes=max_unpacked_bytes,
                                          max_cells=max_cells, queue_key=queue_key)

    if path is None:
        with recalc_slot(recalc_request(recalculate)) as request["recalc"]:
            answer, out = run(b"")
    else:
        with _package_reader(path, max_bytes) as package:
            with recalc_slot(recalc_request(recalculate)) as request["recalc"]:
                answer, out = run(package)
    return WorkbookEdit(data=out, source_revision=held.get("revision"),
                        source_format=answer["source_format"], sheets=list(answer["sheets"]),
                        changes=list(answer["changes"]),
                        formula_cells=list(answer["formula_cells"]),
                        formula_count=int(answer["formula_count"]), lost=list(answer["lost"]),
                        warnings=list(answer["warnings"]), readback=answer["readback"],
                        recalc=from_report(answer["recalc"]))
