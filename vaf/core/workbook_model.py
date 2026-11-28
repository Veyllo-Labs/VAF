# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A workbook as data: one window of one sheet, with the text Excel shows and how it looks.

`read_workbook(path)` opens an .xlsx or .xlsm under the package caps of
vaf/core/office_package.py, in a worker process of its own, and returns a `WorkbookModel`: every sheet's name, state and
size, and for the chosen sheet a window of cells with their value, formula, display text
(vaf/core/excel_numfmt.py), effective alignment and style, plus column widths, row heights,
merged ranges, frozen panes and gridlines. Every field is a plain JSON type, so `to_dict()`
is what a route serves and what a tool hands a model.

The shape follows the Word model (vaf/core/docx_native_model.py): dataclasses, a
``schema_version``, `to_dict()` through the same `dataclass_to_dict`, and warnings of
``{id, code, message, severity}``. Its `DocxWarning` is not reused: the name and its
TypeScript mirror (web/lib/docxNative.ts) are Word's, and a warning here also names its sheet.
There is no ``from_dict`` on the facade: the model is a view, and an edit goes through
operations on an ``edit``-mode workbook, not through a model sent back. The one rebuild is
internal (`_model_from_dict`): `read_workbook` runs in an isolated worker process
(vaf/core/workbook_pool.py), which answers the model as JSON, and the answer is checked
field by field before it becomes a model again.

Cached values. A formula cell's display is the value the file cached when it was last
calculated. openpyxl's full mode reads the formula and not that value, so when the window
holds formulas one more pass in ``stream`` mode (read-only, flat memory) over the same bytes
reads the cached values of exactly the window; a second full load would double the memory
(measured: 200k cells, +82 MB for each full load, +2.5 MB for the read-only pass). A formula
whose file cached nothing (a workbook written by a program that does not calculate) shows
``""`` and the model says so with a ``no_cached_values`` warning; nothing is computed here.

Content is data. No formula is evaluated, no hyperlink, external link or DDE target is
fetched (``read`` mode drops external links), no macro runs. Cell text, formulas and sheet
names come back verbatim; whoever hands them to a model frames them as data
(docs/documents/EXCEL_WORKBOOK.md).

