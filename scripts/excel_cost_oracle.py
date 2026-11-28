#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Cost-oracle fuzz for the Excel opener (vaf/core/office_package.py).

Each draw builds a random workbook package from up to three axes of everything the
inspection charges: rows openpyxl keeps and plain cells, values held in a part parsed whole
(with text nodes and attributes), container children of every kind (entries, comments,
processing instructions), attributes and namespace declarations (long URIs too), distinct
names, shared and inline strings in runs of mixed widths split into pieces, merged areas and
text between rows. Every mode the inspection admits is loaded for real, in a process of its
own with openpyxl's shipped parser state (no defusedxml), a streamed sheet read to its last
row. Its peak resident size above the load's starting point must stay within ``factor``
times what the inspection charged (``office_package._predicted_bytes``) plus ``slack`` MB.

    python scripts/excel_cost_oracle.py --draws 2000 --seed 1

``--code`` names another checkout of the source to test (to prove that the fuzz finds a
cost the inspection leaves out). Linux only: the peak is read from /proc/self/status.
Exit status 1 when a draw exceeds its bound; each one is printed with its numbers."""

from __future__ import annotations

import argparse
import io
import os
import random
import resource
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MAIN_NS = b"http://schemas.openxmlformats.org/spreadsheetml/2006/main"
MODES = ("read", "edit", "stream")
_EMOJI = "\U0001f600".encode()
_CJK = "中".encode()

_LOAD = r"""
import os, sys
os.environ["OPENPYXL_DEFUSEDXML"] = "False"
sys.path.insert(0, sys.argv[1])
import openpyxl
from vaf.core.office_package import open_workbook


def kb(field):
    with open("/proc/self/status") as status:
        for line in status:
            if line.startswith(field):
                return int(line.split()[1])


start = kb("VmRSS:")
workbook = open_workbook(sys.argv[2], mode=sys.argv[3])
if sys.argv[3] == "stream":
    for sheet in workbook.worksheets:
        for _ in sheet.iter_rows(values_only=True):
            pass
