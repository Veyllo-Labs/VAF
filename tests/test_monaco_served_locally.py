# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The code editor (Monaco) comes from VAF's own web build, never from a CDN, and no other web
source loads from a public CDN either.

@monaco-editor/react's loader fetches Monaco's AMD build from a public CDN at run time unless it
is handed an instance with ``loader.config({ monaco })``. Measured before this guard: the Code
Viewer, the HTML viewer's source mode and the custom tool editor never mounted with the internet
blocked, the browser ran an older Monaco than the lock pins, and the CDN stylesheet was the
page policy's only foreign-host report. One runtime module now imports monaco-editor, gives it
to the loader and names its five workers; a dynamic import keeps it out of the first load.

The same holds for every library asset of the web UI: a public CDN host in a web script or in a
stylesheet under ``web/app`` breaks that screen on an installation without public internet and
tells the CDN's operator the browser's address each time it opens. The attached-document
viewer's Markdown stylesheet (github-markdown-css) was the last one and is now part of the
build (``web/lib/markdownStylesheets.ts``).

Mutations that turn these tests red, one each:
- a ``loader.config({ paths: { vs: '<cdn>/min/vs' } })`` in any web script;
- the old cdnjs ``<link>`` back in ``DocumentViewer.tsx``, ``https://cdnjs.cloudflare.com`` back
  in the Markdown frame policy, or a Google Fonts ``@import`` in ``web/app/globals.css``;
- deleting ``loader.config({ monaco })``, putting the old
  ``dynamic(() => import('@monaco-editor/react'))`` back into a viewer, or a
  ``require('monaco-editor')`` anywhere else;
- moving ``loader.config({ monaco })`` into a function nobody calls;
- importing MonacoEditorRuntime statically, or ``{ ssr: true }`` in the wrapper;
- dropping the wrapper's ``loading`` line or its ``.catch`` for a failed download;
- a viewer keeping ``next/dynamic`` or no longer rendering ``<MonacoEditor``;
- deleting a worker branch (measured: without the editor worker the diff view stays empty and
  the console says "Failed to load worker script"), or misspelling a worker path;
