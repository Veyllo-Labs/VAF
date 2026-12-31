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
declared fields and the routing keys, each optional, a plain field typed by its declared value
type (`PayloadValueTypes`) and a routing key a `WireValue`, a declared nested field its shape or
null (`<shape>`) or a list of its shape (`<shape>[]`), and every other registered type is open.
An object of a shape (`ShapeObject`) has each field as `ShapeValueTypes` writes it, optional
exactly where the declaration ends in `?`. The `frame_*` cases prove it accepts the reads the page
makes and refuses a stray read, through an alias too, a stray nested key, an unguarded nested read
and a head for a type the registry does not know; the `frame_message*` cases do the same for the
list of a chat's transcript elements (`history_message[]`) and the lists inside an element.

MUTATIONS, each turns the named case red:
- drop the `never` half of DeclaredView in the generated file -> the `extra` cases;
- drop the `{ [K in PayloadField<T>]: unknown }` half -> the `missing` and `optional` cases;
- drop `& { [K in RoutingKey]?: WireValue }` from PayloadFrame -> `frame_exact` (three TS2339);
- make PayloadValue always WireValue -> `frame_nested_stray` and `frame_nested_unguarded`;
- make UndeclaredFrame's `type` a plain `string` -> `frame_unknown_type`, `frame_nested_stray`
  and `frame_nested_unguarded`;
- drop the `| null` of a nested field -> `frame_nested_unguarded` (18048 instead of 18049);
- make the declared fields required -> `frame_nested_unguarded` (18047);
- make every field of ShapeObject required (`-?`) -> `frame_message_nested_unguarded`, the four
  `presence_*` cases that read a field VAF may leave out, `presence_drive_disk` and
  `shape_assign_requires`;
- render a `<shape>[]` reference as one object (ShapeValue without its list branch) ->
  `frame_messages_exact` and `frame_messages_unguarded`;
- make every field of ShapeObject optional (`?`) -> `presence_git_commits`, `presence_always`,
  `view_list_always`, `view_element_exact` and `shape_assign`;
- drop the missing-key half of DeclaredShape (`{ [K in Exclude<ShapeField<N>, keyof S>]: never }`)
  -> `shape_missing`;
- drop its `never` half for a stray key -> `shape_extra`;
- render every value type as `WireValue` -> the four `value_*` error cases and
  `value_shape_wrong`;
- drop the `| null` of a value type -> `value_null`;
- render a literal union as `string` -> `value_literal`;
- declare `fileTree`, `git` and `entries` as `list` and `dict` again (vaf/core/progress.py) and
  regenerate -> `view_element_stray`, `view_object_stray`, `view_object_unguarded` and
  `view_element_wrong_type`.

The `value_*` cases prove a declared value is read as its type: a number read as text or with a
text method, a value that may be null read as a plain number and a status VAF never sends each
fail to compile (TS2322, TS2339, TS2322, TS2367), and a read on an undeclared frame stays open.

The `view_*` cases do the same for the objects inside a live view: a key VAF does not send, in a
list's element or in one object (TS2339), an unguarded read of an object that may be null
(TS18049), a number read as text, a count of hits that may be null read as a number (TS2322) and a
drive kind VAF never sends (TS2367); a list every builder builds is read without a guard.

The `presence_*` cases prove what a trailing `?` in a shape's table does: a drive's `connected`, a
room line's `verdict` (TS2322) and a history message's `toolId` or a room's `votes` (TS18048) are
refused where they are read as always there, the disk drive VAF sends without `connected` is a
`librarian_drive`, and a `coder_git` without its `commits` is none (TS2741).

The last test renders the Sub-Agent window itself, with React's server renderer.

`DeclaredShape<'<shape>', {...}>` types an object the page stores whole (the room view and its
parts): exactly the shape's fields, each optional or not as the page needs. The `shape_*` cases
prove a missing and a stray field are refused (TS2344), the exact and the all-optional type
compile, and a received `ShapeObject<'room_view'>` assigns into a declared state whose object
fields allow null, and not into one whose object field does not, nor into one that calls a field
always there that VAF may leave out (TS2322).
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

_LEARN = "docId: string; docName: string; docTag: string | undefined; batch: number; batchesTotal: number; phase: string"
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
             "docId: '', docName: '', batch: 0, batchesTotal: 0, phase: 'learning'"),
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


