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

Numbers and dates are shown in a locale, because "1,798.25" read in German is 1.798. A
locale tag in the code wins for that code (``[$-407]``, ``[$€-407]``, ``[$-de-DE]``; the high
bits of a Windows locale id, a calendar or a numeral system, are not rendered). An untagged
code, and the locale-dependent built-in formats 14 to 22, which carry no code in the file
(`builtin_format`), render in the ``locale`` the caller passes; en when it passes none. The
seven locales are VAF's interface languages, `LOCALES`, each with its separators, month and
day names, AM/PM words, date separator (an unquoted ``/`` in a date) and built-in codes. A
tag naming any other locale (de-CH, sv-SE) is never guessed: the caller's locale renders it
and the tag is reported (``unknown_locales``). A currency tag ([$€-407]) and a language tag
([$-de-DE]) set the locale here although LibreOffice ignores both.

The rules were measured against LibreOffice headless with "save cell contents as shown",
LANG set to each locale; the pinned tables are tests/test_excel_numfmt.py. Where the built
behaviour is not LibreOffice's, the test pins it apart with its reason. Those rows follow
Excel's documented behaviour and were not measured against Excel, which is not available
here:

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

Korean month names are LibreOffice's: it shows "March" in ko-KR.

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
- a calendar or numeral system named in a locale id is not rendered (Gregorian years,
  Latin digits); the Buddhist year is written as ``bbbb``, as in the Thai long date;
- an unknown locale tag renders in the caller's locale (and is reported).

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
from typing import NamedTuple, Optional, Sequence
from xml.parsers import expat

__all__ = ["DEFAULT_LOCALE", "DEFAULT_PALETTE", "DEFAULT_THEME", "LOCALES", "MAX_FORMAT_LEN",
           "THEME_MAX_BYTES", "builtin_format", "format_value", "general_text",
           "resolve_color", "resolve_locale", "theme_colors"]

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



class _Locale(NamedTuple):
    """What a locale changes in the display: the separators, the names, the AM/PM words and
    the codes of the locale-dependent built-in formats (ids 14 to 22) and of the system
    long date and time ([$-F800], [$-F400])."""
    decimal: str
    group: str
    date_sep: str
    months: tuple
    months_short: tuple
    days: tuple
    days_short: tuple
    ampm: tuple
    builtins: dict
    long_date: str
    time: str


def _builtins(short_date, day_month_year, day_month, month_year, time="h:mm",
              seconds="h:mm:ss"):
    return {14: short_date, 15: day_month_year, 16: day_month, 17: month_year,
            18: "h:mm AM/PM", 19: "h:mm:ss AM/PM", 20: time, 21: seconds,
            22: short_date + " " + time}


