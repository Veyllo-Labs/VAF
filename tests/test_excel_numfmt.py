# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The display text of a cell (vaf/core/excel_numfmt.py), pinned against LibreOffice.

`PINNED` was measured with LibreOffice headless, en-US, "save cell contents as shown"
(``soffice --convert-to 'csv:Text - txt - csv (StarCalc):44,34,76,1,,1033,false,true,true'``),
one workbook of these values and formats. `EXCEL_NOT_LIBREOFFICE` holds the cells where the
oracle and Excel differ and the Excel behaviour is the one built; each row names the reason.
`test_differential_against_libreoffice` repeats the measurement on grammar draws, outside the
suite (``VAF_FUZZ_DRAWS`` set and ``soffice`` on the machine).
"""
import csv
import datetime as dt
import os
import random
import re
import shutil
import subprocess
import time

import pytest

from vaf.core.excel_numfmt import (DEFAULT_PALETTE, format_value, general_text,
                                   resolve_color, theme_colors)

# (value, format, what LibreOffice en-US shows)
PINNED = [
    (1798.25, '#,##0.00\\ "€"', '1,798.25 €'),
    (1798.25, '#,##0.00\\ [$€-407]', '1,798.25 €'),
    (0.125, '0.0%', '12.5%'),
    (12345.678, '0.00E+00', '1.23E+04'),
    (46082, 'DD.MM.YYYY', '01.03.2026'),
    (46082, 'mmmm yyyy', 'March 2026'),
    (46082, 'ddd, d. mmm', 'Sun, 1. Mar'),
    (1.5, '[h]:mm', '36:00'),
    (0.041666, '[h]:mm', '1:00'),
    (4.64677, '[ss]', '401481'),
    (2.75066, '[h]:mm', '66:00'),
    (1234.5, '#,##0.00,"k"', '1.23k'),
    (5, '000', '005'),
    (-0.5, '0.00;(0.00)', '(0.50)'),
    ('abc', '"Text: "@', 'Text: abc'),
    (1234567.891, 'General', '1234567.891'),
    (0.333333333333333, 'General', '0.333333333333333'),
    (123456789012.5, 'General', '123456789012.5'),
    (1.2345e-05, 'General', '0.000012345'),
    (46082, 'mm-dd-yy', '3/1/2026'),
    (2.5, '0', '3'),
    (-2.5, '0', '-3'),
    (0.125, '0.00', '0.13'),
    (1.005, '0.00', '1.01'),
    (1000000000000000.0, 'General', '1000000000000000'),
    (1e-09, 'General', '0.000000001'),
    (0.0001, 'General', '0.0001'),
    (1e-05, 'General', '0.00001'),
    (12345678901, 'General', '12345678901'),
    (1234567890123, 'General', '1234567890123'),
    (99999999999.5, 'General', '99999999999.5'),
    (-1234.5, '#,##0.00', '-1,234.50'),
    (0, '0.00;-0.00;"zero"', 'zero'),
    (-3, '0;[Red]-0', '-3'),
    (150, '[>=100]"big";"small"', 'big'),
    (50, '[>=100]"big";"small"', 'small'),
    (1234.5, '_-* #,##0.00\\ "€"_-;\\-* #,##0.00\\ "€"_-;_-* "-"??\\ "€"_-;_-@_-', ' 1,234.50 € '),
    (0.5, 'h:mm AM/PM', '12:00 PM'),
    (0.123456, 'mm:ss.00', '57:46.60'),
    (1, '0.00E+00', '1.00E+00'),
    (0.00012, '0.0E-00', '1.2E-04'),
    (-12345.678, '##0.0E+0', '-12.3E+3'),
    (123456, '#,##0', '123,456'),
    (123, '#,###', '123'),
    (0, '#,###', ''),
    (0.5, '0%', '50%'),
    (1234567, '#,##0,,"M"', '1M'),
    (True, 'General', 'TRUE'),
    (46082.75, 'yyyy-mm-dd hh:mm:ss', '2026-03-01 18:00:00'),
    (46082, 'dddd, mmmm d, yyyy', 'Sunday, March 1, 2026'),
    (46082, 'mmmmm', 'M'),
    (46082, 'yy', '26'),
    (61, 'yyyy-mm-dd', '1900-03-01'),
    (-5, '0;0', '5'),
    (-5, '0', '-5'),
    (7, '"$"#,##0.00', '$7.00'),
    (1234.567, '$#,##0.00', '$1,234.57'),
    (1.2345e-05, '0.000', '0.000'),
    (1e+308, 'General', '1E+308'),
    (-0.0, '0.0', '0.0'),
    (-0.04, '0.0', '0.0'),
    (2.675, '0.00', '2.68'),
    (1.45, '0.0', '1.5'),
    (1.2345e-10, 'General', '1.2345E-10'),
    (1e-10, 'General', '1E-10'),
    (1.5e-09, 'General', '0.0000000015'),
    (1.23456789012345e-07, 'General', '1.23456789012345E-07'),
    (1234567890.1234567, 'General', '1234567890.12346'),
    (-1234.5, 'General', '-1234.5'),
    (5.0, 'General', '5'),
    (0.1, 'General', '0.1'),
    (1e+20, '0', '100000000000000000000'),
    (1e+20, '0.00', '100000000000000000000.00'),
    (123456789012345678, '#,##0', '123,456,789,012,346,000'),
    (0, '#', ''),
    (0, '#.##', ''),
    (1, '0.#', '1'),
    (1, '#.##', '1'),
    (0.5, '#.##', '.5'),
    (5, '0;-0;0;@', '5'),
    ('txt', '0;-0;0;"<"@">"', '<txt>'),
    ('txt', '0.00', 'txt'),
    (12, '@', '12'),
    (-0.123, '0.00%', '-12.30%'),
    (1234567, '#,##0.00%', '123,456,700.00%'),
    (0.99999999, 'hh:mm:ss', '23:59:59'),
    (0.999999999, 'hh:mm:ss', '23:59:59'),
    (0.5, '[mm]:ss', '720:00'),
    (0.5, '[ss]', '43200'),
    (1.25, '[hh]:mm', '30:00'),
    (0.1234567, 'hh:mm:ss.000', '02:57:46.659'),
    (0.75, 'hh:mm AM/PM', '06:00 PM'),
    (0.25, 'hh AM/PM', '06 AM'),
    (0.0, 'h AM/PM', '12 AM'),
    (0.5, 'h:mm a/p', '12:00 p'),
    (46082, 'd-mmm-yy', '1-Mar-26'),
    (46082.5, 'm/d/yyyy h:mm', '3/1/2026 12:00'),
    (12, '0\\%', '12%'),
    (12, '\\$0', '$12'),
    (1234.5, '0*-', '1235'),
    (1234.5, '* #,##0', '1,235'),
    (-12, '[Red]0;[Blue]-0', '-12'),
    (12, '[Color10]0', '12'),
    (5, '[<0]"neg";[>0]"pos";"zero"', 'pos'),
    (-5, '[<0]"neg";[>0]"pos";"zero"', 'neg'),
    (0, '[<0]"neg";[>0]"pos";"zero"', 'zero'),
    (-5, '[>=100]0;0', '5'),
    (-5, '[<=-1]0.0;0', '-5.0'),
    (123.456, '0.0,', '0.1'),
    (5, '0 "pcs"', '5 pcs'),
    (1234.5678, '#,##0.0##', '1,234.568'),
    (1234.5, '#,##0.0##', '1,234.5'),
    (3, '00.00', '03.00'),
    (0.03, '#.00', '.03'),
    (12345, '0,000', '12,345'),
    (12345, '000,000', '012,345'),
    (-12345, '0.00E+00', '-1.23E+04'),
    (0, '0.00E+00', '0.00E+00'),
    (1234, '#E+0', '1E+3'),
    (0.5, 'h:m', '12:0'),
    (46082.123, 's', '7'),
    (1e-300, 'General', '1E-300'),
    (-1e-300, '0.00', '0.00'),
    (46082, '[$-409]mmmm d, yyyy', 'March 1, 2026'),
    (46082, '[$-F800]dddd, mmmm dd, yyyy', 'Sunday, March 1, 2026'),
    (1234.5, '[$$-409]#,##0.00', '$1,234.50'),
    (1234.5, '#,##0.00 [$USD]', '1,234.50 USD'),
    (12, '0_)', '12 '),
    (12, '(0)', '(12)'),
    (12, '0 ; -0', '12 '),
    (0.5, '0.0" in"', '0.5 in'),
    (12345.6789, '0.000E+00', '1.235E+04'),
    (1e+100, '0.0E+0', '1.0E+100'),
    (46082.999999, 'yyyy-mm-dd hh:mm', '2026-03-01 23:59'),
    (46082.9999999, 'yyyy-mm-dd hh:mm:ss', '2026-03-01 23:59:59'),
    (2958465, 'yyyy-mm-dd', '9999-12-31'),
    (1e-06, 'General', '0.000001'),
    (1.2345e-06, 'General', '0.0000012345'),
    (1.234567e-07, 'General', '0.0000001234567'),
    (1.2345678e-05, 'General', '0.000012345678'),
    (0.123456789012345, 'General', '0.123456789012345'),
    (0.00123456789012345, 'General', '0.00123456789012345'),
    (1.23456789e-08, 'General', '0.0000000123456789'),
    (9.9e-09, 'General', '0.0000000099'),
    (1e-08, 'General', '0.00000001'),
    (1.234e-09, 'General', '0.000000001234'),
    (1.234e-07, 'General', '0.0000001234'),
    (1.2345678e-07, 'General', '0.00000012345678'),
    (1.2345678e-06, 'General', '0.0000012345678'),
    (1.2345678901e-05, 'General', '0.000012345678901'),
    (0.500694, 'hh:mm:ss', '12:00:59'),
    (0.5006944, 'hh:mm', '12:00'),
    (0.50069444, 'h:mm:ss', '12:00:59'),
    (0.4999999, 'hh:mm:ss', '11:59:59'),
    (0.49999999, 'hh:mm:ss.0', '11:59:59.9'),
    (0.5, '"Total: "General', 'Total: 0.5'),
    (12, '"Total: "General', 'Total: 12'),
    (0, '0.00;;;', ''),
    (5, ';;;', ''),
    ('x', ';;;', ''),
    ('x', ';;;@', 'x'),
    (5, '"n="0;"neg";"z";"t:"@', 'n=5'),
    (12, '"a"@', '12'),
    (-1234, '#,##0;(#,##0)', '(1,234)'),
    (-1234.5, '0.00_);[Red](0.00)', '(1234.50)'),
    (-1234, '$#,##0_);($#,##0)', '($1,234)'),
    (46082, 'mmm-yy', 'Mar-26'),
    (46082, 'dd/mm/yyyy', '01/03/2026'),
    (46082, 'yyyy-mm', '2026-03'),
    (0.5034722, 'h:mm', '12:04'),
    (0.5034722, 'mm:ss', '04:59'),
    ('x', '0', 'x'),
    ('x', '0;0', 'x'),
    ('x', '0;0;0', 'x'),
    (1234.5, '#,##0.00 "€";-#,##0.00 "€"', '1,234.50 €'),
    (-1234.5, '#,##0.00 "€";-#,##0.00 "€"', '-1,234.50 €'),
    (0.5, '0.0 %', '50.0 %'),
    (0.5, '%0', '%50'),
    (123, '0.00\\E', '123.00E'),
    (5, '0;-0;', '5'),
    (0, '0;-0;', ''),
    (-5, '0;', ''),
    (12345.678, '#,##0.00;-#,##0.00;0.00', '12,345.68'),
    (1, '00:00', '00:01'),
    (1234, '00\\:00', '12:34'),
    (46082, 'MM/DD/YYYY', '03/01/2026'),
    (46082, 'D MMM YYYY', '1 Mar 2026'),
    (0.25, 'HH:MM', '06:00'),
    (0.25, 'H:MM AM/PM', '6:00 AM'),
    (46082, 'dd.mm.yy', '01.03.26'),
    (46082, 'ddd', 'Sun'),
    (46082, 'dddd', 'Sunday'),
    (46082, 'mmm', 'Mar'),
    (3.14159, '0.00 ?', '3.14 2'),
    (3.14159, '?.???', '3.142'),
    (7, '#;#;#', '7'),
    (-7, '#;#;#', '7'),
    (1.23456789012e-09, 'General', '1.23456789012E-09'),
    (1.234567890123e-09, 'General', '1.234567890123E-09'),
    (1.2345678901234e-08, 'General', '1.2345678901234E-08'),
    (1.234567890123e-08, 'General', '1.234567890123E-08'),
    (1.23456789012345e-06, 'General', '1.23456789012345E-06'),
    (1.2345678901234e-06, 'General', '1.2345678901234E-06'),
    (1.23456789012345e-05, 'General', '1.23456789012345E-05'),
    (1.2345678901234e-07, 'General', '1.2345678901234E-07'),
    (999999999999999, 'General', '999999999999999'),
    (1.25e-11, 'General', '1.25E-11'),
    (0.30000000000000004, 'General', '0.3'),
    (0.3333333333333333, '0.000000000000000000', '0.333333333333333000'),
    (0.6666666666666666, 'General', '0.666666666666667'),
    (100, 'General', '100'),
    (100000.0, '0.00E+00', '1.00E+05'),
    (1e-05, '0.00E+00', '1.00E-05'),
    (123, '0.00E+0', '1.23E+2'),
    (123, '0E+00', '1E+02'),
    (0.000123, '##0.00E+0', '123.00E-6'),
    (1234567, '##0.00E+0', '1.23E+6'),
    (12, '000.0E+00', '012.0E+00'),
    (0.5, 'hh:mm:ss.00', '12:00:00.00'),
    (0.999999, 'hh:mm:ss.00', '23:59:59.91'),
    (0.9999999999, 'hh:mm:ss', '23:59:59'),
    (1.9999999999, 'yyyy-mm-dd hh:mm:ss', '1900-01-01 23:59:59'),
    (46082.25, 'dd/mm/yyyy hh:mm AM/PM', '01/03/2026 06:00 AM'),
    (0.0, 'hh:mm:ss', '00:00:00'),
    (1.0, '[h]', '24'),
    (46082, '"Day "d', 'Day 1'),
    (46082, 'd\\-m', '1-3'),
    (3, '0.0;-0.0;0.0;@', '3.0'),
    (-0.0001, '0.00;(0.00);"-"', '(0.00)'),
    (0.0001, '0.00;(0.00);"-"', '0.00'),
    (8900000000000000.0, 'General', '8900000000000000'),
    (1234567890123456, 'General', '1234567890123456'),
    (5000000000000001, 'General', '5000000000000001'),
    (1500000000000000.0, 'General', '1500000000000000'),
    (1.2345678901234e-05, 'General', '1.2345678901234E-05'),
    (0.000123456789012345, 'General', '0.000123456789012345'),
    (-0.000123456789012345, 'General', '-0.000123456789012345'),
    (-1.23456789012e-05, 'General', '-0.0000123456789012'),
    (1.23456789012e-05, 'General', '0.0000123456789012'),
    (1.234567890123e-06, 'General', '1.234567890123E-06'),
    (1.23456789012e-06, 'General', '1.23456789012E-06'),
    (1234567890123.45, 'General', '1234567890123.45'),
    (123456789.12345679, 'General', '123456789.123457'),
    (1.234567890123e-05, 'General', '1.234567890123E-05'),
    (1.2345678901e-06, 'General', '0.0000012345678901'),
    (1.23456789e-09, 'General', '1.23456789E-09'),
    (1.234567891e-09, 'General', '1.234567891E-09'),
    (1.234567891e-08, 'General', '1.234567891E-08'),
    (1.2345678912e-08, 'General', '1.2345678912E-08'),
    (-1.234567890123e-05, 'General', '-1.234567890123E-05'),
    (1.2345678901e-07, 'General', '1.2345678901E-07'),
    (1.23456789012e-07, 'General', '1.23456789012E-07'),
]

# (value, format, what Excel shows, why LibreOffice differs)
EXCEL_NOT_LIBREOFFICE = [
    (1e16, "General", "1E+16", "LibreOffice writes three exponent digits, 1E+016"),
    (-9.1e15, "General", "-9.1E+15", "LibreOffice writes three exponent digits"),
    (0.75, "h:mm:ss A/P", "6:00:00 P", "A/P prints in its own case; LibreOffice lowercases it"),
    (60, "yyyy-mm-dd", "1900-02-29", "Excel's day 60 is the 1900-02-29 that never was"),
    (1, "yyyy-mm-dd", "1900-01-01", "Excel's day 1; LibreOffice counts one day earlier"),
    (0, "yyyy-mm-dd", "1900-01-00", "Excel's day 0"),
    (-46082, "yyyy-mm-dd", "########", "Excel cannot show a negative date"),
    (2958466, "yyyy-mm-dd", "########", "past 9999-12-31"),
    (-0.5, "[h]:mm:ss", "########", "a negative time in the 1900 system"),
    (True, "0.00", "TRUE", "a boolean is not a number in Excel"),
    (False, '"y";"n"', "FALSE", "a boolean is not a number in Excel"),
    (0.5, "0%%", "5000%%", "each % multiplies by 100; LibreOffice multiplies once"),
    (123, "????", " 123", "a plain space; LibreOffice pads with U+2007"),
    (25011.6, "h:mm AM/PM", "2:24 PM", "rounded to the microsecond first; LibreOffice shows "
     "the float's 2:23"),
    (0.75, "000.000E-0", "750.000E-3", "engineering for several 0s too; LibreOffice keeps E-0"),
    (0.65, "[$€-407]0.0%", "€65.0%", "each % multiplies; LibreOffice drops it beside a "
     "currency tag"),
    (21009.5211, "####.0#E+00", "2.1E+04", "E+00 is two digits; LibreOffice shows one "
     "beside # decimals"),
    (0, "###0E+00", "0E+00", "E+00 is two digits; LibreOffice shows one for zero"),
]


def test_pinned_libreoffice_table():
    """MUTATION: Python's round for the half-away rule, "_x" to nothing, swapping the
    second and third sections - red."""
    assert len(PINNED) >= 40
    wrong = [(value, code, want, format_value(value, code)[0]) for value, code, want in PINNED
             if format_value(value, code)[0] != want]
    assert wrong == []


@pytest.mark.parametrize("value, code, want, why", EXCEL_NOT_LIBREOFFICE)
def test_where_excel_and_libreoffice_differ_excel_is_built(value, code, want, why):
    assert format_value(value, code)[0] == want, why


def test_the_screenshot_amount():
    assert format_value(1798.25, '#,##0.00\\ "€"') == ("1,798.25 €", "")


def test_half_away_from_zero():
    """Rounding is half away from zero on the shortest decimal of the float, never Python's
    round (half to even, on the binary value: 2.675 is 2.67499999... there).
    MUTATION: quantize with ROUND_HALF_EVEN, or round the float - red."""
    assert format_value(2.5, "0")[0] == "3"
    assert format_value(-2.5, "0")[0] == "-3"
    assert format_value(0.125, "0.00")[0] == "0.13"
    assert format_value(1.005, "0.00")[0] == "1.01"
    assert format_value(2.675, "0.00")[0] == "2.68"
    assert format_value(0.5, "0")[0] == "1"
    assert format_value(-0.04, "0.0")[0] == "0.0"


def test_sections_colors_conditions():
    """MUTATION: ignore [Red], or swap the negative and zero sections - red."""
    assert format_value(-3, "0;[Red]-0") == ("-3", "#FF0000")
    assert format_value(3, "0;[Red]-0") == ("3", "")
    assert format_value(-12, "[Blue]0;[Color10]0") == ("12", DEFAULT_PALETTE[17])
    assert format_value(0, '0.00;-0.00;"zero"')[0] == "zero"
    assert format_value(-1, '0.00;-0.00;"zero"')[0] == "-1.00"
    assert format_value(-0.5, "0.00;(0.00)")[0] == "(0.50)"
    assert format_value(150, '[>=100]"big";"small"')[0] == "big"
    assert format_value(50, '[>=100]"big";"small"')[0] == "small"
    assert format_value(-5, "[<=-1]0.0;0")[0] == "-5.0"
    assert format_value(0, "0;-0;")[0] == ""
    assert format_value("txt", '0;-0;0;"<"@">"')[0] == "<txt>"
    assert format_value("txt", "0.00")[0] == "txt"
    assert format_value("x", ";;;")[0] == ""
    assert format_value(1234.5, "_-* #,##0.00\\ \"€\"_-")[0] == " 1,234.50 € "


def test_a_condition_on_the_first_section_alone():
    """Measured with LibreOffice: past a condition on the first section, the second takes
    the negatives and the third the rest, neither with a minus; a single conditional
    section falls back to General without a minus. MUTATION: send every unmatched value to
    the second section - red."""
    assert format_value(0.26, '[>=100]0;(0);"rest"')[0] == "rest"
    assert format_value(-3, '[>=100]0;(0);"rest"')[0] == "(3)"
    assert format_value(150, '[>=100]0;(0);"rest"')[0] == "150"
    assert format_value(-1.98167, "[>=100]0.00_)")[0] == "1.98167"


def test_a_scientific_mantissa_shows_its_digit():
    """MUTATION: drop the integer digit of a zero mantissa - red."""
    assert format_value(0, "$#.##E+0")[0] == "$0E+0"
    assert format_value(0, "0.00E+00")[0] == "0.00E+00"


def test_overlong_format_is_general():
    """Excel takes at most 255 characters of a format; a longer one is not Excel's.
    MUTATION: drop the length check - red."""
    code = "0.00" + "0" * 252
    assert len(code) == 256
    assert format_value(1.5, code) == format_value(1.5, "General") == ("1.5", "")
    assert format_value(1.5, code[:255])[0].startswith("1.5000")


def test_general_thresholds():
    """The oracle's General: integers below 2**53 whole, 15 significant digits otherwise,
    scientific from 2**53, from 1e-10 down, and between 1e-5 and 1e-9 past 16 decimals."""
    assert general_text(1234567890123456) == "1234567890123456"
    assert general_text(9.1e15) == "9.1E+15"
    assert general_text(0.333333333333333) == "0.333333333333333"
    assert general_text(1e-10) == "1E-10"
    assert general_text(1.5e-9) == "0.0000000015"
    assert general_text(1.2345678901e-6) == "0.0000012345678901"
    assert general_text(1.23456789012e-6) == "1.23456789012E-06"
    assert general_text(0.000123456789012345) == "0.000123456789012345"
    assert general_text(-0.0) == "0"
    assert general_text(float("nan")) == "#NUM!"


def test_values_of_every_type():
    assert format_value(None, "0.00") == ("", "")
    assert format_value(True, "General") == ("TRUE", "")
    assert format_value("abc", '"Text: "@')[0] == "Text: abc"
    assert format_value(12, '"a"@')[0] == "12"
    when = dt.datetime(2026, 3, 1, 18, 0)
    assert format_value(when, "yyyy-mm-dd hh:mm:ss")[0] == "2026-03-01 18:00:00"
    assert format_value(when.date(), "dddd, mmmm d, yyyy")[0] == "Sunday, March 1, 2026"
    assert format_value(dt.time(18, 30), "h:mm AM/PM")[0] == "6:30 PM"
    assert format_value(dt.timedelta(hours=36), "[h]:mm")[0] == "36:00"
    assert format_value(when, "mm-dd-yy")[0] == "3/1/2026"
    assert format_value(when, "General")[0] == "46082.75"
    # The 1904 system: serial 0 is 1904-01-01, and a pure time keeps its minus.
    assert format_value(0, "yyyy-mm-dd", date1904=True)[0] == "1904-01-01"
    assert format_value(dt.date(1904, 1, 2), "0", date1904=True)[0] == "1"
    assert format_value(-0.5, "[h]:mm", date1904=True)[0] == "-12:00"


def test_fractions_render_general():
    """NAMED BOUNDARY: fraction formats show the General text."""
    assert format_value(3.5, "# ?/?")[0] == "3.5"
    assert format_value(-1.5, "# ??/??")[0] == "-1.5"


def test_the_cost_of_the_longest_format_is_bounded():
    """Linear in the format (at most 255) and the digits (at most 309)."""
    code = "0" * 255
    best = min(_timed(lambda: format_value(1e308, code)) for _ in range(3))
    assert best < 0.05
    text, _ = format_value(1e308, code)
    assert len(text) == 309


def _timed(fn):
    start = time.perf_counter()
    fn()
    return time.perf_counter() - start


def test_theme_index_swap_and_tint():
    """Theme index 0 is lt1 and 1 is dk1, the reverse of the XML's order; a tint works on
    HLS lightness. MUTATION: read the theme in XML order, or drop the tint - red."""
    xml = (b'<a:theme xmlns:a="x"><a:themeElements><a:clrScheme name="Office">'
           b'<a:dk1><a:sysClr val="windowText" lastClr="000000"/></a:dk1>'
           b'<a:lt1><a:sysClr val="window" lastClr="FFFFFF"/></a:lt1>'
           b'<a:dk2><a:srgbClr val="1F497D"/></a:dk2><a:lt2><a:srgbClr val="EEECE1"/></a:lt2>'
           b'<a:accent1><a:srgbClr val="4f81bd"/></a:accent1>'
           b'</a:clrScheme></a:themeElements></a:theme>')
    theme = theme_colors(xml)
    assert theme[0] == "#FFFFFF" and theme[1] == "#000000"
    assert theme[2] == "#EEECE1" and theme[3] == "#1F497D" and theme[4] == "#4F81BD"
    assert resolve_color("theme", 0, -0.1499984740745262, theme=theme) == "#D9D9D9"
    assert resolve_color("theme", 1, 0.5, theme=theme) == "#808080"
    assert resolve_color("rgb", "FF1F497D") == "#1F497D"
    assert resolve_color("indexed", 10) == "#FF0000"
    assert resolve_color("indexed", 64) == "#000000"
    assert resolve_color("indexed", 65) == "#FFFFFF"
    assert resolve_color("auto", None) == ""
    assert resolve_color("theme", 99, theme=theme) == ""
    # A theme part without a colour scheme keeps the Office theme.
    assert theme_colors(b"<not-a-theme/>")[4] == "#4472C4"


# ---- fuzz --------------------------------------------------------------------------------

_PIECES = ("0", "#", "?", ".", ",", "%", "E+00", "E-0", "e+0", '"lit"', '"€"', "\\x", "_)",
           "*-", "[Red]", "[Color12]", "[color99]", "[>=100]", "[<-1.5]", "[$€-407]", "[$-409]",
           "[$-F800]", "@", "General", "yyyy", "yy", "m", "mm", "mmm", "mmmm", "mmmmm", "d",
           "dd", "ddd", "dddd", "h", "hh", "s", "ss", ".000", ".0", "AM/PM", "A/P", "am/pm",
           "[h]", "[mm]", "[ss]", " ", "-", "/", "(", ")", ":", ";", "[", "]", '"', "\\", "_",
           "*", "E", "b", "g")


def _draw_code(rng):
    if rng.random() < 0.05:
        return rng.choice(_PIECES) * rng.randint(60, 300)
    parts = []
    for _ in range(rng.randint(0, 14)):
        if rng.random() < 0.1:
            parts.append(chr(rng.randint(32, 0x2FF)))
        else:
            parts.append(rng.choice(_PIECES))
    return "".join(parts)


def _draw_value(rng):
    pick = rng.randint(0, 13)
    if pick == 0:
        return rng.randint(-10 ** 6, 10 ** 6)
    if pick == 1:
        return rng.uniform(-1e6, 1e6)
    if pick == 2:
        return rng.choice([0.0, -0.0, 1e-300, -1e-300, 1e308, -1e308, 5e-324,
                           float("nan"), float("inf"), float("-inf")])
    if pick == 3:
        return rng.uniform(0, 3e6)
    if pick == 4:
        return 10 ** rng.uniform(-20, 20) * rng.choice([1, -1])
    if pick == 5:
        return "".join(chr(rng.randint(32, 0x24F)) for _ in range(rng.randint(0, 20)))
    if pick == 6:
        return rng.choice([True, False])
    if pick == 7:
        return dt.datetime(rng.randint(1, 9999), rng.randint(1, 12), rng.randint(1, 28),
                           rng.randint(0, 23), rng.randint(0, 59), rng.randint(0, 59))
    if pick == 8:
        return dt.timedelta(seconds=rng.uniform(-1e7, 1e7))
    if pick == 9:
        return None
    if pick == 10:
        return dt.date(rng.randint(1, 9999), rng.randint(1, 12), rng.randint(1, 28))
    if pick == 11:
        return dt.time(rng.randint(0, 23), rng.randint(0, 59), rng.randint(0, 59),
                       rng.randint(0, 999999))
    if pick == 12:
        return rng.randint(-10 ** 20, 10 ** 20)
    return rng.choice([0.5, 1.5, 2.5, -2.5, 0.125, 1.005, 46082.75, 60, 61])


_HEX = re.compile(r"^#[0-9A-F]{6}$")


def test_fuzz_format_value_invariants():
    """Seeded grammar draws of format codes times values. Oracle: never raises, returns two
    strings, the colour is "" or #RRGGBB, the same input gives the same output, the text is
    at most the format plus 400 characters (plus the text value), a text value under a
    format without a text section comes back unchanged, and a code over 255 characters is
    General. `VAF_FUZZ_DRAWS` raises the draw count outside the suite."""
    draws = int(os.environ.get("VAF_FUZZ_DRAWS", "2000"))
    rng = random.Random(514_001)
    failures = []
    for draw in range(draws):
        code = _draw_code(rng)
        value = _draw_value(rng)
        try:
            out = format_value(value, code)
        except BaseException as e:  # noqa: BLE001 - the oracle is "never raises"
            failures.append((draw, code, value, repr(e)))
            continue
        text, color = out
        extra = len(value) if isinstance(value, str) else 0
        if not (isinstance(text, str) and isinstance(color, str)):
            failures.append((draw, code, value, "types"))
        elif color and not _HEX.match(color):
            failures.append((draw, code, value, "colour " + color))
        elif format_value(value, code) != out:
            failures.append((draw, code, value, "not deterministic"))
        elif len(text) > len(code) + 400 + extra:
            failures.append((draw, code, value, "too long"))
        elif (isinstance(value, str) and "@" not in code and code.count(";") < 3
              and text != value):
            failures.append((draw, code, value, "text changed: " + text))
        elif len(code) > 255 and out != format_value(value, "General"):
            failures.append((draw, code, value, "overlong not General"))
    assert failures == []


# ---- the differential against LibreOffice, outside the suite ------------------------------

# Well-formed codes only: a code Excel refuses never reaches a saved file, and LibreOffice
# shows its value as General, which would compare the two programs' error handling instead.
_PREFIXES = ("", "", "", '"€ "', '"lit "', "$", "(", "-", "\\x", "[$€-407]")
_INTEGERS = ("0", "#", "#,##0", "0,000", "00", "###0", "#,###", "000")
_DECIMALS = ("", "", ".0", ".00", ".000", ".#", ".##", ".0#")
_SUFFIXES = ("", "", "", '\\ "€"', "_)", ' "lit"', ")", "%", ",", ",,")
_DATES = ("d.m.yyyy", "dd.mm.yy", "m/d/yyyy", "mmm d, yyyy", "dddd, mmmm d, yyyy",
          "yyyy-mm-dd", "d-mmm-yy", "mmmm yyyy", "ddd", "mmmmm", "dd/mm/yyyy")
_TIMES = ("", "", " h:mm", " hh:mm:ss", " h:mm AM/PM", " hh:mm:ss.00", " h:mm:ss AM/PM")
_DURATIONS = ("[h]:mm:ss", "[mm]:ss", "[h]:mm", "mm:ss", "h:mm:ss.0", "[ss]")


def _number_section(rng):
    code = rng.choice(("", "", "[Red]", "[Blue]")) + rng.choice(_PREFIXES)
    code += rng.choice(_INTEGERS) + rng.choice(_DECIMALS)
    if rng.random() < 0.15:
        code = code.replace(",", "") + rng.choice(("E+00", "E-0", "E+0"))
    return code + rng.choice(_SUFFIXES)


def _differential_draw(rng):
    pick = rng.random()
    if pick < 0.2:
        return rng.choice(_DATES) + rng.choice(_TIMES), round(rng.uniform(61, 60000),
                                                                rng.randint(0, 6))
    if pick < 0.3:
        return rng.choice(_DURATIONS), round(rng.uniform(0, 5), rng.randint(0, 6))
    code = ";".join(_number_section(rng) for _ in range(rng.randint(1, 3)))
    if rng.random() < 0.1:
        code = "[>=100]" + code
    value = rng.choice([rng.randint(-10 ** 6, 10 ** 6), round(rng.uniform(-1e5, 1e5), 4),
                        round(rng.uniform(-2, 2), 6), 0, round(rng.uniform(-1, 1), 2)])
    return code, value


@pytest.mark.skipif(not os.environ.get("VAF_FUZZ_DRAWS") or not shutil.which("soffice"),
                    reason="outside the suite: needs VAF_FUZZ_DRAWS and LibreOffice")
def test_differential_against_libreoffice(tmp_path):
    """Grammar draws of well-formed codes (no fractions, no "*" fill, no General thresholds,
    no "%%", no "@" or "?" padding, no negative or pre-1900-03-01 dates: the rows of
    EXCEL_NOT_LIBREOFFICE) into one workbook, one LibreOffice conversion, compared cell by
    cell."""
    openpyxl = pytest.importorskip("openpyxl")
    rng = random.Random(514_002)
    rows = []
    while len(rows) < 2000:
        code, value = _differential_draw(rng)
        # The classes of EXCEL_NOT_LIBREOFFICE and codes LibreOffice refuses.
        if code.count("%") > 1 or ("[$" in code and "%" in code):
            continue
        if "E" in code and ("%" in code or "[$" in code or re.search(r"E[-+]0+,", code)
                            or re.search(r"(?<![#\d])00+(\.[0#]*)?E", code)
                            or re.search(r"\.[0#]*#[0#]*E", code)
                            or (value == 0 and "#" in code)):
            continue
        # A time that is a whole second but for the float's error: LibreOffice truncates
        # the error (25011.6 shows 2:23 PM), the rounding here does not.
        seconds = value * 86400 if isinstance(value, float) else 0
        if seconds and abs(seconds - round(seconds)) < 1e-3 and value != int(value):
            continue
        if "?" in code or "@" in code:
            continue
        try:
            format_value(value, code)
        except Exception:
            continue
        rows.append((code, value))
    wb = openpyxl.Workbook()
    ws = wb.active
    for k, (code, value) in enumerate(rows, 1):
        ws.cell(row=k, column=1, value=value).number_format = code
    source = tmp_path / "draws.xlsx"
    wb.save(source)
    out = tmp_path / "out"
    out.mkdir()
    profile = tmp_path / "profile"
    env = dict(os.environ, LANG="en_US.UTF-8", LC_ALL="en_US.UTF-8")
    subprocess.run(["soffice", f"-env:UserInstallation={profile.as_uri()}", "--headless",
                    "--convert-to",
                    "csv:Text - txt - csv (StarCalc):44,34,76,1,,1033,false,true,true",
                    "--outdir", str(out), str(source)],
                   check=True, capture_output=True, timeout=300, env=env)
    with (out / "draws.csv").open(encoding="utf-8", newline="") as fh:
        shown = [r[0] if r else "" for r in csv.reader(fh)]
    shown += [""] * (len(rows) - len(shown))
    mismatches = [(code, value, want, format_value(value, code)[0])
                  for (code, value), want in zip(rows, shown)
                  if format_value(value, code)[0] != want]
    print(f"{len(rows)} draws, seed 514002, {len(mismatches)} mismatches")
    for row in mismatches[:60]:
        print(row)
    assert mismatches == []
