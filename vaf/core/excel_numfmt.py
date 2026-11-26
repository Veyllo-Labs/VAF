# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The text Excel shows for a cell, and the colours a workbook names.

`format_value(value, number_format)` turns a cell's stored value and its number format code
(``'#,##0.00\\ "€"'``) into the display text (``"1,798.25 €"``) and the colour a ``[Red]``
section asks for. openpyxl hands over the raw value and the code and renders nothing, so
without this every reader of a workbook shows ``1798.25`` where the user sees ``1,798.25 €``,
and ``2026-03-01 00:00:00`` where the user sees ``01.03.2026``.

It runs on the server, once, for every consumer: the model's file reader, the librarian, the
agent's spreadsheet tool and the viewer all read the ``display`` field of the workbook model
(`vaf.core.workbook_model`). A second renderer in the browser would be a second copy of these
rules, and the agent and the user would then see different text for one cell.

The locale is en-US: ``.`` as the decimal point, ``,`` for grouping, English month and day
names, whatever locale tag a format carries (``[$€-407]`` gives ``€`` and nothing else).
The rules were measured against LibreOffice headless with "save cell contents as shown" in
en-US; the pinned table is tests/test_excel_numfmt.py. Where LibreOffice and Excel are known
to differ, the Excel behaviour is the one built, and the test pins it apart with its reason:

- serials below 61 in the 1900 system count from Excel's day 1 = 1900-01-01, including
  Excel's nonexistent 1900-02-29 at serial 60 (LibreOffice shows them one day earlier);
- each ``%`` multiplies by 100 (LibreOffice multiplies once however many there are);
- a boolean shows ``TRUE`` / ``FALSE`` under any format (LibreOffice formats it as 1 / 0);
- ``A/P`` and ``AM/PM`` print in the case they are written (LibreOffice lowercases ``A/P``);
- a General exponent has at least two digits, ``1E+16`` (LibreOffice writes ``1E+016``);
- a negative value under a date or time format shows ``########`` in the 1900 system, and a
  date past 9999-12-31 likewise (LibreOffice prints a year before 1900 or past 9999);
