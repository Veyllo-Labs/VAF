#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Cost-oracle fuzz for the Excel opener (vaf/core/office_package.py).

Each draw builds a random workbook package from up to three axes of everything the
inspection charges: rows openpyxl keeps and plain cells, values held in a part parsed whole
(with text nodes and attributes), container children of every kind (entries, comments,
processing instructions), attributes and namespace declarations (long URIs, an empty one),
rows and inline texts in a part parsed whole, distinct names, prefixes and prefixed names,
shared and inline strings in runs of mixed widths split into pieces, merged areas and text
between rows. Every mode the inspection admits is loaded for real, in a process of its own
with openpyxl's shipped parser state (no defusedxml), a streamed sheet read to its last row.
Its peak resident size above the load's starting point must stay within ``factor`` times
what the inspection charged for that mode (``office_package._predicted_bytes``) plus
``slack`` MB, and the load must end within ``seconds``.

    python scripts/excel_cost_oracle.py --draws 2000 --seed 1

A load that fails counts as over its bound (with the end of its error output), since a
crash under the memory limit is the cost the bound is there to catch. A draw the
inspection refuses is counted by the reason it gives; one it calls damaged ("not a valid
Excel file") is a failure too, since every draw is a valid package.

``--code`` names another checkout of the source to test (to prove that the fuzz finds a
cost the inspection leaves out), and ``--axes`` draws from some axes only. Linux only:
the peak is read from /proc/self/status. Exit status 1 when a draw exceeds its bound or
fails; each one is printed with its numbers."""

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
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MAIN_NS = b"http://schemas.openxmlformats.org/spreadsheetml/2006/main"
MODES = ("read", "edit", "stream")
_EMOJI = "\U0001f600".encode()
_CJK = "中".encode()

_LOAD = r"""
import os, sys, time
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
began = time.perf_counter()
workbook = open_workbook(sys.argv[2], mode=sys.argv[3])
if sys.argv[3] == "stream":
    for sheet in workbook.worksheets:
        for _ in sheet.iter_rows(values_only=True):
            pass
print((kb("VmHWM:") - start) / 1024, time.perf_counter() - began)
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


def draw(rng: random.Random, pool: list | None = None) -> tuple[bytes, list]:
    """One random package and the axes, drawn from ``pool`` (all of them by default), it was
    built from."""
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
    pool = pool or AXES
    for axis in rng.sample(pool, rng.randint(1, min(3, len(pool)))):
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
            length = rng.choice((20, 200, 1_000))
            uri = bytes(rng.randrange(97, 123) for _ in range(length))
            styles += b"".join(
                b"<x" + b"".join(b' xmlns:p%d="%s%d"' % (k, uri, k) for k in range(20)) + b"/>"
                for _ in range(int(u * 1_500))
            )
        elif axis == "names":
            uri = bytes(rng.randrange(97, 123) for _ in range(rng.choice((10, 300, 1_000))))
            count = int(u * (2_000 if len(uri) > 100 else 120_000))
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
        elif axis == "held_whole":
            # Rows and inline texts in the style sheet: held whole like a sheet's, but lxml
            # keeps them, with every attribute and declaration in them; up to past the
            # attributes cap, which they would pass uncounted.
            per = rng.randint(10, 100)
            declare = b"".join(b' xmlns:d%d="urn:d%d"' % (k, k) for k in range(10))
            declare = declare if rng.random() < 0.3 else b""

            def value() -> bytes:
                return (
                    b"<v"
                    + b"".join(b' a%d="%d"' % (k, rng.randrange(10**4)) for k in range(per))
                    + declare
                    + b"/>"
                )

            inline = rng.random() < 0.5
            held = []
            for _ in range(int(u * 2_000_000 / (50 * per))):
                values = b"".join(value() for _ in range(50))
                if inline:
                    text = b"<t>" + _text(rng, 200, "bmp") + b"</t>"
                    held.append(b"<c><is>" + values + text + b"</is></c>")
                else:
                    held.append(b"<row><c>" + values + b"</c></row>")
            styles += b"".join(held)
        elif axis == "prefixes":
            # Distinct prefixes and the names made with them: expat keeps each for the part,
            # up to far past the names bound.
            count = int(u * rng.choice((3_000, 300_000)))
            body = (
                b"<x>"
                + b"".join(b'<p%d:e xmlns:p%d="urn:p%d"/>' % (k, k, k % 7) for k in range(count))
                + b"</x>"
            )
            if rng.random() < 0.5:
                unused = body
            else:
                styles += body
        elif axis == "long_uri":
            # Short tags in a long namespace: each costs a pass over the namespace, up to far
            # past the length bound.
            length = rng.choice((200, 600, 1_000, 1_000_000))
            uri = bytes(rng.randrange(97, 123) for _ in range(length))
            tags = int(u * (150_000 if length > 1_000 else 160_000))
            body = b'<x xmlns:p="' + uri + b'">' + b"<p:v/>" * tags + b"</x>"
            if rng.random() < 0.5:
                unused = body
            else:
                styles += body
        elif axis == "empty_ns":
            body = (
                b"<w>" + b'<x xmlns="urn:x"><y xmlns=""><z a="1"/></y></x>' * int(u * 20) + b"</w>"
            )
            if rng.random() < 0.5:
                unused = body
            else:
                styles += body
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
    "held_whole",
    "prefixes",
    "long_uri",
    "empty_ns",
]