- a CDN host in the report-only page policy;
- removing microsoft/monaco-editor from the licence list.
"""
import json
import os
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
WEB = REPO / "web"
RUNTIME = "web/components/MonacoEditorRuntime.tsx"
WRAPPER = "web/components/MonacoEditor.tsx"
CALLERS = (
    "web/components/HtmlViewer.tsx",
    "web/components/CodeViewer.tsx",
    "web/components/settings/CustomToolEditor.tsx",
)

_SCRIPT_SUFFIXES = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
_BUILD_DIRS = {"node_modules", ".next", "out"}


def _read(rel: str) -> str:
    return (REPO / rel).read_bytes().decode("utf-8").replace("\r\n", "\n")


def _code(src: str) -> str:
    """The source without comments. Conservative: a comment starts only after whitespace, a
    line start or a JSX brace, so a `//` inside a string (a URL) stays."""
    src = re.sub(r"(?:^|(?<=[\s{]))/\*.*?\*/", "", src, flags=re.S | re.M)
    return re.sub(r"(?:^|(?<=\s))//[^\n]*", "", src, flags=re.M)


def _web_scripts():
    """Every script under web/ the build can bundle, as (repo-relative posix path, code)."""
    for root, dirs, files in os.walk(WEB):
        dirs[:] = sorted(d for d in dirs if d not in _BUILD_DIRS)  # pruned, never walked
        for name in sorted(files):
            path = Path(root) / name
            if path.suffix in _SCRIPT_SUFFIXES:
                src = path.read_bytes().decode("utf-8", errors="replace").replace("\r\n", "\n")
                yield path.relative_to(REPO).as_posix(), _code(src)


# Public CDN hosts, spelled without their scheme so a protocol-relative or assembled address is
# found too.
_CDN_HOSTS = re.compile(
    r"cdnjs\.cloudflare\.com|jsdelivr|unpkg\.com|esm\.sh|cdn\.skypack\.dev|fonts\.googleapis\.com"
    r"|fonts\.gstatic\.com|ajax\.googleapis\.com|bootstrapcdn\.com", re.I)


def _web_app_stylesheets():
    """The stylesheets under web/app (globals.css and its siblings), as (posix path, code)."""
    for path in sorted((WEB / "app").rglob("*.css")):
        src = path.read_bytes().decode("utf-8", errors="replace").replace("\r\n", "\n")
        yield path.relative_to(REPO).as_posix(), re.sub(r"/\*.*?\*/", "", src, flags=re.S)


def test_no_web_source_loads_from_a_public_cdn():
    offenders = []
    for rel, code in (*_web_scripts(), *_web_app_stylesheets()):
        for host in _CDN_HOSTS.findall(code):
            offenders.append((rel, host))
        if "monaco-editor@" in code:
            offenders.append((rel, "monaco-editor@"))
        if re.search(r"loader\s*\.\s*config\s*\(\s*\{[^}]*\bpaths\b", code):
            offenders.append((rel, "loader.config with paths"))
    assert offenders == [], f"web assets must come from the web build, not a CDN: {offenders}"


# A module specifier that loads Monaco: monaco-editor or anything under @monaco-editor/, with an
# optional subpath. Type-only imports load nothing at run time and are allowed everywhere.
_SPEC = r"(?:monaco-editor|@monaco-editor/[^'\"]+)(?:/[^'\"]*)?"
_VALUE_LOADS = (
    # import x from / export { x } from, but not `import type`
    re.compile(r"\b(import|export)\b(\s+type\b)?[^;'\"]*?\bfrom\s*(['\"])(" + _SPEC + r")\3", re.S),
    re.compile(r"\bimport\s*\(\s*(['\"])(" + _SPEC + r")\1"),
    re.compile(r"\brequire\s*\(\s*(['\"])(" + _SPEC + r")\1"),
    re.compile(r"\bimport\s*(['\"])(" + _SPEC + r")\1"),
)


def _monaco_loads(code: str):
    found = []
    for pattern in _VALUE_LOADS:
        for m in pattern.finditer(code):
            if pattern is _VALUE_LOADS[0] and m.group(2):
                continue  # import type ... from 'monaco-editor'
            found.append(m.group(0))
    return found


def test_monaco_is_imported_in_one_module_and_handed_to_the_loader():
    loaders = {rel: loads for rel, code in _web_scripts() if (loads := _monaco_loads(code))}
    assert set(loaders) == {RUNTIME}, f"only {RUNTIME} may load Monaco: {loaders}"

    runtime = _code(_read(RUNTIME))
    assert "import * as monaco from 'monaco-editor';" in runtime
    assert len(re.findall(r"\bloader\s*\.\s*config\s*\(", runtime)) == 1
    # At module top level, column 0: the call has to run when the module loads, before the first
    # mount. Inside a function nobody calls, the loader would fall back to the CDN.
    assert len(re.findall(r"^loader\.config\(\{ monaco \}\);$", runtime, re.M)) == 1
    assert "export { default } from '@monaco-editor/react';" in runtime

    licenses = _read("web/lib/licenses_data.ts")
    assert ("{ name: 'Monaco Editor', license: 'MIT', "
            "url: 'https://github.com/microsoft/monaco-editor' }") in licenses


# The wrapper's one dynamic import: the runtime module, optionally with a .catch, client side
# only, with the loading line as its fallback.
_DYNAMIC = re.compile(
    r"\bdynamic\(\s*\(\)\s*=>\s*import\('\./MonacoEditorRuntime'\)(?P<rest>.*?)"
    r",\s*\{\s*ssr:\s*false\s*,\s*loading:\s*EditorLoading\s*\}\s*,?\s*\)", re.S)


def _function_body(code: str, name: str) -> str:
    m = re.search(r"^function " + name + r"\(\)\s*\{\n(.*?)^\}", code, re.S | re.M)
    assert m, f"the wrapper must define {name}"
    return m.group(1)


def test_the_runtime_module_sits_behind_the_dynamic_import():
    namers = [rel for rel, code in _web_scripts() if rel != RUNTIME and "MonacoEditorRuntime" in code]
    assert namers == [WRAPPER], f"only the wrapper may name MonacoEditorRuntime: {namers}"

    wrapper = _code(_read(WRAPPER))
    assert wrapper.count("MonacoEditorRuntime") == 1
    assert _DYNAMIC.search(wrapper), "the wrapper must load the runtime with dynamic(..., { ssr: false })"
    assert "import dynamic from 'next/dynamic';" in wrapper
    assert re.search(r"\bexport\s+default\s+MonacoEditor\s*;", wrapper)


def test_the_editor_says_it_is_loading_and_when_it_could_not_load():
    """The first open downloads megabytes (measured: 17 s at 250 KB/s before the editor
    showed); the box says so meanwhile, filling the editor's place. A download that fails throws
    out of dynamic() into no error boundary, and Next replaced the whole page with its error
    screen (measured); the catch puts a line in the editor's box instead and keeps the page."""
    wrapper = _code(_read(WRAPPER))
    dyn = _DYNAMIC.search(wrapper)
    assert dyn, "the wrapper must pass loading: EditorLoading"

    loading = _function_body(wrapper, "EditorLoading")
    assert "useTranslations('common')" in loading and "tc('loading')" in loading
    assert "h-full w-full" in loading
    assert 'role="status"' in loading, "a screen reader announces the loading line politely"

    assert re.fullmatch(
        r"\.catch\(\(error: unknown\) => \{\s*console\.error\([^;]*\);\s*"
        r"return \{ default: EditorUnavailable \};\s*\}\)", dyn.group("rest").strip()), (
        "a failed download must resolve to EditorUnavailable, not throw")
    unavailable = _function_body(wrapper, "EditorUnavailable")
    assert "useTranslations('common')" in unavailable and "tc('editorLoadFailed')" in unavailable
    assert "h-full w-full" in unavailable
    assert 'role="alert"' in unavailable, "a screen reader announces the failure at once"

    for catalogue in sorted((WEB / "messages").glob("*.json")):
        common = json.loads(catalogue.read_bytes().decode("utf-8"))["common"]
        assert common.get("loading") and common.get("editorLoadFailed"), catalogue.name