- ``?`` pads with a plain space (LibreOffice writes U+2007, the figure space);
- an exponent written ``E+00`` shows at least two digits (LibreOffice shows one when the
  mantissa has ``#`` decimals, and for zero behind ``#`` integer digits);
- a time is first rounded to the microsecond, which absorbs the float's error: 25011.6
  under ``h:mm AM/PM`` is ``2:24 PM`` (LibreOffice shows the float's 2:23).

NAMED BOUNDARIES, rendered differently from Excel on purpose:

- fraction formats (``# ?/?``) show the General text;
- an exponent behind an integer part of several ``0`` (``000.0E+0``) is a multiple of their
  count, as for ``##0.0E+0`` (LibreOffice keeps the exponent at 0 there);
- a code LibreOffice refuses and shows as General, such as an exponent together with ``%``
  or ``,``, renders by the rules above;
- ``*x`` repeats ``x`` to fill the column in Excel; the column width is not known here, so
  the fill prints nothing;
- Excel's General shortens a number to the column width (``1.23457E+11``, ``###``); General
  here is the oracle's width-free form, at most 15 significant digits;
- a display longer than the format plus 400 characters (a number past 1e300 under a grouped
  format, a format of many ``%``) is shown as General;
- the locale-dependent built-in formats 15 to 22 render by the code openpyxl reports for
  them; only id 14 (reported as ``mm-dd-yy``) is the locale short date ``m/d/yyyy``.

`format_value` never raises: a format it cannot read renders as General, and a value it
cannot format comes back as ``str(value)``.

The colour half: `theme_colors` reads the twelve colours of a workbook's theme part and
`resolve_color` turns an rgb, theme (with tint), indexed or auto colour into ``#RRGGBB``.
"""
from __future__ import annotations

import colorsys
import datetime as _dt
import math
import re
from decimal import ROUND_HALF_UP, Context, Decimal, localcontext
from functools import lru_cache
from numbers import Real
from typing import Optional, Sequence

__all__ = ["DEFAULT_PALETTE", "DEFAULT_THEME", "MAX_FORMAT_LEN", "format_value",
           "general_text", "resolve_color", "theme_colors"]

# Excel refuses a number format code longer than this; a longer one is not Excel's.
MAX_FORMAT_LEN = 255
# Past this many characters over the format's own length a display is shown as General.
_DISPLAY_SLACK = 400
# What Excel shows for a date it cannot show (negative, or past 9999-12-31).
_HASHES = "########"
# The last day Excel shows in the 1900 system: 9999-12-31.
_MAX_SERIAL_1900 = 2958465
_US_PER_DAY = 86_400_000_000
_UNIT_US = {"h": 3_600_000_000, "m": 60_000_000, "s": 1_000_000}
_SIG_DIGITS = 15
# Enough digits for 1e308 at full length plus the two digits each "%" adds.
_DECIMAL = Context(prec=1200, Emax=100_000, Emin=-100_000)

_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December")
_DAYS = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")

# ECMA-376 Part 1, 18.8.27: the 64 indexed colours of the default palette. [ColorN] is
# entry N + 7; entries 64 and 65 are the system foreground and background.
DEFAULT_PALETTE = (
    "#000000", "#FFFFFF", "#FF0000", "#00FF00", "#0000FF", "#FFFF00", "#FF00FF", "#00FFFF",
    "#000000", "#FFFFFF", "#FF0000", "#00FF00", "#0000FF", "#FFFF00", "#FF00FF", "#00FFFF",
    "#800000", "#008000", "#000080", "#808000", "#800080", "#008080", "#C0C0C0", "#808080",
    "#9999FF", "#993366", "#FFFFCC", "#CCFFFF", "#660066", "#FF8080", "#0066CC", "#CCCCFF",
    "#000080", "#FF00FF", "#FFFF00", "#00FFFF", "#800080", "#800000", "#008080", "#0000FF",
    "#00CCFF", "#CCFFFF", "#CCFFCC", "#FFFF99", "#99CCFF", "#FF99CC", "#CC99FF", "#FFCC99",
    "#3366FF", "#33CCCC", "#99CC00", "#FFCC00", "#FF9900", "#FF6600", "#666699", "#969696",
    "#003366", "#339966", "#003300", "#333300", "#993300", "#993366", "#333399", "#333333",
)

_NAMED_COLORS = {"black": "#000000", "white": "#FFFFFF", "red": "#FF0000",
                 "green": "#00FF00", "blue": "#0000FF", "yellow": "#FFFF00",
                 "magenta": "#FF00FF", "cyan": "#00FFFF"}

_CONDITION = re.compile(r"^(<=|>=|<>|<|>|=)\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)$")
_ELAPSED = re.compile(r"^(h+|m+|s+)$", re.IGNORECASE)
_COLOR_N = re.compile(r"^color\s*(\d+)$", re.IGNORECASE)
_SYSTEM_LONG_DATE = "dddd, mmmm d, yyyy"
_SYSTEM_TIME = "h:mm:ss AM/PM"


class _Unreadable(Exception):
    """A format code this module does not read; the value then renders as General."""


# ---- parsing ---------------------------------------------------------------------------

class _Section:
    __slots__ = ("tokens", "color", "condition", "kind")

    def __init__(self, tokens, color, condition):
        self.tokens = tokens
        self.color = color
        self.condition = condition
        kinds = {t[0] for t in tokens}
        if kinds & {"date", "ampm", "elapsed"}:
            self.kind = "date"
        elif "digit" in kinds:
            self.kind = "number"
        elif "general" in kinds:
            self.kind = "general"
        elif "text" in kinds:
            self.kind = "text"
        else:
            self.kind = "literal"


def _split_sections(code: str) -> list[str]:
    """Split on ";" outside quotes, escapes and brackets."""
    sections, start, i, n = [], 0, 0, len(code)
    while i < n:
        c = code[i]
        if c == '"':
            end = code.find('"', i + 1)
            if end < 0:
                raise _Unreadable("unterminated quote")
            i = end + 1
            continue
        if c in "\\_*":
            i += 2
            continue
        if c == "[":
            end = code.find("]", i + 1)
            if end < 0:
                raise _Unreadable("unterminated bracket")
            i = end + 1
            continue
        if c == ";":
            sections.append(code[start:i])
            start = i + 1
        i += 1
    sections.append(code[start:])
    return sections


def _tokenize(text: str, palette: Sequence[str]) -> _Section:
    tokens: list[tuple] = []
    color = ""
    condition = None
    i, n = 0, len(text)

    def lit(s):
        if tokens and tokens[-1][0] == "lit":
            tokens[-1] = ("lit", tokens[-1][1] + s)
        else:
            tokens.append(("lit", s))

    while i < n:
        c = text[i]
        if c == '"':
            end = text.find('"', i + 1)
            if end < 0:
                raise _Unreadable("unterminated quote")
            lit(text[i + 1:end])
            i = end + 1
        elif c == "\\":
            if i + 1 >= n:
                raise _Unreadable("dangling escape")
            lit(text[i + 1])
            i += 2
        elif c == "_":
            # The width of the next character, as one space.
            lit(" ")
            i += 2
        elif c == "*":
            # Repeat the next character to fill the column: no column width here.
            i += 2
        elif c == "[":
            end = text.find("]", i + 1)
            if end < 0:
                raise _Unreadable("unterminated bracket")
            inner = text[i + 1:end]
            i = end + 1
            low = inner.strip().lower()
            if low in _NAMED_COLORS:
                color = _NAMED_COLORS[low]
            elif _COLOR_N.match(inner.strip()):
                number = int(_COLOR_N.match(inner.strip()).group(1))
                if 1 <= number <= 56 and number + 7 < len(palette):
                    color = palette[number + 7]
            elif _CONDITION.match(inner.strip()):
                op, number = _CONDITION.match(inner.strip()).groups()
                condition = (op, float(number))
            elif inner.startswith("$"):
                symbol, _, lcid = inner[1:].partition("-")
                if symbol:
                    lit(symbol)
                lcid = lcid.strip().upper()
                if lcid.endswith("F800"):
                    tokens.append(("system", _SYSTEM_LONG_DATE))
                elif lcid.endswith("F400"):
                    tokens.append(("system", _SYSTEM_TIME))
            elif _ELAPSED.match(inner):
                tokens.append(("elapsed", inner[0].lower(), len(inner)))
            # Anything else ([DBNum1], [NatNum1], a calendar tag) changes nothing in en-US.
        elif c == "@":
            tokens.append(("text",))
            i += 1
        elif c in "0#?":
            tokens.append(("digit", c))
            i += 1
        elif c == ".":
            tokens.append(("point",))
            i += 1
        elif c == ",":
            tokens.append(("comma",))
            i += 1
        elif c == "%":
            tokens.append(("pct",))
            i += 1
        elif c in "Ee" and i + 1 < n and text[i + 1] in "+-":
            tokens.append(("exp", c, text[i + 1]))
            i += 2
        elif text[i:i + 7].lower() == "general":
            tokens.append(("general",))
            i += 7
        elif text[i:i + 5].lower() == "am/pm":
            tokens.append(("ampm", "AM" if text[i] == "A" else "am", "PM" if text[i] == "A" else "pm"))
            i += 5
        elif text[i:i + 3].lower() == "a/p":
            tokens.append(("ampm", "A" if text[i] == "A" else "a", "P" if text[i] == "A" else "p"))
            i += 3
        elif c.lower() in "ymdhs":
            j = i
            while j < n and text[j].lower() == c.lower():
                j += 1
            tokens.append(("date", c.lower(), j - i))
            i = j
        else:
            lit(c)
            i += 1

    # [$-F800] / [$-F400]: the system long date and time, which in en-US are these codes.
    for t in tokens:
        if t[0] == "system":
            inner = _tokenize(t[1], palette)
            return _Section(inner.tokens, color, condition)
    return _Section(tokens, color, condition)


@lru_cache(maxsize=2048)
def _parse(code: str, palette: tuple) -> tuple:
    return tuple(_tokenize(part, palette) for part in _split_sections(code))


# ---- numbers ---------------------------------------------------------------------------

def _decimal(x) -> Decimal:
    """The value as Excel holds it: the shortest decimal of the float, at 15 significant
    digits, rounded half away from zero (never Python's round, which rounds half to even
    on the binary value: 2.675 is 2.67499999... there)."""
    d = Decimal(repr(float(x))) if not isinstance(x, int) else Decimal(x)
    if d == 0:
        return Decimal(0)
    with localcontext(_DECIMAL):
        return d.quantize(Decimal(1).scaleb(d.adjusted() - _SIG_DIGITS + 1), ROUND_HALF_UP)


def _plain(d: Decimal) -> str:
    """A Decimal in positional notation without trailing zeros."""
    if d == 0:
        return "0"
    with localcontext(_DECIMAL):
        text = format(d.normalize(), "f")
    return text


def general_text(value) -> str:
    """Excel's General for a number, at the oracle's thresholds: integers below 2**53 in full,
    otherwise 15 significant digits, scientific from 2**53 up, from 1e-10 down, and between
    1e-5 and 1e-9 when the positional form needs more than 16 decimals."""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if not isinstance(value, Real):
        return str(value)
    x = float(value)
    if math.isnan(x) or math.isinf(x):
        return "#NUM!"
    if x == 0:
        return "0"
    if x == int(x) and abs(x) < 2 ** 53:
        return str(int(x))
    d = _decimal(x)
    exponent = d.adjusted()
    scientific = abs(x) >= 2 ** 53 or exponent <= -10
    if not scientific and exponent <= -5:
        decimals = -d.normalize().as_tuple().exponent
        scientific = decimals > 16
    if not scientific:
        return _plain(d)
    with localcontext(_DECIMAL):
        mantissa = _plain(d.scaleb(-exponent))
    sign = "-" if exponent < 0 else "+"
    return f"{mantissa}E{sign}{abs(exponent):02d}"


def _group(digits: str) -> str:
    lead = len(digits) - len(digits.lstrip(" "))
    body = digits[lead:]
    parts = []
    while len(body) > 3:
        parts.insert(0, body[-3:])
        body = body[:-3]
    if body:
        parts.insert(0, body)
    return " " * lead + ",".join(parts)


def _fill_integer(tokens: list, digits: str, grouping: bool) -> str:
    """Place the integer digits into the integer placeholders, right to left; the leftmost
    placeholder takes every digit that is left. Literals stay where they are written."""
    slots = [k for k, t in enumerate(tokens) if t[0] == "digit"]
    out = [""] * len(tokens)
    remaining = digits
    for pos, k in enumerate(reversed(slots)):
        kind = tokens[k][1]
        leftmost = pos == len(slots) - 1
        if remaining:
            if leftmost:
                out[k], remaining = remaining, ""
            else:
                out[k], remaining = remaining[-1], remaining[:-1]
        else:
            out[k] = {"0": "0", "?": " ", "#": ""}[kind]
    for k, t in enumerate(tokens):
        if t[0] == "lit":
            out[k] = t[1]
        elif t[0] == "pct":
            out[k] = "%"
        elif t[0] == "comma" and t[1:] == ("literal",):
            out[k] = ","
    if not slots:
        return "".join(out) + remaining
    if not grouping:
        return "".join(out)
    # Grouping counts the digits shown, padding zeros included ("000,000" gives "012,345").
    first = slots[0]
    number = "".join(out[k] for k in slots)
    before = "".join(out[k] for k in range(first))
    after = "".join(out[k] for k in range(first, len(tokens)) if tokens[k][0] != "digit")
    return before + _group(number) + after


def _fill_fraction(tokens: list, digits: str) -> tuple[str, bool]:
    """Place the fraction digits left to right; trailing zeros of "#" placeholders drop and
    those of "?" become spaces. Returns the text and whether any placeholder printed."""
    slots = [k for k, t in enumerate(tokens) if t[0] == "digit"]
    out = [""] * len(tokens)
    for k, digit in zip(slots, digits):
        out[k] = digit
    for k in reversed(slots):
        kind = tokens[k][1]
        if out[k] != "0" or kind == "0":
            break
        out[k] = "" if kind == "#" else " "
    for k, t in enumerate(tokens):
        if t[0] == "lit":
            out[k] = t[1]
        elif t[0] == "pct":
            out[k] = "%"
    printed = any(out[k] for k in slots)
    return "".join(out), printed


def _layout(tokens: tuple) -> dict:
    """Split a number section into integer tokens, fraction tokens and the exponent."""
    exp_at = next((k for k, t in enumerate(tokens) if t[0] == "exp"), None)
    mantissa = list(tokens[:exp_at] if exp_at is not None else tokens)
    point = next((k for k, t in enumerate(mantissa) if t[0] == "point"), None)
    integer = mantissa[:point] if point is not None else mantissa
    fraction = mantissa[point + 1:] if point is not None else []
    # A second "." is a literal.
    fraction = [("lit", ".") if t[0] == "point" else t for t in fraction]
    digit_positions = [k for k, t in enumerate(mantissa) if t[0] == "digit"]
    last_digit = digit_positions[-1] if digit_positions else -1
    scale = 0
    marked_int = []
    int_digits = [k for k, t in enumerate(integer) if t[0] == "digit"]
    grouping = False
    for k, t in enumerate(integer):
        if t[0] == "comma":
            if k > last_digit:
                scale += 1
                marked_int.append(("comma", "scale"))
            elif int_digits and int_digits[0] < k < int_digits[-1]:
                grouping = True
                marked_int.append(("comma", "group"))
            elif int_digits and k > int_digits[-1]:
                # Commas after the last integer digit but before a fraction digit.
                marked_int.append(("comma", "drop"))
            else:
                marked_int.append(("comma", "literal"))
        else:
            marked_int.append(t)
    offset = (point + 1) if point is not None else len(mantissa)
    marked_frac = []
    for k, t in enumerate(fraction):
        if t[0] == "comma":
            if k + offset > last_digit:
                scale += 1
            marked_frac.append(("comma", "drop"))
        else:
            marked_frac.append(t)
    layout = {"integer": marked_int, "fraction": marked_frac, "point": point is not None,
              "grouping": grouping, "scale": scale,
              "percent": sum(1 for t in tokens if t[0] == "pct"), "exp": None}
    if exp_at is not None:
        rest = tokens[exp_at + 1:]
        exp_digits = []
        k = 0
        while k < len(rest) and rest[k][0] == "digit":
            exp_digits.append(rest[k][1])
            k += 1
        trailing = [t for t in rest[k:]]
        layout["exp"] = {"letter": tokens[exp_at][1], "sign": tokens[exp_at][2],
                         "digits": exp_digits, "trailing": trailing}
    return layout


def _is_fraction(section: _Section) -> bool:
    """A "/" written between digit placeholders: a fraction format (``# ?/?``)."""
    digits = [k for k, t in enumerate(section.tokens) if t[0] == "digit"]
    return any(t[0] == "lit" and "/" in t[1] and digits and digits[0] < k < digits[-1]
               for k, t in enumerate(section.tokens))


def _render_number(section: _Section, x, negative: bool) -> str:
    layout = _layout(section.tokens)
    n_frac = sum(1 for t in layout["fraction"] if t[0] == "digit")
    with localcontext(_DECIMAL):
        d = _decimal(x)
        d = d * (Decimal(100) ** layout["percent"]) / (Decimal(1000) ** layout["scale"])
        exp_text = ""
        if layout["exp"] is not None:
            n_int = max(1, sum(1 for t in layout["integer"] if t[0] == "digit"))
            exponent = 0
            if d != 0:
                exponent = (d.adjusted() // n_int) * n_int
            mantissa = (d.scaleb(-exponent)).quantize(Decimal(1).scaleb(-n_frac), ROUND_HALF_UP)
            if d != 0 and mantissa.adjusted() >= n_int:
                exponent += n_int
                mantissa = (d.scaleb(-exponent)).quantize(Decimal(1).scaleb(-n_frac),
                                                          ROUND_HALF_UP)
            d = mantissa
            spec = layout["exp"]
            sign = "-" if exponent < 0 else ("+" if spec["sign"] == "+" else "")
            width = sum(1 for c in spec["digits"] if c in "0?")
            body = str(abs(exponent))
            if len(body) < width:
                pad = "".join("0" if c == "0" else " " for c in spec["digits"][:width - len(body)])
                body = pad + body
            trailing = "".join(t[1] if t[0] == "lit" else ("%" if t[0] == "pct" else "")
                               for t in spec["trailing"])
            exp_text = spec["letter"] + sign + body + trailing
        else:
            d = d.quantize(Decimal(1).scaleb(-n_frac), ROUND_HALF_UP)
        text = format(d, "f")
    int_part, _, frac_part = text.partition(".")
    frac_part = (frac_part + "0" * n_frac)[:n_frac]
    int_digits = "" if int_part.strip("0") == "" else int_part.lstrip("0")
    if layout["exp"] is not None and not int_digits:
        # A scientific mantissa always shows its integer digit: 0 under #.##E+0 is 0E+0.
        int_digits = "0"
    integer = _fill_integer(layout["integer"], int_digits, layout["grouping"])
    fraction, printed = _fill_fraction(layout["fraction"], frac_part)
    has_frac_slots = n_frac > 0
    point = "." if layout["point"] and (printed or not has_frac_slots) else ""
    out = integer + point + fraction + exp_text
    # No minus for what rounds to zero: -0.04 under "0.0" is "0.0".
    if negative and d != 0:
        out = "-" + out
    return out


# ---- dates and times -------------------------------------------------------------------

def _to_serial(value, date1904: bool):
    """A date, time, datetime or timedelta as Excel's serial number, or None for others."""
    if isinstance(value, _dt.timedelta):
        return value.total_seconds() / 86400
    if isinstance(value, _dt.time):
        return (value.hour * 3600 + value.minute * 60 + value.second
                + value.microsecond / 1e6) / 86400
    if isinstance(value, _dt.datetime):
        moment = value.replace(tzinfo=None)
    elif isinstance(value, _dt.date):
        moment = _dt.datetime(value.year, value.month, value.day)
    else:
        return None
    if date1904:
        delta = moment - _dt.datetime(1904, 1, 1)
        return delta.days + delta.seconds / 86400 + delta.microseconds / 8.64e10
    delta = moment - _dt.datetime(1899, 12, 30)
    days = delta.days
    # Excel counts a 1900-02-29 that never was: every day before 1900-03-01 is one lower.
    if 0 < days <= 60:
        days -= 1
    return days + delta.seconds / 86400 + delta.microseconds / 8.64e10


def _civil(day: int, date1904: bool) -> Optional[tuple[int, int, int, int]]:
    """(year, month, day, weekday with 0 = Sunday) of a serial day, or None past 9999."""
    if date1904:
        try:
            moment = _dt.date(1904, 1, 1) + _dt.timedelta(days=day)
        except OverflowError:
            return None
        return moment.year, moment.month, moment.day, (moment.weekday() + 1) % 7
    if day > _MAX_SERIAL_1900:
        return None
    weekday = (day + 6) % 7
    if day == 0:
        return 1900, 1, 0, weekday
    if day == 60:
        return 1900, 2, 29, weekday
    base = _dt.date(1899, 12, 31) if day < 60 else _dt.date(1899, 12, 30)
    moment = base + _dt.timedelta(days=day)
    return moment.year, moment.month, moment.day, weekday


def _minute_positions(tokens: tuple) -> set:
    """Which m/mm runs are minutes: right after an hour or right before a second."""
    dated = [k for k, t in enumerate(tokens)
             if t[0] in ("date", "elapsed", "frac")]
    minutes = set()
    for idx, k in enumerate(dated):
        t = tokens[k]
        if t[0] != "date" or t[1] != "m" or t[2] > 2:
            continue
        prev = tokens[dated[idx - 1]] if idx > 0 else None
        nxt = tokens[dated[idx + 1]] if idx + 1 < len(dated) else None
        if prev is not None and prev[1] == "h":
            minutes.add(k)
        elif nxt is not None and nxt[1] == "s":
            minutes.add(k)
    return minutes


def _date_tokens(tokens: tuple) -> tuple:
    """In a date section ".0", ".00" and ".000" are fractions of a second; other digits and
    separators are text."""
    out = []
    k = 0
    while k < len(tokens):
        t = tokens[k]
        if t[0] == "point":
            j = k + 1
            while j < len(tokens) and tokens[j] == ("digit", "0"):
                j += 1
            if j > k + 1:
                out.append(("frac", min(j - k - 1, 3)))
                k = j
                continue
            out.append(("lit", "."))
        elif t[0] == "digit":
            out.append(("lit", t[1]))
        elif t[0] == "comma":
            out.append(("lit", ","))
        elif t[0] == "pct":
            out.append(("lit", "%"))
        elif t[0] == "exp":
            out.append(("lit", t[1] + t[2]))
        elif t[0] in ("text", "general"):
            pass
        else:
            out.append(t)
        k += 1
    return tuple(out)


def _render_date(section: _Section, serial: float, date1904: bool) -> str:
    tokens = _date_tokens(section.tokens)
    if serial < 0:
        # Excel shows a negative date or time as hashes, except a pure time in the 1904
        # system, which keeps its minus.
        minutes_at = _minute_positions(tokens)
        has_date = any(t[0] == "date" and (t[1] in "yd" or (t[1] == "m" and k not in minutes_at))
                       for k, t in enumerate(tokens))
        if date1904 and not has_date:
            return "-" + _render_date(section, -serial, date1904)
        return _HASHES
    # Rounded to the microsecond, which absorbs the float's error (1/24 of a day is
    # 3599.9999999999995 s), then a clock time truncates every unit it shows: 0.50069444
    # under h:mm:ss is 12:00:59. An elapsed time is rounded to the whole second first:
    # 4.64677 under [ss] is 401481 and 0.041666 under [h]:mm is 1:00, while 2.75066 under
    # [h]:mm is 66:00 (all measured with LibreOffice).
    minutes_at = _minute_positions(tokens)
    with localcontext(_DECIMAL):
        total_us = int((Decimal(repr(float(serial))) * _US_PER_DAY).quantize(Decimal(1),
                                                                            ROUND_HALF_UP))
        if any(t[0] == "elapsed" for t in tokens) and not any(t[0] == "frac" for t in tokens):
            step = _UNIT_US["s"]
            total_us = int((Decimal(total_us) / step).quantize(Decimal(1), ROUND_HALF_UP)) * step
    day, us_of_day = divmod(total_us, _US_PER_DAY)
    civil = _civil(day, date1904)
    if civil is None:
        return _HASHES
    year, month, mday, weekday = civil
    hour, rest = divmod(us_of_day, 3_600_000_000)
    minute, rest = divmod(rest, 60_000_000)
    second, micros = divmod(rest, 1_000_000)
    twelve = any(t[0] == "ampm" for t in tokens)
    out = []
    for k, t in enumerate(tokens):
        kind = t[0]
        if kind == "lit":
            out.append(t[1])
        elif kind == "ampm":
            out.append(t[1] if hour < 12 else t[2])
        elif kind == "elapsed":
            unit, width = t[1], t[2]
            amount = total_us // _UNIT_US[unit]
            out.append(str(amount).zfill(width))
        elif kind == "frac":
            digits = t[1]
            shown = int((Decimal(micros) / (10 ** (6 - digits))).quantize(Decimal(1),
                                                                          ROUND_HALF_UP))
            # Never carry into the second the text already shows.
            shown = min(shown, 10 ** digits - 1)
            out.append("." + str(shown).zfill(digits))
        elif kind == "date":
            letter, width = t[1], t[2]
            if letter == "y":
                out.append(str(year % 100).zfill(2) if width <= 2 else str(year).zfill(4))
            elif letter == "m" and k in minutes_at:
                out.append(str(minute).zfill(width))
            elif letter == "m":
                if width == 1:
                    out.append(str(month))
                elif width == 2:
                    out.append(str(month).zfill(2))
                elif width == 3:
                    out.append(_MONTHS[month - 1][:3])
                elif width == 4:
                    out.append(_MONTHS[month - 1])
                else:
                    out.append(_MONTHS[month - 1][0])
            elif letter == "d":
                if width <= 2:
                    out.append(str(mday).zfill(width))
                elif width == 3:
                    out.append(_DAYS[weekday][:3])
                else:
                    out.append(_DAYS[weekday])
            elif letter == "h":
                shown_hour = (hour % 12 or 12) if twelve else hour
                out.append(str(shown_hour).zfill(min(width, 2)))
            elif letter == "s":
                out.append(str(second).zfill(min(width, 2)))
    return "".join(out)


# ---- sections --------------------------------------------------------------------------

def _matches(condition, x: float) -> bool:
    op, bound = condition
    return {"<": x < bound, ">": x > bound, "=": x == bound, "<=": x <= bound,
            ">=": x >= bound, "<>": x != bound}[op]


def _choose(sections: tuple, x: float) -> tuple[Optional[_Section], bool]:
    """The section for a number and whether it prints the minus sign itself."""
    numeric = sections[:3]
    if any(s.condition for s in numeric[:2]):
        # A section chosen by its own condition prints the sign. Past a condition on the
        # first section alone, the second takes the negative numbers and the third the rest
        # (an absent one is General); neither prints the minus (measured with LibreOffice).
        first = numeric[0]
        if first.condition is None or _matches(first.condition, x):
            return first, x < 0
        if len(numeric) == 1:
            return None, False
        second = numeric[1]
        if second.condition is not None:
            if _matches(second.condition, x):
                return second, x < 0
            return (numeric[2], x < 0) if len(numeric) > 2 else (None, x < 0)
        if len(numeric) == 2 or x < 0:
            return second, False
        return numeric[2], False
    if len(numeric) == 1:
        return numeric[0], x < 0
    if x > 0 or (x == 0 and len(numeric) == 2):
        return numeric[0], False
    if x < 0:
        return numeric[1], False
    return numeric[2], False


def _render_text_section(section: _Section, text: str) -> str:
    out = []
    for t in section.tokens:
        if t[0] == "text":
            out.append(text)
        elif t[0] == "lit":
            out.append(t[1])
    return "".join(out)


def _format(value, code, date1904: bool, palette: tuple) -> tuple[str, str]:
    if value is None:
        return "", ""
    if isinstance(value, bool):
        return ("TRUE" if value else "FALSE"), ""
    if not code or code.strip().lower() == "general":
        if isinstance(value, str):
            return value, ""
        serial = _to_serial(value, date1904)
        return general_text(serial if serial is not None else value), ""
    if len(code) > MAX_FORMAT_LEN:
        raise _Unreadable("longer than Excel allows")
    if code == "mm-dd-yy":
        # Built-in id 14, the locale's short date, which openpyxl names by this code.
        code = "m/d/yyyy"
    sections = _parse(code, palette)
    if isinstance(value, str):
        if len(sections) >= 4:
            chosen = sections[3]
        elif len(sections) == 1 and sections[0].kind == "text":
            chosen = sections[0]
        else:
            return value, ""
        return _render_text_section(chosen, value), chosen.color
    serial = _to_serial(value, date1904)
    if serial is not None:
        x = serial
    elif isinstance(value, Real):
        x = float(value)
    else:
        return str(value), ""
    if math.isnan(x) or math.isinf(x):
        return "#NUM!", ""
    section, signed = _choose(sections, x)
    if section is None:
        return general_text(x if signed else abs(x)), ""
    if section.kind == "date":
        return _render_date(section, x, date1904), section.color
    magnitude = abs(x)
    if section.kind == "number":
        if _is_fraction(section):
            return general_text(x), section.color
        return _render_number(section, magnitude, signed and x < 0), section.color
    if section.kind == "general":
        general = general_text(magnitude)
        if signed and x < 0:
            general = "-" + general
        out = []
        for t in section.tokens:
            if t[0] == "general":
                out.append(general)
            elif t[0] == "lit":
                out.append(t[1])
        return "".join(out), section.color
    if section.kind == "text":
        # A number under a text-only section shows as General.
        return general_text(x), section.color
    return "".join(t[1] for t in section.tokens if t[0] == "lit"), section.color


def format_value(value, number_format, *, date1904: bool = False,
                 palette: Optional[Sequence[str]] = None) -> tuple[str, str]:
    """``(text, color)``: what Excel shows for ``value`` under ``number_format``, and the
    ``#RRGGBB`` of the section's colour or ``""``. ``palette`` is the workbook's indexed
    palette for ``[ColorN]`` (`DEFAULT_PALETTE` when None). Never raises."""
    pal = tuple(palette) if palette else DEFAULT_PALETTE
    code = number_format if isinstance(number_format, str) else ""
    try:
        text, color = _format(value, code, date1904, pal)
        if len(text) > len(code) + _DISPLAY_SLACK + (len(value) if isinstance(value, str) else 0):
            raise _Unreadable("display too long")
        return text, color
    except Exception:
        pass
    try:
        if isinstance(value, str):
            return value, ""
        serial = _to_serial(value, date1904)
        return general_text(serial if serial is not None else value), ""
    except Exception:
        pass
    try:
        return str(value), ""
    except Exception:
        return "", ""


# ---- colours ---------------------------------------------------------------------------

# Excel's theme colour index order: note lt1 and dk1 swapped against the XML's dk1, lt1.
_THEME_ORDER = ("lt1", "dk1", "lt2", "dk2", "accent1", "accent2", "accent3", "accent4",
                "accent5", "accent6", "hlink", "folHlink")
# The Office theme, for a workbook without a theme part.
DEFAULT_THEME = ("#FFFFFF", "#000000", "#E7E6E6", "#44546A", "#4472C4", "#ED7D31",
                 "#A5A5A5", "#FFC000", "#5B9BD5", "#70AD47", "#0563C1", "#954F72")
_SYSTEM_COLORS = {"windowtext": "#000000", "window": "#FFFFFF"}
_SCHEME = re.compile(rb"<(?:[A-Za-z_][\w.-]*:)?clrScheme\b.*?</(?:[A-Za-z_][\w.-]*:)?clrScheme>",
                     re.DOTALL)
_HEX6 = re.compile(r"^[0-9A-Fa-f]{6}$")


def theme_colors(theme_xml) -> tuple:
    """The twelve theme colours as ``#RRGGBB`` in Excel's index order, read from the theme
    part's colour scheme with a pattern, not an XML parser: the part is untrusted, and only
    twelve attribute values are wanted. Missing ones are the Office theme's."""
    colors = list(DEFAULT_THEME)
    if not theme_xml:
        return tuple(colors)
    data = theme_xml.encode("utf-8", "replace") if isinstance(theme_xml, str) else bytes(theme_xml)
    scheme = _SCHEME.search(data)
    if not scheme:
        return tuple(colors)
    block = scheme.group(0).decode("utf-8", "replace")
    for index, name in enumerate(_THEME_ORDER):
        slot = re.search(r"<(?:[A-Za-z_][\w.-]*:)?" + name + r"\b[^>]*>(.*?)</(?:[A-Za-z_][\w.-]*:)?"
                         + name + r">", block, re.DOTALL)
        if not slot:
            continue
        inner = slot.group(1)
        srgb = re.search(r"<(?:[A-Za-z_][\w.-]*:)?srgbClr\b[^>]*\bval=\"([^\"]*)\"", inner)
        if srgb and _HEX6.match(srgb.group(1)):
            colors[index] = "#" + srgb.group(1).upper()
            continue
        system = re.search(r"<(?:[A-Za-z_][\w.-]*:)?sysClr\b([^>]*)>", inner)
        if system:
            last = re.search(r"\blastClr=\"([^\"]*)\"", system.group(1))
            val = re.search(r"\bval=\"([^\"]*)\"", system.group(1))
            if last and _HEX6.match(last.group(1)):
                colors[index] = "#" + last.group(1).upper()
            elif val and val.group(1).lower() in _SYSTEM_COLORS:
                colors[index] = _SYSTEM_COLORS[val.group(1).lower()]
    return tuple(colors)


def _apply_tint(hex_color: str, tint: float) -> str:
    if not tint:
        return hex_color
    r, g, b = (int(hex_color[k:k + 2], 16) / 255 for k in (1, 3, 5))
    h, lum, s = colorsys.rgb_to_hls(r, g, b)
    tint = max(-1.0, min(1.0, float(tint)))
    lum = lum * (1 + tint) if tint < 0 else lum * (1 - tint) + tint
    r, g, b = colorsys.hls_to_rgb(h, max(0.0, min(1.0, lum)), s)

    def channel(v):
        return int((Decimal(repr(v)) * 255).quantize(Decimal(1), ROUND_HALF_UP))
    return "#{:02X}{:02X}{:02X}".format(channel(r), channel(g), channel(b))


def _argb_to_hex(value) -> str:
    if not isinstance(value, str):
        return ""
    value = value.strip().lstrip("#")
    if len(value) == 8:
        value = value[2:]
    return "#" + value.upper() if _HEX6.match(value) else ""


def resolve_color(kind: str, value, tint: float = 0.0, *, theme: Sequence[str] = DEFAULT_THEME,
                  palette: Optional[Sequence[str]] = None) -> str:
    """``#RRGGBB`` of a stored colour, or ``""`` for none. ``kind`` is openpyxl's colour type:
    ``rgb`` (an ARGB string), ``theme`` (an index into ``theme``, with ``tint``),
    ``indexed`` (into ``palette``; 64 is the system foreground, black, and 65 the
    background, white) or ``auto`` (``""``, the reader's default)."""
    try:
        if kind == "rgb":
            base = _argb_to_hex(value)
        elif kind == "theme":
            index = int(value)
            base = theme[index] if 0 <= index < len(theme) else ""
        elif kind == "indexed":
            index = int(value)
            pal = palette or DEFAULT_PALETTE
            if index == 64:
                base = "#000000"
            elif index == 65:
                base = "#FFFFFF"
            elif 0 <= index < len(pal):
                base = _argb_to_hex(pal[index])
            else:
                base = ""
        else:
            base = ""
        if base and tint:
            base = _apply_tint(base, float(tint))
        return base
    except Exception:
        return ""
