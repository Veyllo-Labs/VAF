# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A stand-in for LibreOffice in the recalculation tests (vaf/core/workbook_recalc.py),
standard library only.

Host lane: started as ``python -I fake_soffice.py [--fake=MODE ...] -env:... --headless
--norestore --convert-to ... --outdir OUT IN``, it writes ``OUT/in.xlsx``. Container lane:
``--container`` first; it reads the copy on stdin and writes the result to stdout, and the
last argument is the time limit the worker appends.

The result is the input with a deterministic value in every formula cell that has none:
``#DIV/0!`` when the formula holds ``/0``, 0 for ``IFERROR(``, ``#NAME?`` when it holds
``#REF!`` or ``FOOBAR``, the text ``ab`` when it holds a quote, TRUE for ``=TRUE``, and 42
otherwise.

Modes: ``values`` (the default), ``sleep`` (never answers), ``exit1``, ``exit125`` (what
docker run answers when it cannot start the container), ``huge`` (a result of
``--size`` bytes), ``bomb`` (a result whose one member unpacks 2,000 times its size),
``noise`` (writes text on stdout and stderr, then answers), ``ids`` (each value is this
process's group id), ``stop-parent`` (stops the process that started it, then waits),
``all-errors`` (every value ``#DIV/0!``) and ``record=<path>`` (writes what it got there as
JSON: the arguments, the environment's names, its ids, its working directory and the
members of the copy).
"""
import io
import json
import os
import re
import signal
import sys
import time
import zipfile

_CELL = re.compile(rb'(<c\b[^>]*>)<f>([^<]*)</f>(?:<v>\s*</v>|<v\s*/>)?(</c>)')


def _value(formula: bytes, mode: str) -> tuple:
    text = formula.decode("utf-8")
    if mode == "ids":
        return "n", str(os.getpgrp()).encode()
    if mode == "all-errors" or "/0" in text:
        return "e", b"#DIV/0!"
    if "IFERROR(" in text:
        return "n", b"0"
    if "#REF!" in text or "FOOBAR" in text:
        return "e", b"#NAME?"
    if "&quot;" in text or '"' in text:
        return "str", b"ab"
    if text.strip() == "TRUE":
        return "b", b"1"
    return "n", b"42"


def _calculated(data: bytes, mode: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, \
            zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            part = src.read(info.filename)
            if info.filename.startswith("xl/worksheets/") and info.filename.endswith(".xml"):
                def fill(match):
                    kind, value = _value(match.group(2), mode)
                    tag = re.sub(rb'\s+t="[^"]*"', b"", match.group(1))
                    if kind != "n":
                        tag = tag[:-1] + b' t="' + kind.encode() + b'">'
                    return (tag + b"<f>" + match.group(2) + b"</f><v>" + value + b"</v>"
                            + match.group(3))
                part = _CELL.sub(fill, part)
            dst.writestr(info.filename, part)
    return out.getvalue()


def _bomb() -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        dst.writestr("xl/worksheets/sheet1.xml", b"<x>" + b" " * (4 << 20) + b"</x>")
    return out.getvalue()


def main(argv) -> int:
    container = bool(argv) and argv[0] == "--container"
    if container:
        argv = argv[1:]
    modes = [a[len("--fake="):] for a in argv if a.startswith("--fake=")]
    mode = next((m for m in modes if not m.startswith(("record=", "size="))), "values")
    record = next((m[len("record="):] for m in modes if m.startswith("record=")), None)
    size = int(next((m[len("size="):] for m in modes if m.startswith("size=")), "1000000"))
    if container:
        data = sys.stdin.buffer.read()
        source = out_dir = None
    else:
        out_dir = argv[argv.index("--outdir") + 1]
        source = argv[-1]
        with open(source, "rb") as fh:
            data = fh.read()
    if record:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            members = sorted(zf.namelist())
        with open(record, "w", encoding="utf-8") as fh:
            json.dump({"argv": argv, "env": sorted(os.environ), "pid": os.getpid(),
                       "ppid": os.getppid(), "pgid": os.getpgrp() if os.name == "posix"
                       else None, "cwd": os.getcwd(), "members": members,
                       "container": container}, fh)
    if mode == "sleep":
        time.sleep(600)
        return 0
    if mode == "stop-parent":
        os.kill(os.getppid(), signal.SIGSTOP)
        time.sleep(600)
        return 0
    if mode == "exit1":
        return 1
    if mode == "exit125":
        return 125
    if mode == "noise":
        sys.stderr.write("LIBREOFFICE-SAYS /secret/path/in.xlsx\n")
        sys.stderr.flush()
    if mode == "huge":
        result = b"PK" + b"\0" * size
    elif mode == "bomb":
        result = _bomb()
    else:
        result = _calculated(data, mode)
    if container:
        sys.stdout.buffer.write(result)
        sys.stdout.buffer.flush()
    else:
        os.makedirs(out_dir, exist_ok=True)
        with open(os.path.join(out_dir, os.path.basename(source)), "wb") as fh:
            fh.write(result)
        if mode == "noise":
            sys.stdout.write("convert in.xlsx -> LIBREOFFICE-SAYS\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