The module is stdlib at import time; openpyxl is imported when a workbook is read.
"""
from __future__ import annotations

import datetime as _dt
import io
import re
import zipfile
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from typing import Any, Literal, Optional, Union, get_args, get_origin, get_type_hints

from vaf.core.docx_native_model import dataclass_to_dict
from vaf.core.excel_numfmt import (DEFAULT_PALETTE, builtin_format, format_value,
                                   resolve_color, resolve_locale, theme_colors)
from vaf.core.office_package import (OFFICE_OPEN_MAX_BYTES, XLSX_MAX_CELLS,
                                     XLSX_MAX_UNPACKED_BYTES, OfficeFileUnreadable,
                                     _checked_package, _import_openpyxl, _load_workbook,
                                     _package_bytes, _refuse_ole2)

__all__ = ["CellModel", "CellStyle", "ColumnInfo", "MergedRange", "RowInfo", "SheetInfo",
           "SheetWindow", "WINDOW_MAX_CELLS", "WINDOW_MAX_COLS", "WINDOW_MAX_ROWS",
           "WorkbookModel", "WorkbookWarning", "read_workbook"]

WINDOW_MAX_ROWS = 5_000
WINDOW_MAX_COLS = 200
WINDOW_MAX_CELLS = 50_000
# Excel's sizes at its default font (Calibri 11): a maximum digit width of 7 px, a column of
# 8.43 characters (64 px) and a row of 15 pt (20 px).
_MAX_DIGIT_WIDTH_PX = 7
_DEFAULT_COL_WIDTH_PX = 64
_DEFAULT_ROW_HEIGHT_PT = 15.0

CellKind = Literal["empty", "number", "text", "bool", "date", "error"]


@dataclass
class WorkbookWarning:
    id: str
    code: str
    message: str
    severity: Literal["info", "warning"] = "warning"
    sheet: str = ""


@dataclass
class SheetInfo:
    index: int
    name: str
    state: str = "visible"
    kind: Literal["worksheet", "chartsheet"] = "worksheet"
    max_row: int = 0
    max_col: int = 0
    tab_color: str = ""


@dataclass
class ColumnInfo:
    index: int
    letter: str
    width_px: int = _DEFAULT_COL_WIDTH_PX
    hidden: bool = False


@dataclass
class RowInfo:
    index: int
    height_px: int
    hidden: bool = False


@dataclass
class MergedRange:
    min_row: int
    min_col: int
    max_row: int
    max_col: int


@dataclass
class CellModel:
    row: int
    col: int
    ref: str
    kind: CellKind = "empty"
    value: Any = None
    formula: str = ""
    display: str = ""
    display_color: str = ""
    align: str = "left"
    style: int = 0
    hyperlink: str = ""


@dataclass
class CellStyle:
    bold: bool = False
    italic: bool = False
    underline: str = "none"
    strike: bool = False
    font_name: str = ""
    font_size_pt: Optional[float] = None
    font_color: str = ""
    fill_color: str = ""
    align_h: str = "general"
    align_v: str = ""
    wrap: bool = False
    indent: int = 0
    border_top: Optional[dict] = None
    border_right: Optional[dict] = None
    border_bottom: Optional[dict] = None
    border_left: Optional[dict] = None
    number_format: str = "General"


@dataclass
class SheetWindow:
    index: int
    name: str
    first_row: int
    first_col: int
    last_row: int
    last_col: int
    max_row: int
    max_col: int
    truncated: bool = False
    frozen_rows: int = 0
    frozen_cols: int = 0
    show_gridlines: bool = True
    default_col_width_px: int = _DEFAULT_COL_WIDTH_PX
    default_row_height_px: int = 20
    columns: list[ColumnInfo] = field(default_factory=list)
    rows: list[RowInfo] = field(default_factory=list)
    merges: list[MergedRange] = field(default_factory=list)
    cells: list[CellModel] = field(default_factory=list)


@dataclass
class WorkbookModel:
    schema_version: int = 1
    source_format: Literal["xlsx", "xlsm"] = "xlsx"
    locale: str = "en"
    date1904: bool = False
    active_sheet: int = 0
    sheets: list[SheetInfo] = field(default_factory=list)
    sheet: Optional[SheetWindow] = None
    styles: list[CellStyle] = field(default_factory=list)
    warnings: list[WorkbookWarning] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return dataclass_to_dict(self)


# ---- what the package holds that the model does not show --------------------------------

# (code, part prefixes, severity, message). "Present in the package, not represented in the
# model"; what an edit save does with each is the editing lanes' to measure.
_PART_WARNINGS = (
    ("charts", ("xl/charts/",), "warning", "The workbook has charts, which are not shown."),
    ("images", ("xl/media/",), "warning", "The workbook has pictures, which are not shown."),
    ("macros", ("xl/vbaProject.bin",), "info",
     "The workbook has macros. They are never run here."),
    ("form_controls", ("xl/ctrlProps/",), "warning",
     "The workbook has form controls, which are not shown."),
    ("slicers", ("xl/slicers/", "xl/timelines/"), "warning",
     "The workbook has slicers or timelines, which are not shown."),
    ("external_links", ("xl/externalLinks/",), "info",
     "The workbook links to other workbooks. The links are not followed."),
    ("threaded_comments", ("xl/threadedComments/",), "info",
     "The workbook has threaded comments, which are not shown."),
)
_SHAPE_MARKERS = (b"<xdr:sp", b"<xdr:grpSp", b"<xdr:cxnSp")


def _package_warnings(data: bytes, names) -> list[tuple[str, str, str]]:
    found = []
    for code, prefixes, severity, message in _PART_WARNINGS:
        if any(name.startswith(prefix) for name in names for prefix in prefixes):
            found.append((code, severity, message))
    drawings = sorted(n for n in names if n.startswith("xl/drawings/") and n.endswith(".xml")
                      and "/_rels/" not in n)
    if drawings:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            for name in drawings:
                part = zf.read(name)
                if any(marker in part for marker in _SHAPE_MARKERS):
                    found.append(("shapes", "warning",
                                  "The workbook has shapes or text boxes, which are not shown."))
                    break
    order = [code for code, *_ in _PART_WARNINGS]
    order.insert(2, "shapes")
    found.sort(key=lambda item: order.index(item[0]))
    return found


def _source_format(data: bytes, names) -> str:
    if "xl/vbaProject.bin" in names:
        return "xlsm"
    if "[Content_Types].xml" in names:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            if b"macroEnabled" in zf.read("[Content_Types].xml"):
                return "xlsm"
    return "xlsx"


# ---- sizes, colours and styles ------------------------------------------------------------

def _col_px(width_chars) -> int:
    """ECMA-376 Part 1, 18.3.1.13: the pixel width of a stored column width, at a maximum
    digit width of 7 px. 9.140625 gives 64 and 38 gives 266."""
    w = float(width_chars)
    return int(((256 * w + int(128 / _MAX_DIGIT_WIDTH_PX)) / 256) * _MAX_DIGIT_WIDTH_PX)


def _row_px(points) -> int:
    return int(round(float(points) * 96 / 72))


def _color(color, theme, palette) -> str:
    if color is None:
        return ""
    kind = getattr(color, "type", None)
    try:
        if kind == "rgb":
            return resolve_color("rgb", color.rgb, theme=theme, palette=palette)
        if kind == "theme":
            return resolve_color("theme", color.theme, color.tint or 0.0, theme=theme,
                                 palette=palette)
        if kind == "indexed":
            return resolve_color("indexed", color.indexed, color.tint or 0.0, theme=theme,
                                 palette=palette)
    except Exception:
        return ""
    return ""


def _side(side, theme, palette) -> Optional[dict]:
    style = getattr(side, "style", None) if side is not None else None
    if not style:
        return None
    return {"style": str(style), "color": _color(getattr(side, "color", None), theme, palette)}


def _cell_style(cell, theme, palette) -> CellStyle:
    font = cell.font
    fill = cell.fill
    alignment = cell.alignment
    border = cell.border
    fill_color = ""
    if getattr(fill, "fill_type", None):
        fill_color = _color(getattr(fill, "fgColor", None), theme, palette)
    size = getattr(font, "sz", None)
    return CellStyle(
        bold=bool(getattr(font, "b", False)),
        italic=bool(getattr(font, "i", False)),
        underline=str(getattr(font, "u", None) or "none"),
        strike=bool(getattr(font, "strike", False)),
        font_name=str(getattr(font, "name", None) or ""),
        font_size_pt=float(size) if size is not None else None,
        font_color=_color(getattr(font, "color", None), theme, palette),
        fill_color=fill_color,
        align_h=str(getattr(alignment, "horizontal", None) or "general"),
        align_v=str(getattr(alignment, "vertical", None) or ""),
        wrap=bool(getattr(alignment, "wrap_text", False)),
        indent=int(getattr(alignment, "indent", 0) or 0),
        border_top=_side(getattr(border, "top", None), theme, palette),
        border_right=_side(getattr(border, "right", None), theme, palette),
        border_bottom=_side(getattr(border, "bottom", None), theme, palette),
        border_left=_side(getattr(border, "left", None), theme, palette),
        number_format=str(cell.number_format or "General"),
    )


# ---- values --------------------------------------------------------------------------------

def _is_temporal(value) -> bool:
    return isinstance(value, (_dt.datetime, _dt.date, _dt.time, _dt.timedelta))


def _kind(value, data_type) -> str:
    if value is None:
        return "empty"
    if data_type == "e":
        return "error"
    if isinstance(value, bool):
        return "bool"
    if _is_temporal(value):
        return "date"
    if isinstance(value, (int, float)):
        return "number"
    return "text"


def _json_value(value):
    """A plain JSON value: dates and times as ISO 8601, a duration as ``PT<seconds>S``."""
    if isinstance(value, _dt.timedelta):
        seconds = value.total_seconds()
        return f"PT{int(seconds)}S" if seconds == int(seconds) else f"PT{seconds}S"
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, (bool, int, float, str)) or value is None:
        return value
    return str(value)


def _effective_align(align_h: str, kind: str) -> str:
    if align_h and align_h != "general":
        return align_h
    if kind in ("number", "date"):
        return "right"
    if kind in ("bool", "error"):
        return "center"
    return "left"


def _formula_text(value) -> str:
    """The formula of a formula cell with its leading "=", or "" for any other value."""
    text = getattr(value, "text", None)
    if isinstance(text, str):
        return text if text.startswith("=") else "=" + text
    return ""


def _sheet_window_bounds(first_row, first_col, max_rows, max_cols, used_cols=None):
    first_row = max(1, int(first_row))
    first_col = max(1, int(first_col))
    max_cols = max(1, min(int(max_cols), WINDOW_MAX_COLS))
    max_rows = max(1, min(int(max_rows), WINDOW_MAX_ROWS))
    # The cell cap counts the columns the window really holds: a 10-column sheet asked for
    # 200 columns keeps its 500 rows.
    shown_cols = max_cols if used_cols is None else max(1, min(max_cols,
                                                               int(used_cols) - first_col + 1))
    # Rows give way first: a wide sheet keeps its columns.
    if max_rows * shown_cols > WINDOW_MAX_CELLS:
        max_rows = max(1, WINDOW_MAX_CELLS // shown_cols)
    return first_row, first_col, max_rows, max_cols


def _pick_sheet(sheetnames, active_index, sheet) -> int:
    if sheet is None:
        return active_index
    if isinstance(sheet, bool):
        raise KeyError(f"no sheet {sheet!r}: name a sheet or give its number")
    if isinstance(sheet, int):
        if 0 <= sheet < len(sheetnames):
            return sheet
        raise KeyError(f"no sheet number {sheet}: the workbook has {len(sheetnames)} "
                       f"(counted from 0)")
    if isinstance(sheet, str) and sheet in sheetnames:
        return sheetnames.index(sheet)
    raise KeyError(f"no sheet named {sheet!r} in this workbook")


def _cached_values(openpyxl, data, names, sheet_name, wanted, bounds) -> dict:
    """The cached value and type of each wanted coordinate, read in one read-only pass."""
    first_row, last_row, first_col, last_col = bounds
    found: dict = {}
    wb = _load_workbook(openpyxl, data, "stream", names)
    try:
        ws = wb[sheet_name]
        for row in ws.iter_rows(min_row=first_row, max_row=last_row, min_col=first_col,
                                max_col=last_col):
            for cell in row:
                key = (getattr(cell, "row", None), getattr(cell, "column", None))
                if key in wanted:
                    found[key] = (cell.value, getattr(cell, "data_type", None))
    finally:
        wb.close()
    return found


def read_workbook(path, *, sheet=None, first_row: int = 1, first_col: int = 1,
                  max_rows: int = 500, max_cols: int = 50,
                  max_bytes: int = OFFICE_OPEN_MAX_BYTES,
                  max_unpacked_bytes: int = XLSX_MAX_UNPACKED_BYTES,
                  max_cells: int = XLSX_MAX_CELLS, locale=None,
                  queue_key=None) -> WorkbookModel:
    """The `WorkbookModel` of the workbook at ``path``: all sheets, and one window of the
    chosen ``sheet`` (a name, an index from 0, or None for the active sheet) starting at
    ``first_row`` / ``first_col``. The window is clipped to ``max_rows`` (at most 5,000)
    by ``max_cols`` (at most 200) and to `WINDOW_MAX_CELLS` cells, rows first; it never
    raises for that, and ``truncated`` says the window is smaller than the used range.
    ``locale`` ("de", "de-DE", one of `vaf.core.excel_numfmt.LOCALES`) renders the display
    text of codes without a locale tag and the locale-dependent built-in formats; None
    means en. A locale outside that list, and a tag in a code naming one, fall back to it
    (or to en) with an ``unknown_locale`` warning. ``queue_key`` is the person the load
    waits for in the ``workbook`` queue.

    The whole read runs in an isolated worker process (vaf/core/workbook_pool.py): this
    process reads the file's bytes and gets the model back, and nothing of the workbook is
    loaded here. Raises KeyError for a sheet the workbook does not have, and whatever
    `open_workbook` raises (ImportError naming ``vaf[docs]``, OfficeFileUnreadable,
    `vaf.QueueBusy`, RuntimeError when the worker cannot start, the OSError of reading)."""
    _import_openpyxl()
    data = _package_bytes(path, max_bytes).getvalue()
    _refuse_ole2(data)
    request = {"sheet": sheet, "first_row": first_row, "first_col": first_col,
               "max_rows": max_rows, "max_cols": max_cols, "locale": locale}
    from vaf.core import workbook_pool
    if not workbook_pool.isolated():
        return _read_workbook_local(data, request, max_unpacked_bytes, max_cells)
    return _model_from_dict(workbook_pool.read_model(
        data, request, max_unpacked_bytes=max_unpacked_bytes, max_cells=max_cells,
        queue_key=queue_key))


def _read_workbook_local(data: bytes, request: dict, max_unpacked_bytes: int,
                         max_cells: int) -> WorkbookModel:
    """`read_workbook` on the package bytes, in this process: the body the worker runs, and
    the in-process path with the worker off. ``request`` holds ``sheet``, ``first_row``,
    ``first_col``, ``max_rows``, ``max_cols`` and ``locale``."""
    openpyxl = _import_openpyxl()
    from openpyxl.chartsheet import Chartsheet
    from openpyxl.utils.cell import get_column_letter
    from openpyxl.utils.datetime import MAC_EPOCH

    sheet, locale = request["sheet"], request["locale"]
    first_row, first_col = request["first_row"], request["first_col"]
    max_rows, max_cols = request["max_rows"], request["max_cols"]
    names = _checked_package(data, "read", max_unpacked_bytes, max_cells)
    wb = _load_workbook(openpyxl, data, "read", names)
    try:
        theme = theme_colors(getattr(wb, "loaded_theme", None))
        palette = tuple(resolve_color("rgb", c) or "#000000"
                        for c in (getattr(wb, "_colors", None) or DEFAULT_PALETTE))
        date1904 = getattr(wb, "epoch", None) == MAC_EPOCH
        locale_key, known = resolve_locale(locale)
        model = WorkbookModel(source_format=_source_format(data, names), locale=locale_key,
                              date1904=date1904)

        sheetnames = list(wb.sheetnames)
        sheets = [wb[name] for name in sheetnames]
        try:
            active_index = sheets.index(wb.active) if wb.active is not None else 0
        except ValueError:
            active_index = 0
        model.active_sheet = active_index
        for index, ws in enumerate(sheets):
            chart = isinstance(ws, Chartsheet)
            properties = getattr(ws, "sheet_properties", None) or getattr(ws, "sheetPr", None)
            model.sheets.append(SheetInfo(
                index=index, name=ws.title,
                state=str(getattr(ws, "sheet_state", "visible") or "visible"),
                kind="chartsheet" if chart else "worksheet",
                max_row=0 if chart else int(ws.max_row),
                max_col=0 if chart else int(ws.max_column),
                tab_color=_color(getattr(properties, "tabColor", None), theme, palette),
            ))

        warnings = [(code, severity, message, "")
                    for code, severity, message in _package_warnings(data, names)]
        chosen = _pick_sheet(sheetnames, active_index, sheet)
        ws = sheets[chosen]
        if isinstance(ws, Chartsheet):
            warnings.append(("chartsheet", "warning",
                             "This sheet is a chart, which is not shown.", ws.title))
        else:
            unknown: set = set()
            try:
                window, styles, sheet_warnings = _read_window(
                    openpyxl, data, names, ws, chosen, theme, palette, date1904,
                    (first_row, first_col, max_rows, max_cols), get_column_letter,
                    locale_key, unknown)
            except (MemoryError, OfficeFileUnreadable):
                raise
            except Exception as e:
                # A cached value the read-only pass cannot parse, raised while it iterates.
                raise OfficeFileUnreadable("not a valid Excel file") from e
            model.sheet = window
            model.styles = styles
            warnings.extend(sheet_warnings)
            if unknown:
                warnings.append(("unknown_locale", "info",
                                 "Number formats name a locale not covered here ("
                                 + _quoted_tags(unknown) + "); they are shown in "
                                 + locale_key + ".", ws.title))
        if not known:
            passed = _quoted_tags([str(locale).replace("_", "-")], "you passed")
            warnings.append(("unknown_locale", "info",
                             f"The locale {passed} is not covered here; "
                             f"the display text is shown in {locale_key}.", ""))
        model.warnings = [WorkbookWarning(id=f"w{k + 1}", code=code, message=message,
                                          severity=severity, sheet=sheet_name)
                          for k, (code, severity, message, sheet_name) in enumerate(warnings)]
        return model
    finally:
        wb.close()


def _model_from_dict(payload) -> WorkbookModel:
    """The model the worker answered, rebuilt with every field checked: the dataclass field
    set exactly, every value of its declared type (a bool is no int, a list holds only its
    element type, a border is ``{style, color}``), and nothing else. Raises ValueError for
    anything that is not such a model. Internal: the model the facade hands out is a view,
    and no caller sends one back."""
    return _strict(WorkbookModel, payload)


def _strict(cls, payload):
    if not isinstance(payload, dict):
        raise ValueError(f"{cls.__name__} is not an object")
    names = [f.name for f in fields(cls)]
    if set(payload) != set(names):
        raise ValueError(f"{cls.__name__} has other fields")
    hints = _hints(cls)
    return cls(**{name: _typed(hints[name], payload[name]) for name in names})


_HINTS: dict = {}


def _hints(cls) -> dict:
    if cls not in _HINTS:
        _HINTS[cls] = get_type_hints(cls)
    return _HINTS[cls]


def _typed(hint, value):
    origin = get_origin(hint)
    if hint is Any:
        if value is None or type(value) in (bool, int, float, str):
            return value
    elif origin is Literal:
        if type(value) is str and value in get_args(hint):
            return value
    elif origin is Union:
        if value is None and type(None) in get_args(hint):
            return None
        (inner,) = [arg for arg in get_args(hint) if arg is not type(None)]
        return _typed(inner, value)
    elif origin is list:
        if type(value) is list:
            (inner,) = get_args(hint)
            return [_typed(inner, item) for item in value]
    elif hint is dict:
        # A border side, the one dict field of the model.
        if (type(value) is dict and set(value) == {"style", "color"}
                and all(type(item) is str for item in value.values())):
            return value
    elif is_dataclass(hint):
        return _strict(hint, value)
    elif hint is float:
        if type(value) in (int, float):
            return value
    elif hint in (bool, int, str):
        if type(value) is hint:
            return value
    raise ValueError(f"a value of the wrong type for {hint!r}")


_LOCALE_TAG = re.compile(r"[0-9A-Za-z-]{1,16}")


def _quoted_tags(tags, other: str = "an unknown tag") -> str:
    """The tags a warning may name: a locale tag is short letters, digits and hyphens. Any
    other text came from the file or the caller and could read as an instruction once a model
    sees the warning, so it is reported only as ``other``."""
    shown = sorted({tag if _LOCALE_TAG.fullmatch(tag) else other for tag in tags})
    return ", ".join(shown[:10])


def _frozen(ws) -> tuple[int, int]:
    """Frozen rows and columns from the pane's split, only when the pane is frozen: its
    top-left cell is where the lower pane was scrolled to, and an unfrozen split freezes
    nothing."""
    pane = getattr(getattr(ws, "sheet_view", None), "pane", None)
    if pane is None or getattr(pane, "state", None) not in ("frozen", "frozenSplit"):
        return 0, 0
    try:
        return max(0, int(pane.ySplit or 0)), max(0, int(pane.xSplit or 0))
    except (TypeError, ValueError):
        return 0, 0


def _read_window(openpyxl, data, names, ws, index, theme, palette, date1904, request,
                 get_column_letter, locale, unknown):
    used_rows, used_cols = int(ws.max_row), int(ws.max_column)
    first_row, first_col, max_rows, max_cols = _sheet_window_bounds(*request,
                                                                    used_cols=used_cols)
    last_row = min(first_row + max_rows - 1, used_rows)
    last_col = min(first_col + max_cols - 1, used_cols)
    truncated = first_row > 1 or first_col > 1 or last_row < used_rows or last_col < used_cols

    frozen_rows, frozen_cols = _frozen(ws)
    view = getattr(ws, "sheet_view", None)
    gridlines = getattr(view, "showGridLines", None)
    sheet_format = getattr(ws, "sheet_format", None)
    default_width = getattr(sheet_format, "defaultColWidth", None)
    default_col_px = _col_px(default_width) if default_width else _DEFAULT_COL_WIDTH_PX
    default_height = getattr(sheet_format, "defaultRowHeight", None) or _DEFAULT_ROW_HEIGHT_PT

    window = SheetWindow(index=index, name=ws.title, first_row=first_row, first_col=first_col,
                         last_row=last_row, last_col=last_col, max_row=used_rows,
                         max_col=used_cols, truncated=truncated, frozen_rows=frozen_rows,
                         frozen_cols=frozen_cols,
                         show_gridlines=True if gridlines is None else bool(gridlines),
                         default_col_width_px=default_col_px,
                         default_row_height_px=_row_px(default_height))

    # A <col> span covers min..max; openpyxl keys it by its first letter only. Iterated,
    # never indexed: indexing a missing key creates a dimension.
    widths: dict[int, tuple[int, bool]] = {}
    for dim in list(ws.column_dimensions.values()):
        lo = dim.min or None
        hi = dim.max or None
        if lo is None:
            try:
                from openpyxl.utils.cell import column_index_from_string
                lo = column_index_from_string(dim.index)
            except Exception:
                continue
        hi = hi or lo
        px = _col_px(dim.width) if dim.width else default_col_px
        for col in range(max(lo, first_col), min(hi, last_col) + 1):
            widths[col] = (px, bool(dim.hidden))
    for col in range(first_col, last_col + 1):
        px, hidden = widths.get(col, (default_col_px, False))
        window.columns.append(ColumnInfo(index=col, letter=get_column_letter(col),
                                         width_px=px, hidden=hidden))

    for row_index, dim in sorted(ws.row_dimensions.items()):
        if not (first_row <= row_index <= last_row):
            continue
        if dim.ht is None and not dim.hidden:
            continue
        window.rows.append(RowInfo(index=row_index,
                                   height_px=_row_px(dim.ht if dim.ht is not None
                                                     else default_height),
                                   hidden=bool(dim.hidden)))

    for merged in ws.merged_cells.ranges:
        if (merged.max_row < first_row or merged.min_row > last_row
                or merged.max_col < first_col or merged.min_col > last_col):
            continue
        window.merges.append(MergedRange(min_row=merged.min_row, min_col=merged.min_col,
                                         max_row=merged.max_row, max_col=merged.max_col))

    styles: list[CellStyle] = []
    style_index: dict[str, int] = {}
    by_xf: dict[int, int] = {}

    def style_of(cell) -> int:
        xf = getattr(cell, "style_id", 0) or 0
        if xf in by_xf:
            return by_xf[xf]
        style = _cell_style(cell, theme, palette)
        key = repr(asdict(style))
        if key not in style_index:
            style_index[key] = len(styles)
            styles.append(style)
        by_xf[xf] = style_index[key]
        return by_xf[xf]

    pending = []
    if last_row >= first_row and last_col >= first_col:
        for row in ws.iter_rows(min_row=first_row, max_row=last_row, min_col=first_col,
                                max_col=last_col):
            for cell in row:
                value = cell.value
                styled = bool(getattr(cell, "has_style", False)) and bool(
                    getattr(cell, "style_id", 0))
                if value is None and not styled:
                    continue
                pending.append(cell)

    # A formula cell: openpyxl's full mode holds "=..." (data type "f") or an array formula
    # object carrying its text. A data table formula has no text; it is still a formula,
    # whose display is its cached value.
    formulas = {}
    for cell in pending:
        if cell.data_type == "f" or _formula_text(cell.value):
            text = cell.value if isinstance(cell.value, str) else _formula_text(cell.value)
            formulas[(cell.row, cell.column)] = text
    cached = {}
    if formulas:
        cached = _cached_values(openpyxl, data, names, ws.title, set(formulas),
                                (first_row, last_row, first_col, last_col))

    sheet_warnings = []
    missing_cache = False
    for cell in pending:
        coordinate = (cell.row, cell.column)
        formula = formulas.get(coordinate, "")
        if coordinate in formulas:
            value, data_type = cached.get(coordinate, (None, None))
            if value is None:
                missing_cache = True
        else:
            value, data_type = cell.value, cell.data_type
        kind = _kind(value, data_type)
        style = style_of(cell)
        number_format = styles[style].number_format
        # A locale-dependent built-in (ids 14 to 22) has no code in the file: the locale's.
        builtin = builtin_format(getattr(getattr(cell, "_style", None), "numFmtId", None),
                                 locale)
        if kind == "error":
            display, color = str(value), ""
        else:
            display, color = format_value(value, builtin or number_format, date1904=date1904,
                                          palette=palette, locale=locale,
                                          unknown_locales=unknown)
        link = getattr(cell, "hyperlink", None)
        target = ""
        if link is not None:
            target = getattr(link, "target", None) or ""
            if not target and getattr(link, "location", None):
                target = "#" + str(link.location)
        window.cells.append(CellModel(
            row=cell.row, col=cell.column, ref=f"{get_column_letter(cell.column)}{cell.row}",
            kind=kind, value=_json_value(value), formula=formula, display=display,
            display_color=color, align=_effective_align(styles[style].align_h, kind),
            style=style, hyperlink=str(target)))

    if any(True for _ in ws.conditional_formatting):
        sheet_warnings.append(("conditional_formatting", "info",
                               "This sheet has conditional formatting, which the display "
                               "does not apply.", ws.title))
    if missing_cache:
        sheet_warnings.append(("no_cached_values", "warning",
                               "Formulas in this window have no value saved in the file; they "
                               "are shown empty and are not calculated here.", ws.title))
    return window, styles, sheet_warnings


# ---- what an editor's HTML view of the workbook would lose ------------------------------------

LOSS_REASONS = ("sheet_names", "too_large", "merged_cells", "images_or_charts", "formulas",
                "numbers", "formatting")


def _html_loss_reasons(wb, max_sheets: int, max_rows: int, max_cols: int) -> list:
    """Reason codes (`LOSS_REASONS`) for what writing ``wb`` back from a view of plain text
    cells, at most ``max_sheets`` sheets of ``max_rows`` by ``max_cols``, would lose; [] when
    nothing. A pure function of the loaded workbook, so it runs where the load runs: in the
    worker."""
    reasons: list = []
    if len(wb.sheetnames) > max_sheets:
        # More sheets than the view shows: lossy whatever they hold. Walking every one of
        # them stalled the event loop (200 empty sheets: 5.5 s).
        return ["too_large"]
    for i, ws in enumerate(wb.worksheets):
        if ws.title != f"Sheet{i + 1}":
            reasons.append("sheet_names")
        if ws.max_row > max_rows or ws.max_column > max_cols:
            reasons.append("too_large")
        if ws.merged_cells.ranges:
            reasons.append("merged_cells")
        if getattr(ws, "_images", None) or getattr(ws, "_charts", None):
            reasons.append("images_or_charts")
        # The used range only: iter_rows makes a cell object for every position it is asked
        # for, an empty one included (500 x 30 per empty sheet).
        for row in ws.iter_rows(max_row=min(ws.max_row, max_rows),
                                max_col=min(ws.max_column, max_cols)):
            for cell in row:
                if cell.data_type == "f":
                    reasons.append("formulas")
                elif cell.value is not None and not isinstance(cell.value, str):
                    reasons.append("numbers")
                if cell.has_style and cell.style_id:
                    reasons.append("formatting")
    return sorted(set(reasons))


def loss_reasons(path, *, max_sheets: int, max_rows: int, max_cols: int,
                 max_bytes: int = OFFICE_OPEN_MAX_BYTES,
                 max_unpacked_bytes: int = XLSX_MAX_UNPACKED_BYTES,
                 max_cells: int = XLSX_MAX_CELLS, queue_key=None) -> list:
    """What a view of plain text cells (``max_sheets`` by ``max_rows`` by ``max_cols``)
    would lose of the workbook at ``path``, as `LOSS_REASONS` codes. The ``read`` load it
    needs runs in the worker, which answers only the codes, so no openpyxl runs in this
    process for it. Raises what `read_workbook` raises."""
    _import_openpyxl()
    data = _package_bytes(path, max_bytes).getvalue()
    _refuse_ole2(data)
    limits = {"max_sheets": int(max_sheets), "max_rows": int(max_rows),
              "max_cols": int(max_cols)}
    from vaf.core import workbook_pool
    if not workbook_pool.isolated():
        names = _checked_package(data, "read", max_unpacked_bytes, max_cells)
        wb = _load_workbook(_import_openpyxl(), data, "read", names)
        try:
            return _html_loss_reasons(wb, **limits)
        finally:
            wb.close()
    return workbook_pool.loss_reasons(data, limits, max_unpacked_bytes=max_unpacked_bytes,
                                      max_cells=max_cells, queue_key=queue_key)
