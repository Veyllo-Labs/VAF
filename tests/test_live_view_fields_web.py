# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`DeclaredView` and `ServerFrame` from the generated web/lib/wsProtocol.ts, checked by the
app's own TypeScript.

The web UI writes the state types of the frames it rebuilds field by field as
`DeclaredView<'<type>', {...}>` against the declared payload fields (vaf/harness/ws_protocol.py,
`PAYLOAD_FIELDS`: the framework's live views and events and the server's own frames). That
helper is what turns a field the page does not forward into a build error instead of a field
that silently never reaches the window. This test proves the helper refuses each failure shape
and accepts the exact type: a scratch .ts per case beside a copy of the generated file, one
program with the app's strict settings, the diagnostics counted per case. Skipped without node
or web/node_modules/typescript (the pattern of tests/test_step_line_web.py).

Every /ws listener types its frame as `ServerFrame`: a declared type's member has exactly its
declared fields and the routing keys, each optional and untyped (`WireValue`), a declared nested
field its shape or null (`<shape>`) or a list of its shape (`<shape>[]`), and every other
registered type is open. Inside a shape a plain field is a `WireValue` and a nested field is
optional. The `frame_*` cases prove it accepts the reads the page makes and refuses a stray read,
through an alias too, a stray nested key, an unguarded nested read and a head for a type the
registry does not know; the `frame_message*` cases do the same for the list of a chat's
transcript elements (`history_message[]`) and the lists inside an element.

MUTATIONS, each turns the named case red:
- drop the `never` half of DeclaredView in the generated file -> the `extra` cases;
- drop the `{ [K in PayloadField<T>]: unknown }` half -> the `missing` and `optional` cases;
- drop `& { [K in RoutingKey]?: WireValue }` from PayloadFrame -> `frame_exact` (three TS2339);
- make PayloadValue always WireValue -> `frame_nested_stray` and `frame_nested_unguarded`;
- make UndeclaredFrame's `type` a plain `string` -> `frame_unknown_type`, `frame_nested_stray`
  and `frame_nested_unguarded`;
- drop the `| null` of a nested field -> `frame_nested_unguarded` (18048 instead of 18049);
- make the declared fields required -> `frame_nested_unguarded` (18047);
- make a shape's nested fields required in ShapeObject -> `frame_message_nested_unguarded`;
- render a `<shape>[]` reference as one object (ShapeValue without its list branch) ->
  `frame_messages_exact` and `frame_messages_unguarded`;
- make every key of a shape optional -> `tsc` fails at web/components/chat/liveView.ts (TS2322,
  an optional `url` is no `string`), measured with `npx tsc --noEmit -p web`.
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


_FRAME_HEAD = ("import { type ServerFrame } from './wsProtocol';\n"
               "declare function show(x: unknown): void;\n"
               "declare const data: ServerFrame;\n")


def _frame_cases() -> dict:
    """Case name -> (TypeScript source, the diagnostic codes it must give)."""
    exact = (
        "show(data.sessionId); show(data.roomId);\n"
        "if (data.type === 'chat_wait') {\n"
        "    show(data.position); show(data.eta_ms); show(data.waited_ms); show(data.more);\n"
        "    show(data.sessionId);\n"
        "}\n"
        "if (data.type === 'history_update') {\n"
        "    show(data.chatWait?.position); show(data.chatWait?.eta_ms); show(data.chatWait?.more);\n"
        "    show(data.messages); show(data.autoLoad);\n"
        "}\n"
        "if (data.type === 'error') { show(data.code); show(data.command); show(data.message); }\n"
        "let parsed: ServerFrame;\n"
        "parsed = JSON.parse('{}');\n"
        "show(parsed);\n")
    cases = {
        "frame_exact": (exact, []),
        "frame_stray": ("if (data.type === 'chat_wait') { show(data.waited); }\n", [2339]),
        "frame_alias": ("if (data.type === 'chat_wait') { const d = data; show(d.waited); }\n",
                        [2339]),
        "frame_nested_stray": ("if (data.type === 'history_update') "
                               "{ show(data.chatWait?.waited_ms); }\n", [2339]),
        "frame_nested_unguarded": ("if (data.type === 'history_update') "
                                   "{ show(data.chatWait.position); }\n", [18049]),
        "frame_unknown_type": ("if (data.type === 'no_such_frame') { show(data); }\n", [2367]),
        # The transcript's elements: a list of `history_message`, each with optional lists of
        # `history_image` and `history_file`.
        "frame_messages_exact": ("if (data.type === 'history_update') { (data.messages ?? [])"
                                 ".map(m => show([m.role, m.images?.[0].url, "
                                 "m.files?.[0].toolId])); }\n", []),
        "frame_messages_unguarded": ("if (data.type === 'history_update') "
                                     "{ show(data.messages.length); }\n", [18048]),
        "frame_message_stray": ("if (data.type === 'history_update') "
                                "{ show(data.messages?.[0].wrong); }\n", [2339]),
        "frame_message_nested_unguarded": ("if (data.type === 'history_update') "
                                           "{ (data.messages ?? []).map(m => show(m.images.length)); }\n",
                                           [18048]),
        "frame_message_nested_stray": ("if (data.type === 'history_update') "
                                       "{ show(data.messages?.[0].files?.[0].wrong); }\n",
                                       [2339]),
    }
    return {name: (_FRAME_HEAD + body, codes) for name, (body, codes) in cases.items()}


@pytest.fixture(scope="module")
def diagnostics(tmp_path_factory) -> dict:
    if shutil.which("node") is None or not _TS.is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")
    folder = tmp_path_factory.mktemp("declared_view")
    shutil.copyfile(PROTOCOL, folder / "wsProtocol.ts")
    files = []
    sources = dict(_cases())
    sources.update({name: source for name, (source, _codes) in _frame_cases().items()})
    for name, source in sources.items():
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


@pytest.mark.parametrize("name", sorted(_frame_cases()))
def test_the_frame_type_accepts_and_refuses(diagnostics, name) -> None:
    """`frame_exact` and `frame_messages_exact` compile; each other case gives exactly its one
    diagnostic: a stray read (TS2339, also through an alias, in a nested object and in an
    element of a list), an unguarded read of a nested object that may be null (TS18049) or of a
    list that may be absent (TS18048), a head for an unregistered type (TS2367)."""
    expected = _frame_cases()[name][1]
    assert diagnostics[f"{name}.ts"] == expected, diagnostics[f"{name}.ts"]
