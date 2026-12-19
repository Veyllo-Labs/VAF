# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The browser's half of the step line (web/lib/stepLine.ts): which narration speakers the
chat's live step line shows, and the label and text of a line it shows.

The speakers are the registry's (`vaf.harness.ws_protocol.STEP_LIST_SOURCE_WORDS`), generated
into web/lib/wsProtocol.ts. The web's REAL code is transpiled with the app's own TypeScript and
run in node (the pattern of tests/test_working_shots_web.py), with `./wsProtocol` resolved to
the generated file; skipped without node. Python's rule, `any(w in s for w in words)`, is the
oracle for `isStepListSource`, over every literal speaker VAF names and over seeded random
strings; `VAF_FUZZ_DRAWS` raises the draw count outside the suite.

MUTATIONS, each turns the named test red:
- `some` -> `every` in isStepListSource -> test_every_speaker_vaf_names_is_classified_as_python_does;
- drop a word in stepLine.ts by filtering the list -> the same test;
- always return the default in stepLineParts -> test_the_label_and_the_text_of_a_line;
- replace the scan with /^([^:|]*?)\\s*[:|]\\s*/ -> test_a_long_line_without_a_separator_is_linear;
- drop the shape test in isStepSpeaker -> test_the_label_and_the_text_of_a_line (the attachment rows);
- bound 24 -> test_every_speaker_vaf_names_is_classified_as_python_does;
- change the registry without --write -> test_the_generated_list_is_the_registry.
"""
import ast
import json
import os
import random
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from vaf.harness.ws_protocol import STEP_LIST_SOURCE_WORDS

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "web" / "lib" / "stepLine.ts"
PROTOCOL = ROOT / "web" / "lib" / "wsProtocol.ts"
_TS = ROOT / "web" / "node_modules" / "typescript"

# Loads stepLine.ts with `./wsProtocol` mapped to the transpiled generated file, then runs a
# JavaScript body against its exports (`m`) and the JSON input (`input`), printing the result.
_LOADER = (
    "const ts = require(process.argv[1]);"
    "const fs = require('fs');"
    "const load = (file, req) => {"
    " const js = ts.transpileModule(fs.readFileSync(file, 'utf8'), {compilerOptions:"
    " {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2019}}).outputText;"
    " const m = {exports: {}}; new Function('module', 'exports', 'require', js)(m, m.exports, req);"
    " return m.exports; };"
    "const proto = load(process.argv[3], () => { throw new Error('wsProtocol imports nothing'); });"
    "const m = load(process.argv[2], (name) => {"
    " if (name === './wsProtocol') return proto; throw new Error('unexpected import ' + name); });"
    "const input = JSON.parse(fs.readFileSync(0, 'utf8'));"
    "const r = new Function('m', 'input', process.argv[4])(m, input);"
    "process.stdout.write(JSON.stringify(r === undefined ? null : r));"
)


def _node(body: str, data=None):
    if shutil.which("node") is None or not _TS.is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")
    out = subprocess.run(["node", "-e", _LOADER, str(_TS), str(MODULE), str(PROTOCOL), body],
                         input=json.dumps(data), capture_output=True, text=True,
                         encoding="utf-8", check=True, timeout=120).stdout
    return json.loads(out)


def _python_rule(source: str) -> bool:
    return any(word in source for word in STEP_LIST_SOURCE_WORDS)


def _js_length(text: str) -> int:
    """A string's `length` in JavaScript: UTF-16 code units, so an emoji counts two."""
    return len(text.encode("utf-16-le")) // 2


_SPEAKER_SHAPE = re.compile(r"[A-Za-z][A-Za-z0-9 /-]*")


def _python_speaker(head: str, bound: int) -> bool:
    """The page's rule for a head before a separator (`isStepSpeaker`), written again here: a
    speaker's shape, at most `bound` UTF-16 units, and a registered word."""
    return (_js_length(head) <= bound and _SPEAKER_SHAPE.fullmatch(head) is not None
            and _python_rule(head))


# The receivers of the terminal's narration calls (`UI.event(...)` and its wrappers).
_RECEIVERS = frozenset({"UI", "_UI", "UI_Class", "Narration", "tui"})
_WRAPPERS = {"error": "Error", "success": "Success", "warning": "Warning", "info": "Info"}


