# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A characterisation snapshot of the web server's wire: its HTTP API and its /ws message types.

    venv/bin/python scripts/wire_contract.py            # --check: exit 1 on drift or a missing
                                                        # CHANGELOG line for the current digest
    venv/bin/python scripts/wire_contract.py --write    # rewrite tests/fixtures/wire_contract/,
                                                        # print what changed, the digest and the
                                                        # line to paste into CHANGELOG.md

tests/test_wire_contract_snapshot.py checks that the two files equal this script's output and
that CHANGELOG.md names their digest, so a route, a request or response model or a WebSocket
message type cannot change without a changelog line that says so. The snapshot records what the
code does today, mismatches included; it is not the versioned protocol, and it carries no
version number of its own (`info.version` reads "snapshot").

openapi.json is FastAPI's own spec of `vaf.core.web_server.app`, built in a child process on a
scratch home: the routers mounted depend on the config (`memory_enabled`), so generating against
the developer's real home would pin that developer's settings. Prose (every string
`description`) is dropped, so a docstring edit is not a wire change.

ws_types.json holds type names only, never a file path, so moving an emitter between modules
does not churn it:
- client_to_server: the types `websocket_endpoint` in vaf/core/web_server.py compares
  `type = cmd.get("type")` with;
- server_to_client.handled_by_the_web_ui: the types the three /ws message listeners in web/
  compare `data.type` (or `ev.type`, `msg.type`) with;
- server_to_client.handled_without_a_sender: of those, the ones no string constant anywhere in
  vaf/ equals. The test is deliberately form-agnostic (any constant, any module), so a sender
  that changes its call form or moves keeps the snapshot green. Its weakness, named: a generic
  name (`config`, `error`, `stats`) is equal to some unrelated constant, so losing its last
  real sender is not caught here;
- server_to_client.sent_without_a_handler: the `{"type": ...}` literals in the two web modules
  that no listener handles.