# The seven languages of VAF's interface, as LibreOffice renders them in each locale
# (measured: LANG=de_DE.UTF-8 and so on, "save cell contents as shown"). The names are
# LibreOffice's, Korean month names included (it shows "March" in ko-KR).
_LOCALES = {
    "en": _Locale(
        ".", ",", "/",
        ("January", "February", "March", "April", "May", "June", "July", "August",
         "September", "October", "November", "December"),
        ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"),
        ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"),
        ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"),
        ("AM", "PM"),
        _builtins("m/d/yyyy", "d-mmm-yy", "d-mmm", "mmm-yy"),
        "dddd, mmmm d, yyyy", "hh:mm:ss AM/PM"),
    "de": _Locale(
        ",", ".", ".",
        ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September",
         "Oktober", "November", "Dezember"),
        ("Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez"),
        ("Sonntag", "Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag"),
        ("So", "Mo", "Di", "Mi", "Do", "Fr", "Sa"),
        ("vorm.", "nachm."),
        _builtins("dd.mm.yyyy", "dd. mmm yy", "dd. mmm", "mmm yy", "hh:mm", "hh:mm:ss"),
        "dddd, d. mmmm yyyy", "hh:mm:ss"),
    "ja": _Locale(
        ".", ",", "/",
        ("一月", "二月", "三月", "四月", "五月", "六月", "七月", "八月", "九月", "十月",
         "十一月", "十二月"),
        tuple(f"{m}月" for m in range(1, 13)),
        ("日曜日", "月曜日", "火曜日", "水曜日", "木曜日", "金曜日", "土曜日"),
        ("日", "月", "火", "水", "木", "金", "土"),
        ("午前", "午後"),
        _builtins("yyyy/mm/dd", "dd-mmm-yy", "dd-mmm", "mmm-yy"),
        'yyyy"年"mm"月"dd"日（"dddd"）"', "hh:mm:ss"),
    "ko": _Locale(
        ".", ",", "/",
        ("January", "February", "March", "April", "May", "June", "July", "August",
         "September", "October", "November", "December"),
        ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"),
        ("일요일", "월요일", "화요일", "수요일", "목요일", "금요일", "토요일"),
        ("일", "월", "화", "수", "목", "금", "토"),
        ("오전", "오후"),
        _builtins("yyyy-mm-dd", "dd-mmm-yy", "dd-mmm", "mmm-yy"),
        'yyyy"년" m"월" d"일" dddd', 'h"시" m"분" s"초"'),
    "th": _Locale(
        ".", ",", "/",
        ("มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน", "กรกฎาคม",
         "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม"),
        ("ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.",
         "พ.ย.", "ธ.ค."),
        ("อาทิตย์", "จันทร์", "อังคาร", "พุธ", "พฤหัสบดี", "ศุกร์", "เสาร์"),
        ("อา.", "จ.", "อ.", "พ.", "พฤ.", "ศ.", "ส."),
        ("AM", "PM"),
        _builtins("d/m/yyyy", "d-mmm-yy", "d-mmm", "mmm-yy"),
        'วันddddที่ d mmmm "พ.ศ." bbbb', "hh:mm:ss"),
    "tr": _Locale(
        ",", ".", ".",
        ("Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül",
         "Ekim", "Kasım", "Aralık"),
        ("Oca", "Şub", "Mar", "Nis", "May", "Haz", "Tem", "Ağu", "Eyl", "Eki", "Kas", "Ara"),
        ("Pazar", "Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi"),
        ("Paz", "Pzt", "Sal", "Çar", "Per", "Cum", "Cmt"),
        ("AM", "PM"),
        _builtins("dd.mm.yyyy", "dd.mmm.yy", "dd.mmm", "mmm.yy", "hh:mm", "hh:mm:ss"),
        "dddd d.mmmm.yyyy", "hh:mm:ss"),
    "zh": _Locale(
        ".", ",", "/",
        ("一月", "二月", "三月", "四月", "五月", "六月", "七月", "八月", "九月", "十月",
         "十一月", "十二月"),
        tuple(f"{m}月" for m in range(1, 13)),
        ("星期日", "星期一", "星期二", "星期三", "星期四", "星期五", "星期六"),
        ("日", "一", "二", "三", "四", "五", "六"),
        ("上午", "下午"),
        _builtins("yyyy-m-d", "d-mmm-yy", "d-mmm", "mmm-yy"),
        'yyyy"年"m"月"d"日\u3000"dddd', "hh:mm:ss"),
}
LOCALES = tuple(sorted(_LOCALES))
DEFAULT_LOCALE = "en"
# The Windows locale ids of a format tag ([$-407]) and the language tags ([$-de-DE]) that
# render as one of the locales above: the low 16 bits of the id; the high bits pick a
# calendar or a numeral system, which are not rendered. Any other tag is reported as unknown
# and the caller's locale is used.
_LCIDS = {0x0407: "de", 0x0409: "en", 0x0809: "en", 0x0411: "ja", 0x0412: "ko",
          0x041E: "th", 0x041F: "tr", 0x0804: "zh", 0x0404: "zh"}