@pytest.mark.parametrize("rel", CALLERS)
def test_the_three_editors_use_the_shared_wrapper(rel):
    code = _code(_read(rel))
    assert "import MonacoEditor from '@/components/MonacoEditor';" in code
    assert re.search(r"<MonacoEditor[\s/>]", code), f"{rel} no longer renders the editor"
    assert "next/dynamic" not in code, f"{rel} still sets up its own dynamic import"
    assert not re.search(r"\bconst\s+MonacoEditor\s*=", code), f"{rel} defines its own editor"


# The worker per label, in the order the switch lists them. Every label Monaco asks for has to
# get a worker: the measured failure without the default branch is a dead editor worker.
_WORKERS = {
    ("json",): "monaco-editor/language/json/json.worker.js",
    ("css", "scss", "less"): "monaco-editor/language/css/css.worker.js",
    ("html", "handlebars", "razor"): "monaco-editor/language/html/html.worker.js",
    ("typescript", "javascript"): "monaco-editor/language/typescript/ts.worker.js",
    ("default",): "monaco-editor/editor/editor.worker.js",
}
_RETURN_WORKER = re.compile(
    r"return\s+new\s+Worker\(\s*new\s+URL\(\s*'([^']+)'\s*,\s*import\.meta\.url\s*\)\s*,"
    r"\s*\{\s*type:\s*'module'\s*\}\s*\)")


def _worker_map(runtime: str) -> dict:
    m = re.search(r"globalThis\.MonacoEnvironment\s*=\s*\{\s*getWorker\s*\(", runtime)
    assert m, "the runtime module must set MonacoEnvironment.getWorker"
    mapping, pos = {}, m.end()
    for ret in _RETURN_WORKER.finditer(runtime, pos):
        between = runtime[pos:ret.start()]
        labels = tuple(re.findall(r"\bcase\s+'([^']+)'\s*:", between))
        if re.search(r"\bdefault\s*:", between):
            labels += ("default",)
        mapping[labels] = ret.group(1)
        pos = ret.end()
    return mapping


def test_every_monaco_worker_is_bundled():
    assert _worker_map(_code(_read(RUNTIME))) == _WORKERS


def test_every_monaco_worker_path_exists_in_the_installed_package():
    package = WEB / "node_modules" / "monaco-editor"
    if not (package / "package.json").is_file():
        pytest.skip("web/node_modules is not installed; the specifiers are checked statically")
    exports = json.loads((package / "package.json").read_bytes().decode("utf-8"))["exports"]
    pattern, target = "./*.js", exports["./*.js"]
    assert pattern.count("*") == target.count("*") == 1
    prefix, suffix = pattern.split("*")
    for spec in _worker_map(_code(_read(RUNTIME))).values():
        sub = "./" + spec[len("monaco-editor/"):]
        assert sub.startswith(prefix) and sub.endswith(suffix), spec
        stem = sub[len(prefix):len(sub) - len(suffix)]
        resolved = package.joinpath(*target.replace("*", stem).split("/"))
        assert resolved.is_file(), f"{spec} resolves to {resolved}, which does not exist"


def test_the_page_policy_names_no_foreign_host():
    from vaf.harness import ui_bundle

    # The enforcing policy names no source at all; the editor needs nothing allowed there.
    assert dict(ui_bundle.PAGE_SECURITY_HEADERS)["Content-Security-Policy"] == "frame-ancestors 'none'"

    loopback = {f"{scheme}://{host}:*" for scheme in ("ws", "wss", "http", "https")
                for host in ("127.0.0.1", "localhost")}
    for directive in ui_bundle.report_only_policy("n0nce").split(";"):
        name, *sources = directive.split()
        for source in sources:
            if name == "report-uri":
                assert source == ui_bundle.CSP_REPORT_PATH
            elif source.startswith("'") and source.endswith("'"):
                continue  # a keyword or the nonce
            elif source in ("data:", "blob:"):
                continue
            else:
                assert source in loopback, f"{name} allows {source}, a host outside this machine"