def _value_cases() -> dict:
    """Case name -> (TypeScript source, the diagnostic codes it must give)."""
    exact = (
        "if (data.type === 'coder_state') {\n"
        "    const loop: number | undefined = data.loop;\n"
        "    const activity: string | undefined = data.activity;\n"
        "    const ok: boolean | undefined = data.linterOk;\n"
        "    const tasks: unknown[] | undefined = data.tasks;\n"
        "    show([loop, activity, ok, tasks]);\n"
        "}\n"
        "if (data.type === 'chat_wait') { const eta: number | null | undefined = data.eta_ms; "
        "show(eta); }\n"
        "if (data.type === 'workflow_update') {\n"
        "    const s: 'failed' | 'running' | 'skipped' | 'success' | undefined = data.status;\n"
        "    show(s);\n"
        "}\n"
        "if (data.type === 'history_update') { const more: boolean | undefined = "
        "data.chatWait?.more; show(more); }\n")
    cases = {
        "value_exact": (exact, []),
        "value_wrong_method": ("if (data.type === 'coder_state') "
                               "{ show(data.loop?.toUpperCase()); }\n", [2339]),
        "value_wrong_assign": ("if (data.type === 'coder_state') "
                               "{ const s: string | undefined = data.loop; show(s); }\n", [2322]),
        "value_null": ("if (data.type === 'chat_wait') "
                       "{ const e: number | undefined = data.eta_ms; show(e); }\n", [2322]),
        "value_literal": ("if (data.type === 'workflow_update') "
                          "{ show(data.status === 'completed'); }\n", [2367]),
        "value_shape_wrong": ("if (data.type === 'history_update') { (data.messages ?? [])"
                              ".map(m => { const r: string | undefined = m.round; show(r); }); }\n",
                              [2322]),
        "undeclared_open": ("if (data.type === 'error') "
                            "{ const x: number = data.message; show(x.toFixed()); }\n", []),
    }
    return {name: (_FRAME_HEAD + body, codes) for name, (body, codes) in cases.items()}


def _view_cases() -> dict:
    """Case name -> (TypeScript source, the diagnostic codes it must give)."""
    def of(kind: str, body: str) -> str:
        return f"if (data.type === '{kind}') {{ {body} }}\n"

    cases = {
        "view_element_exact": (
            of("coder_state", "show([data.git?.commits?.[0]?.sha, data.guards?.[0]?.loop]); "
               "(data.tasks ?? []).map(t => { const title: string = t.title; show(title); });"),
            []),
        "view_element_stray": (
            of("coder_state", "(data.fileTree ?? []).map(x => show(x.bytes));")
            + of("librarian_state", "(data.entries ?? []).map(e => show(e.gd));"), [2339, 2339]),
        "view_object_stray": (of("coder_state", "show(data.git?.head);"), [2339]),
        "view_object_unguarded": (
            of("coder_state", "show(data.git.branch);"), [18049]),
        "view_list_always": (of("coder_state", "show(data.git?.commits.length);"), []),
        "view_element_wrong_type": (
            of("librarian_state", "(data.entries ?? []).map(e => "
               "{ const s: string = e.sizeBytes; show(s); });"), [2322]),
        "view_object_null": (
            of("librarian_state", "if (data.search) "
               "{ const n: number = data.search.hits; show(n); }"), [2322]),
        "view_element_literal": (
            of("librarian_state", "(data.drives ?? []).map(d => show(d.kind === 'usb'));"),
            [2367]),
    }
    return {name: (_FRAME_HEAD + body, codes) for name, (body, codes) in cases.items()}


def _presence_cases() -> dict:
    """Case name -> (TypeScript source, the diagnostic codes it must give)."""
    head = ("import { type ShapeObject } from './wsProtocol';\n"
            "declare function show(x: unknown): void;\n"
            "declare const d: ShapeObject<'librarian_drive'>;\n"
            "declare const l: ShapeObject<'room_line'>;\n"
            "declare const m: ShapeObject<'history_message'>;\n"
            "declare const r: ShapeObject<'room_view'>;\n")
    cases = {
        "presence_drive": ("const c: boolean = d.connected; show(c);\n", [2322]),
        "presence_line": ("const v: string = l.verdict; show(v);\n", [2322]),
        "presence_message": ("show(m.toolId.length);\n", [18048]),
        "presence_votes": ("show(r.votes.length);\n", [18048]),
        "presence_always": ("const k: string = l.text; show([k, r.members_list.length, "
                            "m.role.length, r.votes?.[0].ballots.length]);\n", []),
        "presence_drive_disk": (
            "export const disk: ShapeObject<'librarian_drive'> = "
            "{ name: '/', kind: 'disk', usedBytes: 1, totalBytes: 2 };\n", []),
        "presence_git_commits": (
            "export const git: ShapeObject<'coder_git'> = { branch: 'main', dirty: 0 };\n",
            [2741]),
    }
    return {name: (head + body, codes) for name, (body, codes) in cases.items()}