_LANGUAGE_TAGS = {"de": "de", "de-de": "de", "en": "en", "en-us": "en", "en-gb": "en",
                  "ja": "ja", "ja-jp": "ja", "ko": "ko", "ko-kr": "ko", "th": "th",
                  "th-th": "th", "tr": "tr", "tr-tr": "tr", "zh": "zh", "zh-cn": "zh",
                  "zh-tw": "zh", "zh-hans": "zh", "zh-hant": "zh"}
_HEX_LCID = re.compile(r"^[0-9A-Fa-f]{1,8}$")


def resolve_locale(name) -> tuple[str, bool]:
    """``(locale, known)`` for a caller's locale ("de", "de-DE", "de_DE"): one of `LOCALES`
    with ``known`` True for a covered tag. A regional variant that is not covered ("de-CH",
    whose grouping is 1'798.25) renders in its language with ``known`` False, anything else
    in `DEFAULT_LOCALE` with ``known`` False, so the caller can say so."""
    if not name or not isinstance(name, str):
        return DEFAULT_LOCALE, not name
    key = name.strip().replace("_", "-").lower()
    if key in _LANGUAGE_TAGS:
        return _LANGUAGE_TAGS[key], True
    base = key.split("-")[0]
    if base in _LOCALES:
        return base, False
    return DEFAULT_LOCALE, False


def _tag_locale(tag: str) -> Optional[str]:
    """The locale a format tag names, or None when it names none of `LOCALES`."""
    tag = tag.strip()
    if tag.lower() in _LANGUAGE_TAGS:
        return _LANGUAGE_TAGS[tag.lower()]
    if _HEX_LCID.match(tag):
        return _LCIDS.get(int(tag, 16) & 0xFFFF)
    return None


_SYSTEM_TAGS = {"F800": "long", "X-SYSDATE": "long", "F400": "time", "X-SYSTIME": "time"}


@lru_cache(maxsize=2048)
def _code_tag(code: str) -> Optional[str]:
    """The first locale tag of a format code, without the system date and time tags. Only
    a bracket the code itself opens counts: one inside quotes or behind an escape is text."""
    i, n = 0, len(code)
    while i < n:
        c = code[i]
        if c == '"':
            end = code.find('"', i + 1)
            i = n if end < 0 else end + 1
            continue
        if c in "\\_*":
            i += 2
            continue
        if c == "[":
            end = code.find("]", i + 1)
            if end < 0:
                return None
            inner = code[i + 1:end]
            i = end + 1
            if inner.startswith("$") and "-" in inner:
                tag = inner.partition("-")[2].strip()
                upper = tag.upper()
                if upper in _SYSTEM_TAGS or (_HEX_LCID.match(tag)
                                             and upper.endswith(("F800", "F400"))):
                    continue
                return tag
            continue
        i += 1
    return None


def builtin_format(num_fmt_id, locale: str = DEFAULT_LOCALE) -> Optional[str]:
    """The code a locale shows for a locale-dependent built-in format (ids 14 to 22), or
    None for any other id: these ids carry no code in the file, the reader's locale decides
    (14 is m/d/yyyy in en, dd.mm.yyyy in de, yyyy/mm/dd in ja)."""
    try:
        return _LOCALES[resolve_locale(locale)[0]].builtins.get(int(num_fmt_id))
    except (TypeError, ValueError):
        return None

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