def _speakers_vaf_names():
    """Every literal speaker under vaf/: `narrate("X", ...)`, `UI.event("X", ...)` on the
    narration receivers, and the four wrappers' own sources."""
    found = set()
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_bytes())):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            literal = (node.args and isinstance(node.args[0], ast.Constant)
                       and isinstance(node.args[0].value, str))
            if isinstance(func, ast.Name) and func.id == "narrate" and literal:
                found.add(node.args[0].value)
            elif (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
                  and func.value.id in _RECEIVERS):
                if func.attr == "event" and literal:
                    found.add(node.args[0].value)
                elif func.attr in _WRAPPERS:
                    found.add(_WRAPPERS[func.attr])
    # The source as `narrate` stores it: `|` and the outer whitespace removed.
    return sorted({s.replace("|", "").strip() for s in found})


def test_the_generated_list_is_the_registry():
    """The TypeScript list the page reads is the registry's, word for word and in order."""
    text = PROTOCOL.read_bytes().decode("ascii")
    block = re.search(r"export const STEP_LIST_SOURCE_WORDS = \[\n(.*?)\n\] as const;", text, re.S)
    assert block is not None, "web/lib/wsProtocol.ts carries no STEP_LIST_SOURCE_WORDS"
    words = re.findall(r"^    '([^']*)',$", block.group(1), re.M)
    assert words == list(STEP_LIST_SOURCE_WORDS)
    assert _node("return m.isStepListSource('Whare Wananga');") is True


def test_every_speaker_vaf_names_is_classified_as_python_does():
    """Over every literal speaker VAF names (65 when this was written): node agrees with the
    Python rule. Whare Wananga is a step speaker now; the terminal's own speakers stay out."""
    speakers = _speakers_vaf_names()
    assert len(speakers) >= 60, f"the speaker walk found only {len(speakers)}"
    assert "Whare Wananga" in speakers and "Context" in speakers
    got = _node("return input.map((s) => m.isStepListSource(s));", speakers)
    assert dict(zip(speakers, got)) == {s: _python_rule(s) for s in speakers}
    fixed = ["Whare Wananga", "Error", "Warning", "Success", "Context", "Debug", "Step 3/4",
             "Document Agent", "Sub-Agent", "Router Debug", "Info"]
    assert _node("return input.map((s) => m.isStepListSource(s));", fixed) == [
        True, False, False, False, False, False, True, True, True, True, True]
    # Every speaker the step list takes is speaker-shaped and fits the label's bound, which is
    # the terminal's speaker column. MUTATION: bound 24 in stepLine.ts - red.
    from vaf.cli.tui import NARRATION_SOURCE_WIDTH
    bound = _node("return m.MAX_SPEAKER_LENGTH;")
    assert bound == NARRATION_SOURCE_WIDTH
    step_speakers = [s for s in speakers if _python_rule(s)]
    got = _node("return input.map((s) => m.isStepSpeaker(s));", step_speakers)
    assert dict(zip(step_speakers, got)) == {s: True for s in step_speakers}


_TABLE = [
    ("Whare Wananga: read_file failed", {"source": "Whare Wananga", "text": "read_file failed"}),
    ("Step 1/2: run", {"source": "Step 1/2", "text": "run"}),
    ("Router Debug: x", {"source": "Router Debug", "text": "x"}),
    ("Document Agent: y", {"source": "Document Agent", "text": "y"}),
    ("System: RAG: 2 hit(s)", {"source": "System", "text": "RAG: 2 hit(s)"}),
    ("Error: z", {"source": "System", "text": "Error: z"}),
    ("no separator here", {"source": "System", "text": "no separator here"}),
    ("Router | routed to web_search", {"source": "Router", "text": "routed to web_search"}),
    ("Info:   spaced", {"source": "Info", "text": "spaced"}),
    ("", {"source": "System", "text": ""}),
    (": nothing before", {"source": "System", "text": ": nothing before"}),
    # A long head is another row's sentence, not a speaker, even with a word in it.
    ("Attachment System-Info-export-2026-final-version.pdf (120 MB): too large",
     {"source": "System",
      "text": "Attachment System-Info-export-2026-final-version.pdf (120 MB): too large"}),
    # The bound is the terminal's speaker column, 14: at it the head names the speaker, one
    # past it does not.
    ("Router " + "x" * 7 + ": at the bound", {"source": "Router " + "x" * 7, "text": "at the bound"}),
    ("Router " + "x" * 8 + ": past it", {"source": "System", "text": "Router " + "x" * 8 + ": past it"}),
    # Found by the fuzz at 20 000 draws (24 code points, 25 UTF-16 units): never a speaker.
    ("RouterFoundSmart Search\U0001F600| | Response",
     {"source": "System", "text": "RouterFoundSmart Search\U0001F600| | Response"}),
    # An attachment the page refused (page.tsx stores `<warning sign> <name> (<n> MB): ...`):
    # a file name with a registered word in it is no speaker, short or not.
    ("\u26a0\ufe0f Info.pdf (120 MB): x", {"source": "System", "text": "\u26a0\ufe0f Info.pdf (120 MB): x"}),
    ("System-Info.pdf (120 MB): x", {"source": "System", "text": "System-Info.pdf (120 MB): x"}),
    ("Agent-Notes.pdf (110 MB), Router.zip (130 MB): x",
     {"source": "System", "text": "Agent-Notes.pdf (110 MB), Router.zip (130 MB): x"}),
    ("Info.pdf: x", {"source": "System", "text": "Info.pdf: x"}),
    ("1 Agent: x", {"source": "System", "text": "1 Agent: x"}),
]