def _view_type(invited: str) -> str:
    """A state type of the whole room object, its two object fields typed by declared shapes."""
    from vaf.harness.ws_protocol import PAYLOAD_SHAPES, SHAPE_NESTED

    fields = []
    for field in sorted(PAYLOAD_SHAPES["room_view"]):
        ref = SHAPE_NESTED["room_view"].get(field, "")
        if field == "invited":
            fields.append(f"invited?: {invited}")
        elif field == "appRoom":
            fields.append("appRoom?: App | null")
        elif ref.endswith("[]"):
            fields.append(f"{field}?: unknown[]")
        else:
            fields.append(f"{field}?: unknown")
    return ("type Inv = DeclaredShape<'room_invited', { by: string; expiresAt: number; "
            "invitationId: string }>;\n"
            "type App = DeclaredShape<'app_room_state', { devices?: number; connected?: boolean; "
            "canWrite?: boolean; reason?: string; agentName?: string; handle?: string; "
            "sessions?: string[] }>;\n"
            f"type View = DeclaredShape<'room_view', {{ {'; '.join(fields)} }}>;\n"
            "declare const received: ShapeObject<'room_view'>;\n"
            "export const state: { room: View } = { room: received };\n")


def _shape_cases() -> dict:
    """Case name -> (TypeScript source, the diagnostic codes it must give)."""
    head = "import { type DeclaredShape, type ShapeObject } from './wsProtocol';\n"
    cases = {
        "shape_exact": ("export type B = DeclaredShape<'room_ballot', "
                        "{ label: string; choice: string }>;\n", []),
        "shape_optional": ("export type B = DeclaredShape<'room_ballot', "
                           "{ label?: string; choice?: string }>;\n", []),
        "shape_missing": ("export type B = DeclaredShape<'room_ballot', { label: string }>;\n",
                          [2344]),
        "shape_extra": ("export type B = DeclaredShape<'room_ballot', "
                        "{ label: string; choice: string; extra?: string }>;\n", [2344]),
        "shape_assign": (_view_type("Inv | null"), []),
        "shape_assign_no_null": (_view_type("Inv"), [2322]),
        "shape_assign_requires": (
            "type File = DeclaredShape<'history_file', { name: string; path: string; "
            "purpose: string; toolId?: string }>;\n"
            "declare const received: ShapeObject<'history_file'>;\n"
            "export const file: File = received;\n", [2322]),
    }
    return {name: (head + body, codes) for name, (body, codes) in cases.items()}


@pytest.fixture(scope="module")
def diagnostics(tmp_path_factory) -> dict:
    if shutil.which("node") is None or not _TS.is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")
    folder = tmp_path_factory.mktemp("declared_view")
    shutil.copyfile(PROTOCOL, folder / "wsProtocol.ts")
    files = []
    sources = dict(_cases())
    sources.update({name: source for name, (source, _codes) in _frame_cases().items()})
    sources.update({name: source for name, (source, _codes) in _shape_cases().items()})
    sources.update({name: source for name, (source, _codes) in _value_cases().items()})
    sources.update({name: source for name, (source, _codes) in _view_cases().items()})
    sources.update({name: source for name, (source, _codes) in _presence_cases().items()})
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


@pytest.mark.parametrize("name", sorted(_shape_cases()))
def test_the_shape_type_accepts_and_refuses(diagnostics, name) -> None:
    """`shape_exact`, `shape_optional` and `shape_assign` compile; a missing and a stray field
    each give one TS2344, and a received room view assigned into a state whose `invited` does
    not allow null, or a received file into one whose `purpose` is always there, one TS2322."""
    expected = _shape_cases()[name][1]
    assert diagnostics[f"{name}.ts"] == expected, diagnostics[f"{name}.ts"]