def _tokenize(text: str, palette: Sequence[str], loc: _Locale) -> _Section:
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
                # [$€-407]: a currency text shown as written, then a locale tag, which
                # `_code_tag` reads for the whole code. The system long date and time
                # stand for the locale's own codes.
                symbol, _, tag = inner[1:].partition("-")
                if symbol:
                    lit(symbol)
                tag = tag.strip().upper()
                system = _SYSTEM_TAGS.get(tag) or (
                    {"F800": "long", "F400": "time"}.get(tag[-4:]) if _HEX_LCID.match(tag)
                    else None)
                if system:
                    tokens.append(("system", loc.long_date if system == "long" else loc.time))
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
        elif c.lower() == "b" and text[i:i + 2].lower() == "bb":
            # The Buddhist year (bb, bbbb): the Gregorian year plus 543.
            j = i
            while j < n and text[j].lower() == "b":
                j += 1
            tokens.append(("date", "b", j - i))
            i = j
        elif c == "/":
            # Unquoted: the locale's date separator in a date, a fraction bar between digit
            # placeholders, itself anywhere else. Quoted or escaped it is always itself.
            tokens.append(("slash",))
            i += 1
        else:
            lit(c)
            i += 1

    # [$-F800] / [$-F400]: the system long date and time of the locale.
    for t in tokens:
        if t[0] == "system":
            inner = _tokenize(t[1], palette, loc)
            return _Section(inner.tokens, color, condition)
    return _Section(tokens, color, condition)


@lru_cache(maxsize=2048)
def _parse(code: str, palette: tuple, locale: str) -> tuple:
    loc = _LOCALES[locale]
    return tuple(_tokenize(part, palette, loc) for part in _split_sections(code))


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


def general_text(value, *, locale: str = DEFAULT_LOCALE) -> str:
    """Excel's General for a number, at the oracle's thresholds: integers below 2**53 in full,
    otherwise 15 significant digits, scientific from 2**53 up, from 1e-10 down, and between
    1e-5 and 1e-9 when the positional form needs more than 16 decimals. The decimal
    separator is the locale's; General has no grouping."""
    text = _general(value)
    decimal = _LOCALES[resolve_locale(locale)[0]].decimal
    return text.replace(".", decimal) if decimal != "." and isinstance(value, Real) else text


def _general(value) -> str:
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


def _group(digits: str, sep: str) -> str:
    lead = len(digits) - len(digits.lstrip(" "))
    body = digits[lead:]
    parts = []
    while len(body) > 3:
        parts.insert(0, body[-3:])
        body = body[:-3]
    if body:
        parts.insert(0, body)
    return " " * lead + sep.join(parts)


def _fill_integer(tokens: list, digits: str, grouping: bool, sep: str = ",") -> str:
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
    return before + _group(number, sep) + after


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
    """An unquoted "/" between digit placeholders: a fraction format (``# ?/?``). A quoted
    or escaped one (``00"/"00``) is text."""
    digits = [k for k, t in enumerate(section.tokens) if t[0] == "digit"]
    return any(t[0] == "slash" and digits and digits[0] < k < digits[-1]
               for k, t in enumerate(section.tokens))


def _render_number(section: _Section, x, negative: bool, loc: _Locale) -> str:
    tokens = tuple(("lit", "/") if t[0] == "slash" else t for t in section.tokens)
    layout = _layout(tokens)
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
    integer = _fill_integer(layout["integer"], int_digits, layout["grouping"], loc.group)
    fraction, printed = _fill_fraction(layout["fraction"], frac_part)
    has_frac_slots = n_frac > 0
    point = loc.decimal if layout["point"] and (printed or not has_frac_slots) else ""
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
        elif t[0] == "slash":
            out.append(("datesep",))
        else:
            out.append(t)
        k += 1
    return tuple(out)