def test_the_label_and_the_text_of_a_line():
    got = _node("return input.map((s) => m.stepLineParts(s));", [c for c, _ in _TABLE])
    assert got == [want for _, want in _TABLE]


def test_a_long_line_without_a_separator_is_linear():
    """200 000 whitespace characters with no separator return in under a second (a
    backtracking pattern is quadratic here)."""
    body = ("const s = ' '.repeat(200000) + 'x'; const t = Date.now();"
            " const r = m.stepLineParts(s); return [Date.now() - t, r.source, r.text.length];")
    ms, source, length = _node(body)
    assert source == "System" and length == 200001
    assert ms < 1000, f"{ms} ms"


_PIECES = [":", "|", ": ", " | ", " ", "\t", "\n", "\u00a0", "\u200b", "\u202e", "\u4f60\u597d",
           "\U0001F600", "Step 3/4", "", "x", "said"] + list(STEP_LIST_SOURCE_WORDS)


def _draw(rng, speakers):
    parts = [rng.choice(_PIECES + speakers) for _ in range(rng.randint(0, 8))]
    return "".join(parts)


def test_step_line_parts_and_the_classifier_fuzz():
    """Seeded random strings from separators, whitespace, the registered words, every speaker
    VAF names, CJK, an emoji and control marks. Oracles: `isStepListSource` equals the Python
    rule; `stepLineParts` never throws, its text is a suffix of the input, a named source is
    the trimmed head before the first separator and a step speaker, and a line built as
    `<step speaker>: <text>` comes back as exactly that pair."""
    speakers = _speakers_vaf_names()
    rng = random.Random(633)
    draws = int(os.environ.get("VAF_FUZZ_DRAWS") or 300)
    free = [s for s in speakers if _python_rule(s) and ":" not in s and "|" not in s]
    inputs, built = [], []
    for _ in range(draws):
        inputs.append(_draw(rng, speakers))
        speaker, text = rng.choice(free), _draw(rng, speakers)
        built.append((speaker, text))
    body = ("return {cls: input.a.map((s) => m.isStepListSource(s)),"
            " parts: input.a.map((s) => m.stepLineParts(s)),"
            " built: input.b.map((s) => m.stepLineParts(s))};")
    out = _node(body, {"a": inputs, "b": [f"{s}: {t}" for s, t in built]})
    bound = _node("return m.MAX_SPEAKER_LENGTH;")
    mismatches = []
    for s, cls, parts in zip(inputs, out["cls"], out["parts"]):
        if cls != _python_rule(s):
            mismatches.append(("classify", s))
        if not s.endswith(parts["text"]):
            mismatches.append(("suffix", s, parts))
        cuts = [i for i in (s.find(":"), s.find("|")) if i != -1]
        head = s[:min(cuts)].strip() if cuts else None
        named = bool(head) and _python_speaker(head, bound)
        if named:
            if parts != {"source": head, "text": s[min(cuts) + 1:].lstrip()}:
                mismatches.append(("named", s, parts))
        elif parts != {"source": "System", "text": s}:
            mismatches.append(("default", s, parts))
    for (speaker, text), parts in zip(built, out["built"]):
        if parts != {"source": speaker, "text": text.lstrip()}:
            mismatches.append(("built", speaker, text, parts))
    assert mismatches == [], mismatches[:5]