def _limit_memory() -> None:
    resource.setrlimit(resource.RLIMIT_AS, (4 << 30, 4 << 30))


def measure(code: Path, path: Path, mode: str) -> tuple[float, float] | str:
    """The peak resident size, in MB, that loading ``path`` adds and the load's time in
    seconds; the end of its error output when it failed."""
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _LOAD, str(code), str(path), mode],
            capture_output=True,
            text=True,
            timeout=300,
            preexec_fn=_limit_memory,
            env=dict(os.environ, OPENPYXL_DEFUSEDXML="False"),
        )
    except subprocess.TimeoutExpired:
        return "no result within 300 s"
    if proc.returncode != 0:
        return f"exit {proc.returncode}: {(proc.stderr or proc.stdout).strip()[-300:]}"
    peak, seconds = proc.stdout.split()[-2:]
    return float(peak), float(seconds)


def charged(data: bytes) -> dict:
    """What the inspection charges ``data`` per mode, in MB, or the reason it refuses it: the
    checks the opener makes before any load, in its order."""
    from vaf.core import office_package

    out = {}
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for mode in MODES:
            try:
                office_package._check_unpacked(zf, office_package.XLSX_MAX_UNPACKED_BYTES)
                counts = office_package._inspect(
                    zf, mode, office_package.XLSX_MAX_CELLS, office_package.XLSX_MAX_UNPACKED_BYTES
                )
            except (office_package._Refused, office_package.OfficeFileUnreadable) as e:
                out[mode] = str(e).removeprefix("too large to open here ")
                continue
            except Exception as e:
                # What the opener reports as a damaged file: no draw is one.
                out[mode] = f"DAMAGED {type(e).__name__}: {e}"
                continue
            out[mode] = office_package._predicted_bytes(counts, mode) / (1 << 20)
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
    seconds: float = 60.0,
    pool: list | None = None,
) -> list:
    """Draw and load; return every draw over its bound, failed or called damaged as (draw,
    mode, measured, bound, axes), ``measured`` being the error for a failure. ``stats``
    collects the loads made, the refusals by reason, the failures, the closest ratio and the
    slowest load."""
    stats = {} if stats is None else stats
    stats.update(loads=0, refused=Counter(), failed=0, closest=(0.0, None), slowest=(0.0, None))
    # The inspection of the checkout under test, in this process and in every load.
    sys.path.insert(0, str(code))
    rng = random.Random(seed)
    over = []
    with tempfile.TemporaryDirectory(prefix="excel-cost-oracle-") as folder:
        path = Path(folder) / "draw.xlsx"
        for k in range(draws):
            data, axes = draw(rng, pool)
            path.write_bytes(data)
            for mode, predicted in charged(data).items():
                if isinstance(predicted, str) and not predicted.startswith("DAMAGED"):
                    stats["refused"][predicted] += 1
                    continue
                bound = None if isinstance(predicted, str) else factor * predicted + slack
                result = predicted if bound is None else measure(code, path, mode)
                if isinstance(result, str):
                    stats["failed"] += 1
                    over.append((k, mode, result, bound, axes))
                    report(f"FAILED draw {k} {mode} (bound {bound} MB): {result} {axes}")
                    continue
                measured, took = result
                stats["loads"] += 1
                if took > stats["slowest"][0]:
                    stats["slowest"] = (round(took, 1), (k, mode, axes))
                if took > seconds:
                    over.append((k, mode, f"{took:.1f} s", bound, axes))
                    report(f"SLOW draw {k} {mode}: {took:.1f} s > {seconds:.0f} s {axes}")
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
    parser.add_argument("--seconds", type=float, default=60.0)
    parser.add_argument("--code", type=Path, default=REPO)
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--axes", help="draw from these axes only, comma-separated")
    args = parser.parse_args()
    unknown = set(args.axes.split(",")) - set(AXES) if args.axes else set()
    if unknown:
        parser.error(f"unknown axes {sorted(unknown)}: {', '.join(AXES)}")
    stats: dict = {}
    over = run(
        args.draws,
        args.seed,
        args.factor,
        args.slack,
        args.code.resolve(),
        verbose=args.verbose,
        stats=stats,
        seconds=args.seconds,
        pool=args.axes.split(",") if args.axes else None,
    )
    print(
        f"{args.draws} draws, {stats['loads']} loads, {stats['failed']} failed, "
        f"{len(over)} over the bound; refused {dict(stats['refused'])}; "
        f"closest {stats['closest']}; slowest {stats['slowest']}"
    )
    return 1 if over else 0


if __name__ == "__main__":
    sys.exit(main())