def _render_date(section: _Section, serial: float, date1904: bool, loc: _Locale) -> str:
    tokens = _date_tokens(section.tokens)
    if serial < 0:
        # Excel shows a negative date or time as hashes, except a pure time in the 1904
        # system, which keeps its minus.
        minutes_at = _minute_positions(tokens)
        has_date = any(t[0] == "date" and (t[1] in "ybd" or (t[1] == "m" and k not in minutes_at))
                       for k, t in enumerate(tokens))
        if date1904 and not has_date:
            return "-" + _render_date(section, -serial, date1904, loc)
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
        elif kind == "datesep":
            out.append(loc.date_sep)
        elif kind == "ampm":
            if len(t[1]) == 1:
                # A/P prints its letter as written.
                out.append(t[1] if hour < 12 else t[2])
            else:
                word = loc.ampm[0] if hour < 12 else loc.ampm[1]
                out.append(word if t[1] == "AM" else word.lower())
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
            out.append(loc.decimal + str(shown).zfill(digits))
        elif kind == "date":
            letter, width = t[1], t[2]
            if letter in "yb":
                shown_year = year + 543 if letter == "b" else year
                out.append(str(shown_year % 100).zfill(2) if width <= 2
                           else str(shown_year).zfill(4))
            elif letter == "m" and k in minutes_at:
                out.append(str(minute).zfill(width))
            elif letter == "m":
                if width == 1:
                    out.append(str(month))
                elif width == 2:
                    out.append(str(month).zfill(2))
                elif width == 3:
                    out.append(loc.months_short[month - 1])
                elif width == 4:
                    out.append(loc.months[month - 1])
                else:
                    out.append(loc.months[month - 1][0])
            elif letter == "d":
                if width <= 2:
                    out.append(str(mday).zfill(width))
                elif width == 3:
                    out.append(loc.days_short[weekday])
                else:
                    out.append(loc.days[weekday])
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
        elif t[0] == "slash":
            out.append("/")
    return "".join(out)


def _format(value, code, date1904: bool, palette: tuple, locale: str,
            unknown: Optional[set]) -> tuple[str, str]:
    if value is None:
        return "", ""
    if isinstance(value, bool):
        return ("TRUE" if value else "FALSE"), ""
    if not code or code.strip().lower() == "general":
        if isinstance(value, str):
            return value, ""
        serial = _to_serial(value, date1904)
        return general_text(serial if serial is not None else value, locale=locale), ""
    if len(code) > MAX_FORMAT_LEN:
        raise _Unreadable("longer than Excel allows")
    if code == "mm-dd-yy":
        # Built-in id 14, the locale's short date, which openpyxl names by this code.
        code = _LOCALES[locale].builtins[14]
    tag = _code_tag(code)
    if tag is not None:
        tagged = _tag_locale(tag)
        if tagged is None:
            if unknown is not None:
                unknown.add(tag)
        else:
            locale = tagged
    loc = _LOCALES[locale]
    sections = _parse(code, palette, locale)
    if isinstance(value, str):
        if len(sections) >= 4:
            chosen = sections[3]
        elif len(sections) == 1 and sections[0].kind == "text":
            chosen = sections[0]
        else:
            return value, ""
        # Projected before it is built: each "@" repeats the whole text.
        copies = sum(1 for t in chosen.tokens if t[0] == "text")
        if copies * len(value) > len(value) + _DISPLAY_SLACK + len(code):
            raise _Unreadable("display too long")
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
        return general_text(x if signed else abs(x), locale=locale), ""
    if section.kind == "date":
        return _render_date(section, x, date1904, loc), section.color
    magnitude = abs(x)
    if section.kind == "number":
        if _is_fraction(section):
            return general_text(x, locale=locale), section.color
        return _render_number(section, magnitude, signed and x < 0, loc), section.color
    if section.kind == "general":
        general = general_text(magnitude, locale=locale)
        if signed and x < 0:
            general = "-" + general
        out = []
        for t in section.tokens:
            if t[0] == "general":
                out.append(general)
            elif t[0] == "lit":
                out.append(t[1])
            elif t[0] == "slash":
                out.append("/")
        return "".join(out), section.color
    if section.kind == "text":
        # A number under a text-only section shows as General.
        return general_text(x, locale=locale), section.color
    return "".join(t[1] if t[0] == "lit" else "/" for t in section.tokens
                   if t[0] in ("lit", "slash")), section.color