Every extractor has an anchor and raises when the anchor is gone, instead of returning an empty
list that would pin nothing. Standard library only, ASCII output.
"""
from __future__ import annotations

import ast
import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "wire_contract"
NAMES = ("openapi.json", "ws_types.json")

NOTE = ("Characterisation snapshot of the /ws message types, not the versioned protocol. "
        "Regenerate with scripts/wire_contract.py --write and name the printed digest in "
        "CHANGELOG.md.")

# The files that attach a message listener to the /ws socket. A new one is a consumer the
# snapshot would miss, so discovery raises until it is named here.
SOCKET_CONSUMERS = frozenset({
    "web/app/page.tsx",
    "web/components/VoiceCallLayer.tsx",
    "web/components/VoiceEnrollmentCall.tsx",
})
WEB_SOURCE_DIRS = ("app", "components", "lib", "hooks")
WEB_MODULES = ("vaf/core/web_server.py", "vaf/core/web_interface.py")
HANDLER_FILE = "vaf/core/web_server.py"
HANDLER_NAME = "websocket_endpoint"

# Removed from the child's environment: the only variables that point VAF's state somewhere
# other than the home directory.
STATE_REDIRECTS = ("VAF_CONFIG_DIR", "VAF_DOCKER_MODE", "VAF_LOG_DIR")

_LISTENER = re.compile(
    r"""([\w$.?]+?)\s*\.\s*(?:onmessage\s*=(?!=)|addEventListener\(\s*['"]message['"])""")
# `typeof data.type === 'string'` tests the field's JS type, not a message type.
_CONSUMED = re.compile(
    r"""(?<!typeof )\b(?:data|ev|msg)\??\.type\s*(?:===|!==)\s*['"]([a-z_0-9]+)['"]""")
_SENT = re.compile(r"""\.send\(\s*JSON\.stringify\(\s*\{\s*type\s*:\s*['"]([A-Za-z_0-9]+)['"]""")


class ExtractorError(RuntimeError):
    """An anchor the extractors rely on is gone: the snapshot would silently measure nothing."""


def _lost(rel: str, what: str) -> ExtractorError:
    return ExtractorError(f"the extractor no longer understands {rel} ({what}); "
                          "see scripts/wire_contract.py")


def _python_files(root: Path) -> List[Path]:
    out = []
    for path in sorted((root / "vaf").rglob("*.py")):
        parts = path.relative_to(root).parts
        if "node_modules" in parts or parts[:2] == ("vaf", "vendor"):
            continue
        out.append(path)
    return out


def _web_files(root: Path) -> List[Path]:
    out = []
    for sub in WEB_SOURCE_DIRS:
        base = root / "web" / sub
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.suffix in (".ts", ".tsx") and "node_modules" not in path.parts and path.is_file():
                out.append(path)
    return out


def _rel(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def _str_values(node) -> List[str]:
    """The string constants of a constant or of a tuple, list or set of them."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    return []


# ── the WebSocket side ──────────────────────────────────────────────────────

def extract_websocket_paths(root: Path = ROOT) -> List[str]:
    """Every `<x>.websocket("<path>")` decorator under vaf/."""
    paths: Set[str] = set()
    for path in _python_files(root):
        data = path.read_bytes()
        if b".websocket(" not in data:
            continue
        for node in ast.walk(ast.parse(data)):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for deco in node.decorator_list:
                if (isinstance(deco, ast.Call) and isinstance(deco.func, ast.Attribute)
                        and deco.func.attr == "websocket" and deco.args):
                    paths.update(_str_values(deco.args[0]))
    if "/ws" not in paths:
        raise _lost(HANDLER_FILE, 'no @app.websocket("/ws") decorator')
    return sorted(paths)


def _is_dispatch_anchor(node) -> bool:
    """`type = cmd.get("type")`, the line the handler's if/elif chain dispatches on."""
    return (isinstance(node, ast.Assign) and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "type"
            and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Attribute)
            and node.value.func.attr == "get" and isinstance(node.value.func.value, ast.Name)
            and node.value.func.value.id == "cmd" and len(node.value.args) == 1
            and _str_values(node.value.args[0]) == ["type"])


def extract_client_to_server(root: Path = ROOT) -> List[str]:
    """The message types the /ws handler dispatches on (client to server)."""
    tree = ast.parse((root / HANDLER_FILE).read_bytes())
    handler = None
    for node in tree.body:
        if isinstance(node, ast.AsyncFunctionDef) and node.name == HANDLER_NAME:
            for deco in node.decorator_list:
                if (isinstance(deco, ast.Call) and getattr(deco.func, "attr", "") == "websocket"
                        and deco.args and _str_values(deco.args[0]) == ["/ws"]):
                    handler = node
    if handler is None:
        raise _lost(HANDLER_FILE, f'no module-level @app.websocket("/ws") async def {HANDLER_NAME}')
    if not any(_is_dispatch_anchor(node) for node in ast.walk(handler)):
        raise _lost(HANDLER_FILE, f'no `type = cmd.get("type")` in {HANDLER_NAME}')
    types: Set[str] = set()
    for node in ast.walk(handler):
        if not (isinstance(node, ast.Compare) and isinstance(node.left, ast.Name)
                and node.left.id == "type"):
            continue
        for op, right in zip(node.ops, node.comparators):
            if isinstance(op, (ast.Eq, ast.NotEq, ast.In, ast.NotIn)):
                types.update(_str_values(right))
    if not types:
        raise _lost(HANDLER_FILE, f"{HANDLER_NAME} compares `type` with nothing")
    return sorted(types)


def find_socket_consumers(root: Path = ROOT) -> List[str]:
    """The web files that attach a message listener to the /ws socket. `window` messages
    (postMessage) and an audio worklet's `port` are not the socket."""
    found = set()
    for path in _web_files(root):
        for match in _LISTENER.finditer(path.read_text(encoding="utf-8")):
            last = match.group(1).replace("?", "").rstrip(".").split(".")[-1]
            if last not in ("window", "port"):
                found.add(_rel(root, path))
    if found != SOCKET_CONSUMERS:
        new = sorted(found - SOCKET_CONSUMERS)
        gone = sorted(SOCKET_CONSUMERS - found)
        raise ExtractorError(
            "the /ws message listeners changed: "
            + (f"new {', '.join(new)} (name it in SOCKET_CONSUMERS if it reads /ws, or "
               "exclude its receiver) " if new else "")
            + (f"gone {', '.join(gone)}" if gone else "")
            + "; see scripts/wire_contract.py")
    return sorted(found)


def extract_consumed(root: Path = ROOT, files: Optional[Iterable[str]] = None) -> List[str]:
    """The message types the /ws listeners handle (server to client)."""
    types: Set[str] = set()
    for rel in (files if files is not None else find_socket_consumers(root)):
        types.update(_CONSUMED.findall((root / rel).read_text(encoding="utf-8")))
    for anchor in ("auth_state", "message_complete"):
        if anchor not in types:
            raise _lost("web/app/page.tsx", f"the listener no longer handles '{anchor}'")
    return sorted(types)


def python_constants_among(names: Iterable[str], root: Path = ROOT) -> Set[str]:
    """The names some string constant in vaf/ equals. A docstring never equals a bare type
    name and comments are not in the AST, so neither counts as a sender."""
    wanted = set(names)
    needles = [name.encode("ascii") for name in wanted]
    found: Set[str] = set()
    for path in _python_files(root):
        data = path.read_bytes()
        if not any(needle in data for needle in needles):
            continue
        for node in ast.walk(ast.parse(data)):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in wanted:
                found.add(node.value)
    return found


def extract_web_module_literals(root: Path = ROOT) -> List[str]:
    """The `"type"` values of dict literals in the two web modules (both branches of a
    conditional value too)."""
    types: Set[str] = set()
    for rel in WEB_MODULES:
        for node in ast.walk(ast.parse((root / rel).read_bytes())):
            if not isinstance(node, ast.Dict):
                continue
            for key, value in zip(node.keys, node.values):
                if not (isinstance(key, ast.Constant) and key.value == "type"):
                    continue
                if isinstance(value, ast.IfExp):
                    types.update(_str_values(value.body) + _str_values(value.orelse))
                else:
                    types.update(_str_values(value))
    return sorted(types)


def extract_literal_sends(root: Path = ROOT) -> Dict[str, List[str]]:
    """`.send(JSON.stringify({ type: '<t>'` under web/: type -> the files sending it."""
    sent: Dict[str, Set[str]] = {}
    for path in _web_files(root):
        for name in _SENT.findall(path.read_text(encoding="utf-8")):
            sent.setdefault(name, set()).add(_rel(root, path))
    return {name: sorted(files) for name, files in sorted(sent.items())}


def unhandled_sends(root: Path = ROOT, client_to_server: Optional[Iterable[str]] = None) -> Dict[str, List[str]]:
    """The law beside the snapshot: a type the UI sends that the handler does not dispatch on
    is dropped without a word (the if/elif chain has no final else)."""
    handled = set(client_to_server if client_to_server is not None else extract_client_to_server(root))
    return {name: files for name, files in extract_literal_sends(root).items() if name not in handled}


def build_ws_types(root: Path = ROOT) -> Dict[str, Any]:
    consumed = extract_consumed(root)
    produced = python_constants_among(consumed, root)
    literals = extract_web_module_literals(root)
    return {
        "note": NOTE,
        "websocket_paths": extract_websocket_paths(root),
        "client_to_server": extract_client_to_server(root),
        "server_to_client": {
            "handled_by_the_web_ui": consumed,
            "handled_without_a_sender": sorted(set(consumed) - produced),
            "sent_without_a_handler": sorted(set(literals) - set(consumed)),
        },
    }


# ── the HTTP side ───────────────────────────────────────────────────────────

def normalise_openapi(spec: Dict[str, Any]) -> Dict[str, Any]:
    """Drop prose and the release number: a string `description` at any depth (a schema
    property NAMED description has a dict value and stays), and `info.version`."""
    def strip(node):
        if isinstance(node, dict):
            return {key: strip(value) for key, value in node.items()
                    if not (key == "description" and isinstance(value, str))}
        if isinstance(node, list):
            return [strip(value) for value in node]
        return node
    out = strip(copy.deepcopy(spec))
    if isinstance(out.get("info"), dict):
        out["info"]["version"] = "snapshot"
    return out


def child_env(scratch: Path, root: Path = ROOT, base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """The child's environment: the whole inherited one (a hostile run stays hostile), every
    home and per-user directory under `scratch`, no state redirect, and `root` first on the
    import path so a worktree pins its own code."""
    env = dict(os.environ if base is None else base)
    for key in STATE_REDIRECTS:
        env.pop(key, None)
    home = scratch / "home"
    dirs = {"HOME": home, "USERPROFILE": home,
            "XDG_DATA_HOME": home / "data", "XDG_CONFIG_HOME": home / "config",
            "XDG_CACHE_HOME": home / "cache", "XDG_STATE_HOME": home / "state",
            "APPDATA": home / "appdata", "LOCALAPPDATA": home / "localappdata"}
    for key, path in dirs.items():
        path.mkdir(parents=True, exist_ok=True)
        env[key] = str(path)
    inherited = env.get("PYTHONPATH")
    env["PYTHONPATH"] = os.pathsep.join([str(root)] + ([inherited] if inherited else []))
    env["PYTHONHASHSEED"] = "0"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _emit_openapi(outfile: str) -> int:
    """Child side: import the app from ROOT and write its raw spec."""
    import vaf
    origin = Path(vaf.__file__).resolve()
    if ROOT.resolve() not in origin.parents:
        print(f"vaf was imported from {origin}, not from {ROOT}", file=sys.stderr)
        return 2
    from vaf.core.web_server import app
    Path(outfile).write_bytes(json.dumps(app.openapi(), sort_keys=True).encode("utf-8"))
    return 0


def build_openapi(root: Path = ROOT) -> Dict[str, Any]:
    scratch = Path(tempfile.mkdtemp(prefix="vaf-wire-contract-"))
    try:
        out = scratch / "openapi.raw.json"
        proc = subprocess.run(
            [sys.executable, str(root / "scripts" / "wire_contract.py"), "--emit-openapi", str(out)],
            cwd=str(scratch), env=child_env(scratch, root), capture_output=True, timeout=600)
        if proc.returncode != 0:
            tail = proc.stderr.decode("utf-8", "replace")[-2000:]
            raise RuntimeError(f"the app's OpenAPI could not be built (exit {proc.returncode}):\n{tail}")
        return normalise_openapi(json.loads(out.read_bytes()))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


# ── the snapshot ────────────────────────────────────────────────────────────

def build(root: Path = ROOT) -> Dict[str, Dict[str, Any]]:
    return {"openapi.json": build_openapi(root), "ws_types.json": build_ws_types(root)}


def render(obj: Any) -> bytes:
    return (json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")


def digest(built: Dict[str, Any]) -> str:
    sha = hashlib.sha256()
    for name in sorted(built):
        sha.update(render(built[name]))
    return sha.hexdigest()[:12]


def changelog_marker(value: str) -> str:
    return f"wire contract `{value}`"


def changelog_names(text: str, value: str) -> bool:
    """Whether CHANGELOG.md names this digest anywhere. The whole file, not [Unreleased]:
    cutting a release empties that section, and the line must still count afterwards."""
    return changelog_marker(value) in text


def _operations(spec: Dict[str, Any]) -> Dict[str, Any]:
    ops = {}
    for path, item in (spec.get("paths") or {}).items():
        for method, op in (item or {}).items():
            ops[f"{method.upper()} {path}"] = op
    return ops


def _ws_lists(obj: Dict[str, Any]) -> Dict[str, List[str]]:
    s2c = obj.get("server_to_client") or {}
    lists = {"websocket_paths": obj.get("websocket_paths") or [],
             "client_to_server": obj.get("client_to_server") or []}
    for key, value in sorted(s2c.items()):
        lists[f"server_to_client.{key}"] = value or []
    return lists


def describe_drift(name: str, old: Optional[Dict[str, Any]], new: Dict[str, Any]) -> str:
    """What changed, per entry. A removal from the wire starts the text with BREAKING:."""
    if old is None:
        return f"{name}: no committed file (or not valid JSON)"
    lines: List[str] = []
    breaking = False
    if name == "openapi.json":
        before, after = _operations(old), _operations(new)
        for key in sorted(set(before) - set(after)):
            lines.append(f"  removed {key}")
            breaking = True
        for key in sorted(set(after) - set(before)):
            lines.append(f"  added {key}")
        for key in sorted(set(before) & set(after)):
            if before[key] != after[key]:
                lines.append(f"  changed {after[key].get('operationId') or key} ({key})")
        old_schemas = (old.get("components") or {}).get("schemas") or {}
        new_schemas = (new.get("components") or {}).get("schemas") or {}
        for key in sorted(set(old_schemas) - set(new_schemas)):
            lines.append(f"  removed schema {key}")
            breaking = True
        for key in sorted(set(new_schemas) - set(old_schemas)):
            lines.append(f"  added schema {key}")
        for key in sorted(set(old_schemas) & set(new_schemas)):
            if old_schemas[key] != new_schemas[key]:
                lines.append(f"  changed schema {key}")
        rest_old = {k: v for k, v in old.items() if k not in ("paths", "components")}
        rest_new = {k: v for k, v in new.items() if k not in ("paths", "components")}
        if rest_old != rest_new or {k: v for k, v in (old.get("components") or {}).items() if k != "schemas"} \
                != {k: v for k, v in (new.get("components") or {}).items() if k != "schemas"}:
            lines.append("  changed outside paths and schemas")
    else:
        before, after = _ws_lists(old), _ws_lists(new)

        def universe(lists):
            # What the server sends at all: handled by the UI or not.
            return (set(lists.get("server_to_client.handled_by_the_web_ui", []))
                    | set(lists.get("server_to_client.sent_without_a_handler", [])))
        gone_s2c = universe(before) - universe(after)
        for key in sorted(set(before) | set(after)):
            old_set, new_set = set(before.get(key, [])), set(after.get(key, []))
            for item in sorted(old_set - new_set):
                lines.append(f"  {key}: removed {item}")
                if key in ("websocket_paths", "client_to_server") or item in gone_s2c:
                    breaking = True
            for item in sorted(new_set - old_set):
                lines.append(f"  {key}: added {item}")
        if old.get("note") != new.get("note"):
            lines.append("  note changed")
    if not lines:
        lines.append("  formatting only")
    head = f"{'BREAKING: ' if breaking else ''}{name} drifted:"
    return "\n".join([head] + lines)


def _load(path: Path) -> Optional[Dict[str, Any]]:
    try:
        return json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None


def main(argv: List[str]) -> int:
    if argv[:1] == ["--emit-openapi"] and len(argv) == 2:
        return _emit_openapi(argv[1])
    write = "--write" in argv
    fixtures = FIXTURES
    if "--fixtures" in argv:
        index = argv.index("--fixtures") + 1
        if index >= len(argv):
            print("--fixtures needs a directory", file=sys.stderr)
            return 2
        fixtures = Path(argv[index])
    built = build()
    value = digest(built)
    drift = []
    for name in NAMES:
        path = fixtures / name
        data = render(built[name])
        if path.exists() and path.read_bytes() == data:
            continue
        drift.append(describe_drift(name, _load(path), built[name]))
    if write:
        # Every file, changed or not: an unchanged tree rewrites identical bytes.
        fixtures.mkdir(parents=True, exist_ok=True)
        for name in NAMES:
            (fixtures / name).write_bytes(render(built[name]))
    status = 0
    for text in drift:
        print(text)
    unhandled = unhandled_sends(ROOT, built["ws_types.json"]["client_to_server"])
    for name, files in unhandled.items():
        print(f"the web UI sends '{name}' ({', '.join(files)}), and the /ws handler drops it")
        status = 1
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    named = changelog_names(changelog, value)
    if write:
        print(f"digest {value}")
        if not named:
            print("Add a line to CHANGELOG.md [Unreleased] that says what changed and ends with:")
            print(f"  ({changelog_marker(value)})")
            print("A removal goes under ### Changed and starts with \"Breaking:\".")
        elif not drift:
            print("unchanged")
        return status
    if drift:
        print("Run venv/bin/python scripts/wire_contract.py --write and name the digest it "
              "prints in CHANGELOG.md.")
        return 1
    if not named:
        print(f"CHANGELOG.md does not name {changelog_marker(value)}: add a line for the "
              "wire change that ends with it.")
        return 1
    return status


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
