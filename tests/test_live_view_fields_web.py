# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`DeclaredView` from the generated web/lib/wsProtocol.ts, checked by the app's own TypeScript.

The web UI writes the state types of the frames it rebuilds field by field as
`DeclaredView<'<type>', {...}>` against the declared payload fields (vaf/harness/ws_protocol.py,
`PAYLOAD_FIELDS`: the framework's live views and events and the server's own frames). That
helper is what turns a field the page does not forward into a build error instead of a field
that silently never reaches the window. This test proves the helper refuses each failure shape
and accepts the exact type: a scratch .ts per case beside a copy of the generated file, one
program with the app's strict settings, the diagnostics counted per case. Skipped without node
or web/node_modules/typescript (the pattern of tests/test_step_line_web.py).

MUTATIONS, each turns the named case red:
- drop the `never` half of DeclaredView in the generated file -> the `extra` cases;
- drop the `{ [K in PayloadField<T>]: unknown }` half -> the `missing` and `optional` cases.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROTOCOL = ROOT / "web" / "lib" / "wsProtocol.ts"
_TS = ROOT / "web" / "node_modules" / "typescript"

# One program over every case file; prints {file name: [diagnostic codes]}.
_CHECK = (
    "const ts = require(process.argv[1]);"
    "const path = require('path');"
    "const files = JSON.parse(process.argv[2]);"
    "const program = ts.createProgram(files, {strict: true, noEmit: true, skipLibCheck: true,"
    " target: ts.ScriptTarget.ES2019, module: ts.ModuleKind.ESNext,"
    " moduleResolution: ts.ModuleResolutionKind.Bundler});"
    "const out = {};"
    "for (const f of files) out[path.basename(f)] = [];"
    "for (const d of ts.getPreEmitDiagnostics(program)) {"
    " const name = d.file ? path.basename(d.file.fileName) : '<global>';"
    " (out[name] = out[name] || []).push(d.code); }"
    "process.stdout.write(JSON.stringify(out));"
)

_LEARN = "docName: string; docTag: string | undefined; batch: number; batchesTotal: number; phase: string"
_CODER = ("fileTree: unknown[]; git: object; diffs: Record<string, string>; tasks: unknown[]; "
          "loop: number; taskProgress: string; linterOk: boolean; projectName: string; "
          "projectPath: string; activity: string; guards: unknown[]; phases: unknown[]")
_CODER_LITERAL = ("fileTree: [], git: {}, diffs: {}, tasks: [], loop: 0, taskProgress: '', "
                  "linterOk: true, projectName: '', projectPath: '', guards: [], phases: []")


def _cases() -> dict:
    """Case name -> TypeScript source. `exact_*` must compile; every other case must fail
    with exactly one diagnostic."""
    head = "import { type DeclaredView } from './wsProtocol';\n"
    cases = {}
    for kind, fields, drop, literal in (
            ("learn_state", _LEARN, "docTag: string | undefined; ",
             "docName: '', batch: 0, batchesTotal: 0, phase: 'learning'"),
            ("coder_state", _CODER, "diffs: Record<string, string>; ", _CODER_LITERAL)):
        short = kind.split("_")[0]
        cases[f"exact_{short}"] = (
            f"export type V = DeclaredView<'{kind}', {{ {fields} }}>;\n"
            "type State = { view: V | null; other: number };\n"
            "declare function setState(update: (prev: State) => State): void;\n"
            "setState(prev => ({ ...prev, view: prev.view }));\n")
        cases[f"missing_{short}"] = (
            f"export type V = DeclaredView<'{kind}', {{ {fields.replace(drop, '')} }}>;\n")
        optional = drop.replace(":", "?:", 1)
        cases[f"optional_{short}"] = (
            f"export type V = DeclaredView<'{kind}', {{ {fields.replace(drop, optional)} }}>;\n")
        cases[f"extra_{short}"] = (
            f"export type V = DeclaredView<'{kind}', {{ {fields}; elapsed: number }}>;\n")
        # The dropped-field bug itself: a state setter's literal that leaves a field out.
        cases[f"setter_{short}"] = (
            f"export type V = DeclaredView<'{kind}', {{ {fields} }}>;\n"
            "type State = { view: V | null; other: number };\n"
            "declare function setState(update: (prev: State) => State): void;\n"
            f"setState(prev => ({{ ...prev, view: {{ {literal} }} }}));\n")
    return {name: head + body for name, body in cases.items()}


@pytest.fixture(scope="module")
def diagnostics(tmp_path_factory) -> dict:
    if shutil.which("node") is None or not _TS.is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")
    folder = tmp_path_factory.mktemp("declared_view")
    shutil.copyfile(PROTOCOL, folder / "wsProtocol.ts")
    files = []
    for name, source in _cases().items():
        path = folder / f"{name}.ts"
        path.write_bytes(source.encode("utf-8"))
        files.append(str(path))
    out = subprocess.run(["node", "-e", _CHECK, str(_TS), json.dumps(files)],
                         capture_output=True, text=True, encoding="utf-8", check=True,
                         timeout=180).stdout
    return json.loads(out)


def test_the_generated_file_compiles_alone(diagnostics) -> None:
    assert diagnostics.get("wsProtocol.ts", []) == []
    assert diagnostics.get("<global>", []) == []


@pytest.mark.parametrize("name", ["exact_learn", "exact_coder"])
def test_the_exact_state_type_compiles(diagnostics, name) -> None:
    assert diagnostics[f"{name}.ts"] == []


@pytest.mark.parametrize("name", ["missing_learn", "missing_coder", "optional_learn",
                                  "optional_coder", "extra_learn", "extra_coder"])
def test_a_state_type_off_the_declaration_fails(diagnostics, name) -> None:
    """A missing, an optional and an extra field: each is one TS2344 (the type argument does
    not satisfy DeclaredView's constraint)."""
    assert diagnostics[f"{name}.ts"] == [2344], diagnostics[f"{name}.ts"]


@pytest.mark.parametrize("name", ["setter_learn", "setter_coder"])
def test_a_setter_literal_that_drops_a_field_fails(diagnostics, name) -> None:
    """The bug class itself: the page rebuilds a view in a setState literal, and leaving a
    declared field out of it is a compile error."""
    codes = diagnostics[f"{name}.ts"]
    assert len(codes) == 1 and codes[0] in (2322, 2345, 2741), codes