def format_value(value, number_format, *, date1904: bool = False,
                 palette: Optional[Sequence[str]] = None, locale: str = DEFAULT_LOCALE,
                 unknown_locales: Optional[set] = None) -> tuple[str, str]:
    """``(text, color)``: what Excel shows for ``value`` under ``number_format``, and the
    ``#RRGGBB`` of the section's colour or ``""``. ``locale`` (one of `LOCALES`, see
    `resolve_locale`) renders an untagged code; a locale tag in the code ([$-407],
    [$€-407], [$-de-DE]) wins for that code, and a tag naming none of `LOCALES` falls back to
    ``locale`` and is added to ``unknown_locales`` when a set is passed. ``palette`` is the
    workbook's indexed palette for ``[ColorN]`` (`DEFAULT_PALETTE` when None). Never
    raises."""
    pal = tuple(palette) if palette else DEFAULT_PALETTE
    code = number_format if isinstance(number_format, str) else ""
    locale = resolve_locale(locale)[0]
    try:
        text, color = _format(value, code, date1904, pal, locale, unknown_locales)
        if len(text) > len(code) + _DISPLAY_SLACK + (len(value) if isinstance(value, str) else 0):
            raise _Unreadable("display too long")
        return text, color
    except Exception:
        pass
    try:
        if isinstance(value, str):
            return value, ""
        serial = _to_serial(value, date1904)
        return general_text(serial if serial is not None else value, locale=locale), ""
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
_HEX6 = re.compile(r"^[0-9A-Fa-f]{6}$")
# A theme part Excel writes is about 7 to 10 KB; past this the Office theme is used.
THEME_MAX_BYTES = 1024 * 1024


class _ThemeRefused(Exception):
    pass


def theme_colors(theme_xml) -> tuple:
    """The twelve theme colours as ``#RRGGBB`` in Excel's index order, read from the first
    colour scheme of the theme part with expat in one pass: no document type is allowed (so
    no entity is ever expanded), and a part over `THEME_MAX_BYTES` or one that does not
    parse keeps the Office theme. Missing colours are the Office theme's."""
    colors = list(DEFAULT_THEME)
    if not theme_xml:
        return tuple(colors)
    data = theme_xml.encode("utf-8", "replace") if isinstance(theme_xml, str) else bytes(theme_xml)
    if len(data) > THEME_MAX_BYTES:
        return tuple(DEFAULT_THEME)
    slots = {name: index for index, name in enumerate(_THEME_ORDER)}
    found: dict = {}
    state = {"scheme": 0, "slot": None, "done": False}

    def start(name, attrs):
        local = name.rpartition(" ")[2]
        if state["done"]:
            return
        if local == "clrScheme":
            state["scheme"] += 1
        elif state["scheme"] and local in slots and state["slot"] is None:
            state["slot"] = local
        elif state["slot"] is not None and state["slot"] not in found:
            if local == "srgbClr" and _HEX6.match(attrs.get("val", "")):
                found[state["slot"]] = "#" + attrs["val"].upper()
            elif local == "sysClr":
                last = attrs.get("lastClr", "")
                if _HEX6.match(last):
                    found[state["slot"]] = "#" + last.upper()
                elif attrs.get("val", "").lower() in _SYSTEM_COLORS:
                    found[state["slot"]] = _SYSTEM_COLORS[attrs["val"].lower()]

    def end(name):
        local = name.rpartition(" ")[2]
        if local == "clrScheme" and state["scheme"]:
            state["scheme"] -= 1
            state["done"] = True
        elif local == state["slot"]:
            state["slot"] = None

    def refuse(*_args):
        raise _ThemeRefused()

    parser = expat.ParserCreate(namespace_separator=" ")
    parser.StartDoctypeDeclHandler = refuse
    parser.EntityDeclHandler = refuse
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    try:
        parser.Parse(data, True)
    except (_ThemeRefused, expat.ExpatError, ValueError):
        return tuple(DEFAULT_THEME)
    for name, value in found.items():
        colors[slots[name]] = value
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
