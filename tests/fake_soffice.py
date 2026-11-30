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
process's group id), ``dates`` (46037 for a formula holding ``DATE(`` and ``1E+301`` for
one holding ``1E+300``, the numbers LibreOffice writes whatever the cell's format),
``grandchild`` (starts a process of its own in its group, writes that process's id to
``<record>.grandchild``, then never answers), ``orphan`` (the same process, then answers and
exits as usual), ``stop-parent`` (stops its whole process group, the worker that started it
included, then waits: behind a venv launcher its parent is the launcher, not the worker),
``all-errors`` (every value ``#DIV/0!``) and ``record=<path>`` (writes what it got there as
JSON: the arguments, the environment's names, its ids, its working directory, the
temporary folders it was given and the members of the copy; and the copy itself to
``<path>.copy``).
"""
import io
import json
import os
import re
import signal
import sys
import time
import zipfile

# A formula cell without a value: its f with text, or a shared formula's follower (no text).
_CELL = re.compile(rb'(<c\b[^>]*>)(<f\b[^>]*?/>|<f\b[^>]*>([^<]*)</f>)'
                   rb'(?:<v>\s*</v>|<v\s*/>)?(</c>)')


def _value(formula: bytes, mode: str) -> tuple:
    text = formula.decode("utf-8")
    if mode == "ids":
        return "n", str(os.getpgrp()).encode()
    if mode == "dates" and "DATE(" in text:
        return "n", b"46037"
    if mode == "dates" and "1E+300" in text:
        return "n", b"1E+301"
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
            if info.filename.endswith(".xml") and b"<sheetData" in part:
                def fill(match):
                    kind, value = _value(match.group(3) or b"", mode)
                    tag = re.sub(rb'\s+t="[^"]*"', b"", match.group(1))
                    if kind != "n":
                        tag = tag[:-1] + b' t="' + kind.encode() + b'">'
                    return tag + match.group(2) + b"<v>" + value + b"</v>" + match.group(4)
                part = _CELL.sub(fill, part)
            dst.writestr(info.filename, part)
    return out.getvalue()


def _ancestors() -> list:
    """This process's parent and the parents above it, up to four (Linux: from /proc)."""
    found, pid = [], os.getppid()
    for _ in range(4):
        found.append(pid)
        try:
            with open(f"/proc/{pid}/stat", encoding="ascii") as fh:
                pid = int(fh.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    return found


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
        with open(record + ".copy", "wb") as fh:
            fh.write(data)
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            members = sorted(zf.namelist())
        with open(record, "w", encoding="utf-8") as fh:
            json.dump({"argv": argv, "env": sorted(os.environ), "pid": os.getpid(),
                       "ppid": os.getppid(), "pgid": os.getpgrp() if os.name == "posix"
                       else None, "cwd": os.getcwd(), "members": members,
                       "tmp": {key: os.environ.get(key) for key in ("TMPDIR", "TMP", "TEMP")},
                       "sid": os.getsid(0) if os.name == "posix" else None,
                       "ancestors": _ancestors(),
                       "container": container}, fh)
    if mode == "sleep":
        time.sleep(600)
        return 0
    if mode in ("grandchild", "orphan"):
        import subprocess
        child = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(600)"])
        with open(record + ".grandchild", "w", encoding="ascii") as fh:
            fh.write(str(child.pid))
        if mode == "grandchild":
            time.sleep(600)
            return 0
    if mode == "stop-parent":
        os.killpg(os.getpgrp(), signal.SIGSTOP)
        time.sleep(600)
        return 0
    if mode == "exit1":
        return 1
    if mode == "exit125":
        return 125
    if mode == "noise":
        sys.stderr.write("LIBREOFFICE-SAYS /secret/path/in.xlsx\n")
        sys.stderr.flush()
    convert = argv[argv.index("--convert-to") + 1] if "--convert-to" in argv else "xlsx"
    if mode == "huge":
        result = b"PK" + b"\0" * size
    elif convert.startswith("pdf"):
        result = b"%PDF-1.4 fake\n"
    elif mode == "bomb":
        result = _bomb()
    else:
        result = _calculated(data, mode)
    if container:
        sys.stdout.buffer.write(result)
        sys.stdout.buffer.flush()
    else:
        os.makedirs(out_dir, exist_ok=True)
        made = os.path.splitext(os.path.basename(source))[0] + "." + convert.split(":")[0]
        with open(os.path.join(out_dir, made), "wb") as fh:
            fh.write(result)
        if mode == "noise":
            sys.stdout.write("convert in.xlsx -> LIBREOFFICE-SAYS\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