@pytest.mark.parametrize("name", sorted(_value_cases()))
def test_the_value_types_accept_and_refuse(diagnostics, name) -> None:
    """`value_exact` and `undeclared_open` compile; a declared number read as text (TS2322) or
    with a text method (TS2339), a value that may be null read as a plain number (TS2322), a
    status the literal union does not hold (TS2367) and a shape's number read as text (TS2322)
    each give exactly that one diagnostic."""
    expected = _value_cases()[name][1]
    assert diagnostics[f"{name}.ts"] == expected, diagnostics[f"{name}.ts"]


@pytest.mark.parametrize("name", sorted(_view_cases()))
def test_the_view_objects_accept_and_refuse(diagnostics, name) -> None:
    """`view_element_exact` and `view_list_always` compile; each other case gives exactly its
    diagnostics (the module docstring says which read each one is)."""
    expected = _view_cases()[name][1]
    assert diagnostics[f"{name}.ts"] == expected, diagnostics[f"{name}.ts"]


@pytest.mark.parametrize("name", sorted(_presence_cases()))
def test_a_field_vaf_may_leave_out_is_optional(diagnostics, name) -> None:
    """`presence_always` and `presence_drive_disk` compile; each other case gives exactly its one
    diagnostic (the module docstring says which read each one is)."""
    expected = _presence_cases()[name][1]
    assert diagnostics[f"{name}.ts"] == expected, diagnostics[f"{name}.ts"]


# ── the window, rendered ────────────────────────────────────────────────────────────────────

WINDOW = ROOT / "web" / "components" / "SubAgentWindow.tsx"
# The real component, rendered to HTML in node. Its imports are stubbed where they are other
# parts of the app; none of them takes part in what the window makes of a section's title.
_RENDER = (
    "const ts = require(process.argv[1]); const fs = require('fs');"
    "const React = require('react'); const server = require('react-dom/server');"
    "const js = ts.transpileModule(fs.readFileSync(process.argv[2], 'utf8'), {compilerOptions: {"
    " module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2019, esModuleInterop: true,"
    " jsx: ts.JsxEmit.ReactJSX}}).outputText;"
    "const icon = new Proxy({}, {get: (_, name) => name === '__esModule' ? undefined"
    " : () => React.createElement('svg')});"
    "const stubs = {'lucide-react': icon,"
    " 'next-intl': {useTranslations: () => key => key},"
    " '@/components/AgentAvatar': {WindowAgentSeat: () => null, seatModeFor: () => 'idle'},"
    " '@/lib/utils': {cn: (...names) => names.filter(Boolean).join(' ')},"
    " '@/lib/sanitize': {sanitizeUntrustedHtml: html => html}};"
    "const mod = {exports: {}};"
    "new Function('module', 'exports', 'require', js)(mod, mod.exports,"
    " name => name in stubs ? stubs[name] : require(name));"
    # The server renderer warns about every layout effect; the warning says nothing here.
    "console.error = () => {};"
    "process.stdout.write(server.renderToStaticMarkup(React.createElement(mod.exports.default,"
    " JSON.parse(process.argv[3]))));"
)


def _render_window(**props) -> str:
    if shutil.which("node") is None or not _TS.is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")
    base = {"isOpen": True, "agentName": "Document Agent", "status": "Running",
            "presence": "online", "currentFile": "", "codeContent": "", "steps": []}
    done = subprocess.run(["node", "-e", _RENDER, str(_TS), str(WINDOW),
                           json.dumps({**base, **props})], capture_output=True, text=True,
                          encoding="utf-8", cwd=str(ROOT / "web"), timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    return done.stdout


@pytest.mark.parametrize("title,shown", [("Intro", "Intro"), (None, "")])
def test_the_document_window_renders_a_section_without_a_title(title, shown) -> None:
    """While a section is written, the document window names it in its notice. VAF sends a text for
    every title, but a document agent started before an update runs on beside the new page and may
    still send null; the window then shows empty quotes instead of failing to render. MUTATION:
    read `escapeHtml(writingSec.title)` without the `?? ''` in SubAgentWindow.tsx - red
    (TypeError in the render)."""
    html = _render_window(agentKind="document", document={
        "title": "Notes", "format": "docx", "docType": "report", "stage": "Writing 1/1",
        "sections": [{"title": title, "status": "writing", "words": 0, "targetWords": 220}],
        "sectionsHtml": [], "placeholders": [], "wordsTarget": 220, "savePath": "", "loop": 0})
    assert f"Writing &quot;{shown}&quot;" in html, "the notice of the section being written"