print((kb("VmHWM:") - start) / 1024)
"""


def _text(rng: random.Random, chars: int, width: str) -> bytes:
    """``chars`` drawn characters, one of them wide when ``width`` asks for it, and some
    line ends, each of which expat reports as a piece of its own."""
    body = bytearray(rng.randrange(97, 123) for _ in range(chars))
    if width != "ascii" and chars:
        body[rng.randrange(len(body))] = ord("#")
    if rng.random() < 0.3:
        for _ in range(chars // 4):
            body[rng.randrange(len(body))] = 10
    out = bytes(body)
    if width == "bmp":
        out = out.replace(b"#", _CJK, 1)
    elif width == "emoji":
        out = out.replace(b"#", _EMOJI, 1)
    return out


def _string(rng: random.Random, scale: float, beside: bool = False) -> bytes:
    """The body of a shared or inline string: plain, or runs of mixed widths; ``beside`` puts
    one wide character in a run of its own beside a long run of letters."""
    if beside:
        wide = rng.choice((_EMOJI, _CJK))
        letters = bytes(rng.randrange(97, 123) for _ in range(max(1, int(3_000 * scale))))
        return b"<r><t>" + wide + b"</t></r><r><t>" + letters + b"</t></r>"
    runs = rng.choice((1, 1, 2, 3))
    widths = [rng.choice(("ascii", "ascii", "bmp", "emoji")) for _ in range(runs)]
    size = max(1, int(rng.randint(5, 1500) * scale))
    if runs == 1:
        return b"<t>" + _text(rng, size, widths[0]) + b"</t>"
    return b"".join(
        b"<r><rPr><b/></rPr><t>" + _text(rng, size // runs + 1, w) + b"</t></r>" for w in widths
    )


def draw(rng: random.Random) -> tuple[bytes, list]:
    """One random package and the axes it was built from."""
    import openpyxl

    sys.path.insert(0, str(REPO / "tests"))
    from workbook_packages import SHEET1, rewrite, saved, with_shared_strings

    rows: list = []  # sheetData children
    between = b""  # text between the rows
    tail = b""  # after sheetData
    styles = b""  # extra elements in the style sheet
    fonts = b""  # extra children of <fonts>
    strings: list = []  # extra shared strings
    unused: bytes | None = None
    axes = []
    for axis in rng.sample(AXES, rng.randint(1, 3)):
        u = rng.uniform(0.1, 0.7)
        axes.append((axis, round(u, 2)))
        if axis == "kept_rows":
            values = rng.choice((1, 4, 8))
            for r in range(int(u * 60_000)):
                rows.append(
                    b"<row"
                    + b"".join(
                        b' a%d="%0*d"' % (k, values, rng.randrange(10**values)) for k in range(7)
                    )
                    + b"/>"
                )
        elif axis == "cells":
            for _ in range(int(u * 20_000)):
                rows.append(b"<row>" + b"<c><v>%d</v></c>" % rng.randrange(10**9) * 10 + b"</row>")
        elif axis == "styles_values":
            gap = rng.choice((b"", b"\n  "))
            attr = rng.random() < 0.5
            styles += (
                b"<w>"
                + b"".join(
                    (b'<v a="%x">' % rng.randrange(1 << 32) if attr else b"<v>")
                    + b"%d</v>" % rng.randrange(10**9)
                    + gap
                    for _ in range(int(u * 250_000))
                )
                + b"</w>"
            )
        elif axis == "entries":
            child = rng.choice(
                (
                    b'<font><sz val="%d"/></font>',
                    b"<v>%d</v>",
                    b"<!--%d-->",
                    b"<?a %d?>",
                    b'<si><color rgb="FF%06d"/></si>',
                )
            )
            fonts += b"".join(child % rng.randrange(10**6) for _ in range(int(u * 30_000)))
        elif axis == "attributes":
            per = rng.randint(10, 120)
            styles += b"".join(
                b"<x"
                + b"".join(b' a%d="%d"' % (k, rng.randrange(10**6)) for k in range(per))
                + b"/>"
                for _ in range(int(u * 8_000))
            )
        elif axis == "xmlns":
            length = rng.choice((20, 200, 2_000, 20_000))
            uri = bytes(rng.randrange(97, 123) for _ in range(length))
            styles += b"".join(
                b"<x" + b"".join(b' xmlns:p%d="%s%d"' % (k, uri, k) for k in range(20)) + b"/>"
                for _ in range(int(u * 1_500))
            )
        elif axis == "names":
            uri = bytes(rng.randrange(97, 123) for _ in range(rng.choice((10, 1_000, 50_000))))
            count = int(u * (2_000 if len(uri) > 1_000 else 120_000))
            body = (
                b'<x xmlns:p="'
                + uri
                + b'">'
                + b"".join(b"<p:e%d/>" % k for k in range(count))
                + b"</x>"
            )
            if rng.random() < 0.5:
                unused = body
            else:
                per = max(1, count // 100)
                rows.extend(
                    b"<row><c" + b"".join(b' n%d_%d="1"' % (k, i) for i in range(per)) + b"/></row>"
                    for k in range(100)
                )
        elif axis == "shared":
            beside = rng.random() < 0.35
            strings.extend(
                b"<si>" + _string(rng, u, beside) + b"</si>" for _ in range(int(u * 20_000))
            )
        elif axis == "inline":
            beside = rng.random() < 0.35
            rows.extend(
                b'<row><c t="inlineStr"><is>' + _string(rng, u, beside) + b"</is></c></row>"
                for _ in range(int(u * 10_000))
            )
        elif axis == "merges":
            areas = []
            for k in range(rng.randint(1, 20)):
                top = rng.randint(1, 5_000)
                areas.append(
                    b'<mergeCell ref="A%d:%s%d"/>'
                    % (top, rng.choice((b"C", b"Z", b"CV")), top + int(u * rng.randint(10, 4_000)))
                )
            tail += b"<mergeCells>" + b"".join(areas) + b"</mergeCells>"
        elif axis == "between_rows":
            between = b"ab\n" * int(u * 45_000)
    wb = openpyxl.Workbook()
    wb.active["A1"] = "x"
    numbered = b"".join(
        row.replace(b"<row", b'<row r="%d"' % (k + 1), 1) for k, row in enumerate(rows)
    )
    half = numbered.find(b"</row>") + 6 if b"</row>" in numbered else len(numbered)
    sheet = (
        b'<worksheet xmlns="'
        + MAIN_NS
        + b'"><sheetData>'
        + numbered[:half]
        + between
        + numbered[half:]
        + b"</sheetData>"
        + tail
        + b"</worksheet>"
    )

    def style(x: bytes) -> bytes:
        x = x.replace(b"</fonts>", fonts + b"</fonts>", 1)
        return x.replace(b"</styleSheet>", styles + b"</styleSheet>", 1)

    sst = b'<sst xmlns="' + MAIN_NS + b'"><si><t>x</t></si>' + b"".join(strings) + b"</sst>"
    edits = {SHEET1: lambda _: sheet, "xl/styles.xml": style, "xl/sharedStrings.xml": lambda _: sst}
    return rewrite(
        with_shared_strings(saved(wb)), edits, add={"xl/unused.xml": unused} if unused else None
    ), axes


AXES = [
    "kept_rows",
    "cells",
    "styles_values",
    "entries",
    "attributes",
    "xmlns",
    "names",
    "shared",
    "inline",
    "merges",
    "between_rows",
]


def _limit_memory() -> None:
    resource.setrlimit(resource.RLIMIT_AS, (4 << 30, 4 << 30))


def measure(code: Path, path: Path, mode: str) -> float | None:
    """The peak resident size, in MB, that loading ``path`` adds; None when it failed."""
    proc = subprocess.run(
        [sys.executable, "-c", _LOAD, str(code), str(path), mode],
        capture_output=True,
        text=True,
        timeout=300,
        preexec_fn=_limit_memory,
        env=dict(os.environ, OPENPYXL_DEFUSEDXML="False"),
    )
    if proc.returncode != 0:
        return None
    return float(proc.stdout.split()[-1])


def charged(data: bytes) -> dict:
    """What the inspection charges ``data`` per mode, in MB, or None if refused."""
    from vaf.core import office_package

    out = {}
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for mode in MODES:
            try:
                counts = office_package._inspect(
                    zf, mode, office_package.XLSX_MAX_CELLS, office_package.XLSX_MAX_UNPACKED_BYTES
                )
            except (office_package._Refused, office_package.OfficeFileUnreadable):
                out[mode] = None
                continue
            out[mode] = office_package._predicted_bytes(counts) / (1 << 20)
    return out


def run(
    draws: int,
    seed: int,
    factor: float,
    slack: float,
    code: Path = REPO,
    report=print,
    verbose: bool = False,
    stats: dict | None = None,
) -> list:
    """Draw and load; return every draw over its bound as (draw, mode, measured, bound,
    axes). ``stats`` collects the loads made, the draws refused and the closest ratio."""
    stats = {} if stats is None else stats
    stats.update(loads=0, refused=0, closest=(0.0, None))
    # The inspection of the checkout under test, in this process and in every load.
    sys.path.insert(0, str(code))
    rng = random.Random(seed)
    over = []
    with tempfile.TemporaryDirectory(prefix="excel-cost-oracle-") as folder:
        path = Path(folder) / "draw.xlsx"
        for k in range(draws):
            data, axes = draw(rng)
            path.write_bytes(data)
            for mode, predicted in charged(data).items():
                if predicted is None:
                    stats["refused"] += 1
                    continue
                measured = measure(code, path, mode)
                if measured is None:
                    continue
                bound = factor * predicted + slack
                stats["loads"] += 1
                if measured / bound > stats["closest"][0]:
                    stats["closest"] = (
                        round(measured / bound, 3),
                        (k, mode, round(measured, 1), round(bound, 1), axes),
                    )
                if verbose:
                    report(f"draw {k} {mode}: {measured:.1f} MB of {bound:.1f} MB {axes}")
                if measured > bound:
                    over.append((k, mode, round(measured, 1), round(bound, 1), axes))
                    report(f"OVER draw {k} {mode}: {measured:.1f} MB > {bound:.1f} MB {axes}")
            if (k + 1) % 50 == 0:
                report(f"{k + 1} draws, {len(over)} over")
    return over


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--draws", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--factor", type=float, default=1.0)
    parser.add_argument("--slack", type=float, default=16.0)
    parser.add_argument("--code", type=Path, default=REPO)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    stats: dict = {}
    over = run(
        args.draws,
        args.seed,
        args.factor,
        args.slack,
        args.code.resolve(),
        verbose=args.verbose,
        stats=stats,
    )
    print(
        f"{args.draws} draws, {stats['loads']} loads, {stats['refused']} refused, "
        f"{len(over)} over the bound; closest {stats['closest']}"
    )
    return 1 if over else 0


if __name__ == "__main__":
    sys.exit(main())
