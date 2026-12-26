# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The engine reaching UP into the product, counted, and the count only goes down.

VAF is the framework; the web UI, the terminal app and the product's HTTP layer are built on
it. Every place the engine calls into one of them is a place a stranger's own UI cannot
replace, so the work of separating them is measured here, per file, and frozen: a file may
lower its count, never raise it, and a file that is not in a baseline may not start.

Two measurements, each an AST scan of the tree (comments and docstrings never count):

1. ``_WEB_CALLS`` / ``_WEB_IMPORTERS``: over ``vaf/**/*.py`` except the two web modules
   (``vaf/harness/web_interface.py``, ``vaf/harness/web_server.py``), the files that import
   from them, and per file the calls of a name imported from them, the attribute calls on a
   ``get_web_interface()`` result, and the attribute calls on a variable assigned from one or
   on an imported web module.
2. ``_ENGINE_TYPER_IMPORTS``: import statements of ``typer`` in the engine: ``vaf/core/**``,
   ``vaf/tools/**``, ``vaf/memory/**``, ``vaf/workflows/**`` and ``vaf/framework.py``. An engine
   module that hosts a typer command group is CLI code in the engine, whether or not it
   imports ``vaf.cli``.

Two more, the engine's import statements of ``vaf.api`` and of ``vaf.cli``, went to 0 and became
part of the hard zero below. The messenger send halves the engine reached into the bridges for
moved into ``vaf.core.telegram_send``, ``vaf.core.whatsapp_send`` and ``vaf.core.channel_reply``;
the last imports of ``vaf.cli`` outside the product, four in ``vaf/auth/user_admin.py``, went with
the owner's password hash, which belongs to the accounts now (``vaf/auth/owner_password.py``).

And one hard zero, no baseline (``test_the_engine_imports_no_product_package``): no file under
``vaf/`` outside the product (``_PRODUCT``: ``vaf/harness``, ``vaf/api``, ``vaf/cli``,
``vaf/tray.py``, ``vaf/main.py`` and ``vaf/__main__.py``, which starts it) imports
``vaf.harness``, ``vaf.api``, ``vaf.cli``, ``vaf.tray`` or ``vaf.main``, in any form. The scope is
the product's complement, wider than the engine of measurement 2: it takes in the layers the engine imports (``vaf/network``, whose
``frontend_port`` once reached the frontend's port record through the product's frontend
manager, a module since deleted with the frontend's server process) and every package added
later. The engine reaches VAF's
web interface only as a listener of the event port and through the hooks the web side
registers or passes in. ``test_no_moved_module_is_left_in_the_engine`` and
``test_no_old_path_is_left`` keep the five modules that moved into ``vaf/harness`` from
coming back under ``vaf/core`` or being named by their old path.

The other direction, the product importing a public name through its internal module instead
of from ``vaf``, is ``tests/test_facade_import_ratchet.py``: it matches by object identity and
stands at 0.

Before confirmations moved into the framework the counts were 114 calls in 23 importing
files, 88 and 7; the move took them to 106 in 22, 87 and 7. The workflow and document panels'
frames moving onto the event port took the first to 86 in 17. VAF's narration moving onto the
port (``vaf.core.narration``: the engine's narration-only imports of ``vaf.cli.ui`` became
``from vaf.core.narration import Narration as UI``, three unused ones went, and the web log
lines became ``new_log`` events) took them to 18 in 14 files and 23. One instance per
listener (``create_app`` in ``vaf/harness/web_server.py``) took the first to 21 in the same 14
files without a new dependency: the tray used to import the module-global ``app``, which
this scan cannot count, and now builds each listener's instance by three counted calls.
The engine's last calls into the web modules leaving it took the first to 15 in 9 files,
none of them in the engine: the runner's turn end became a ``turn_left_queue`` event and
its control agent a hook the web server passes (``run_headless_agent(on_ready=...)``,
which also took the tray's two hand-rolled runner starts onto the web server's helper,
two counted calls), the model downloads became events (``model_download_state.downloading``),
the Composer's model loader a registration (``composer_lane.set_local_model_loader``), and
the local Whisper model moved into the speech client. Every later step of separating the
UI from the framework lowers its entries in the same change. Since then the engine's import
of a web module is a hard zero, not a count.

The web server's own ``autosuggest_for`` import of ``vaf.cli`` left the count with the move of
the web modules into ``vaf/harness`` (23 to 22): the product may import its own CLI.

The engine's terminal decorations leaving it took the engine's imports of ``vaf.cli`` from 22
to 11. The five ``UI.console.status`` spinners (``agent.py`` four, ``tools/automation.py`` one)
went, and each one's narration line stays: a terminal shows it through VAF's printer. The
three ``UI.print`` advice lines of ``load_model`` became narration warnings. ``speech.py``'s
``listen`` paints nothing, and the classic terminal paints its meter from ``on_state``
(``vaf.cli.tui.listen_meter``). The ``vaf automation`` command group, whose ``run`` holds its
window through ``autoclose.finish_terminal``, moved to ``vaf/cli/cmd/automation.py``, and its
``import typer`` with it (``_ENGINE_TYPER_IMPORTS`` 3 to 2).

The research agent's panel and the librarian's header becoming listeners of their live views
(``vaf/cli/agent_panels.py``; the two agents paint nothing and narrate through
``vaf.core.narration``) took the engine's imports of ``vaf.cli`` from 11 to 5. The coder's
panel becoming a listener of its ``coder_output`` events (``vaf/cli/agent_panels.py``; the
coder paints nothing) took them from 5 to 0: the 5 were that panel and its app-mode reads
(``AnimatedHeader``, ``_StaticHeader``, ``UI.live``, ``UI.app_mode_active``), all in
``tools/coder.py``. The two
engine modules that still host a typer group are named in
``_ENGINE_TYPER_IMPORTS``: ``core/session.py`` (``vaf session``) and ``core/snapshot.py``
(``vaf snapshot``).

No terminal process has a web server since ``vaf run --web`` uses the service, so the terminal's
calls into the web interface (its agent's registration, the session list) reached nobody and went:
the first count is 12 in 9 files. ``vaf/cli`` keeps two imports, both for posting to the running
service: the listener (``web_listener.py``) and the heartbeat's memory of a server that does not
answer (``LOCAL_API_DOWN`` in ``run.py``, shared with the listener's posts).

The test server for interface builders (``vaf/harness/ui_try.py``, ``vaf server ui try``) is a
second host of the web server beside the tray, so the first count is 15 in 10 files. It sits in the
web server's own package, and none of the three calls (the instance, the manager and its loop) is
made by the engine, whose count stays the hard zero below.
"""
import ast
import functools
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_WEB = {"vaf.harness.web_interface": "web_interface", "vaf.harness.web_server": "web_server"}
_WEB_FILES = ("vaf/harness/web_interface.py", "vaf/harness/web_server.py")
# VAF's own product on the framework. Everything else under vaf/ is engine or a layer the
# engine imports, and may import none of the product modules below.
_PRODUCT = ("vaf/harness/", "vaf/api/", "vaf/cli/", "vaf/tray.py", "vaf/main.py",
            "vaf/__main__.py")
_PRODUCT_MODULES = ("vaf.harness", "vaf.api", "vaf.cli", "vaf.tray", "vaf.main")
# The modules that moved out of vaf/core into vaf/harness, under the same names.
# (A sixth, the frontend's process manager, was deleted when the backend began to serve the
# web interface itself; its old path is still among the forms below.)
_MOVED = ("web_server", "web_interface", "live_view", "desktop_window", "display_platform")

# Generated by this module's own scan, then pasted. Lower an entry when a call goes.
_WEB_CALLS = {
    "vaf/api/auth_routes.py": 2,
    "vaf/api/mcp_routes.py": 1,
    "vaf/api/security_routes.py": 1,
    "vaf/cli/cmd/run.py": 1,        # the heartbeat's `_is_connect_failure`
    # A host of the web server like the tray, in the product's own package: the test server for
    # interface builders builds its instance (`create_app()`) and hands the manager its loop.
    "vaf/harness/ui_try.py": 3,
    # 7, up from 3, and no new dependency: the tray used to IMPORT the module-global `app`,
    # which this scan cannot count, and now builds each listener's instance by a counted call
    # (`create_app()` for 8001, `create_app(AppSettings(...))` for 8005); and its two starts
    # of the chat runner go through one call of the web server's
    # `_ensure_headless_agent_runner` (`_start_agent_runner`), which registers the runner's
    # agent with the web interface, a call the runner used to make itself.
    "vaf/tray.py": 7,
}
_WEB_IMPORTERS = frozenset({
    "vaf/api/auth_routes.py",
    "vaf/api/discord_bridge.py",
    "vaf/api/mcp_routes.py",
    "vaf/api/security_routes.py",
    "vaf/api/telegram_bridge.py",
    "vaf/api/user_routes.py",
    "vaf/cli/cmd/run.py",
    "vaf/cli/web_listener.py",
    "vaf/harness/ui_try.py",
    "vaf/tray.py",
})
# Engine modules hosting a typer command group (module docstring, measurement 2).
_ENGINE_TYPER_IMPORTS = {
    "vaf/core/session.py": 1,
    "vaf/core/snapshot.py": 1,
}


def _modname(rel: str) -> str:
    return rel[:-3].replace("/", ".").removesuffix(".__init__")


def _resolve(rel: str, node: ast.ImportFrom) -> str:
    if node.level == 0:
        return node.module or ""
    pkg = _modname(rel).split(".")
    if not rel.endswith("__init__.py"):
        pkg = pkg[:-1]
    pkg = pkg[: len(pkg) - (node.level - 1)]
    return ".".join(pkg + ([node.module] if node.module else []))


class _Index:
    """The nodes the scans read, collected in ONE walk per file (the tree is large, and
    four scans walking it each would cost the suite seconds)."""

    def __init__(self, tree: ast.Module):
        self.imports, self.calls, self.assigns = [], [], []
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                self.imports.append(node)
            elif isinstance(node, ast.Call):
                self.calls.append(node)
            elif isinstance(node, ast.Assign):
                self.assigns.append(node)


@functools.lru_cache(maxsize=None)
def _index(path: Path) -> _Index:
    return _Index(ast.parse(path.read_bytes()))


def _files(root: Path, pattern: str):
    for path in sorted(root.glob(pattern)):
        yield path.relative_to(root).as_posix(), _index(path)


def scan_web_calls(root: Path = ROOT):
    """(calls per file, the set of importing files): measurement 1."""
    importers, calls = set(), Counter()
    for rel, tree in _files(root, "vaf/**/*.py"):
        if rel in _WEB_FILES:
            continue
        names, mods, imports = {}, set(), False
        for node in tree.imports:
            if isinstance(node, ast.ImportFrom):
                module = _resolve(rel, node)
                if module in _WEB:
                    imports = True
                    for alias in node.names:
                        names[alias.asname or alias.name] = alias.name
                elif module == "vaf.harness":
                    for alias in node.names:
                        if alias.name in ("web_interface", "web_server"):
                            imports = True
                            mods.add(alias.asname or alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in _WEB:
                        imports = True
                        # Unaliased, the module is reached by its dotted name.
                        mods.add(alias.asname or alias.name)
        if not imports:
            continue
        importers.add(rel)
        getters = {k for k, v in names.items() if v == "get_web_interface"}

        def is_getter(call):
            return isinstance(call, ast.Call) and (
                (isinstance(call.func, ast.Name) and call.func.id in getters)
                or (isinstance(call.func, ast.Attribute)
                    and call.func.attr == "get_web_interface"))

        instances = set()
        for node in tree.assigns:
            if is_getter(node.value):
                instances.update(t.id for t in node.targets if isinstance(t, ast.Name))
        for node in tree.calls:
            func = node.func
            if isinstance(func, ast.Name) and func.id in names:
                calls[rel] += 1
            elif isinstance(func, ast.Attribute) and (
                    is_getter(func.value)
                    or (isinstance(func.value, ast.Name) and func.value.id in instances)
                    or _dotted(func.value) in mods):
                calls[rel] += 1
    return calls, importers


def _engine_files(root: Path):
    for pattern in ("vaf/core/**/*.py", "vaf/tools/**/*.py", "vaf/memory/**/*.py",
                    "vaf/workflows/**/*.py"):
        yield from _files(root, pattern)
    if (root / "vaf/framework.py").exists():
        yield from _files(root, "vaf/framework.py")


def _dotted(node) -> str:
    """``a.b.c`` for a chain of names and attributes, "" for anything else."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return ""
    return ".".join([node.id, *reversed(parts)])


def _imported_modules(rel: str, node) -> list:
    if isinstance(node, ast.ImportFrom):
        # ``from vaf import cli`` names the package in ``module`` and the child in ``names``:
        # each imported name may be a submodule, so it is a candidate too.
        module = _resolve(rel, node)
        return [module, *(f"{module}.{alias.name}" for alias in node.names)]
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    return []


def _is_under(module: str, package: str) -> bool:
    return module == package or module.startswith(package + ".")


def scan_engine_imports(package: str, root: Path = ROOT) -> Counter:
    """Import statements of ``package`` per engine file: measurement 2."""
    found = Counter()
    for rel, tree in _engine_files(root):
        for node in tree.imports:
            if any(_is_under(m, package) for m in _imported_modules(rel, node)):
                found[rel] += 1
    return found


def _string(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _argument(call: ast.Call, position: int, keyword: str):
    """The call's argument at ``position``, or else the one passed as ``keyword``."""
    if len(call.args) > position:
        return call.args[position]
    return next((kw.value for kw in call.keywords if kw.arg == keyword), None)


def _own_package(rel: str) -> str:
    parts = _modname(rel).split(".")
    return ".".join(parts if rel.endswith("__init__.py") else parts[:-1])


def _relative(package: str, level: int, rest: str) -> str:
    parts = package.split(".")
    base = parts[:len(parts) - (level - 1)] if level > 1 else parts
    return ".".join(base + ([rest] if rest else []))


def _dynamically_imported(rel: str, call: ast.Call) -> list:
    """The modules a ``__import__(...)`` or ``importlib.import_module(...)`` call with a string
    constant names, the name passed positionally or as ``name=``: ``__import__``'s
    ``fromlist`` children count like ``from x import y``, a relative ``import_module`` name is
    resolved against its constant ``package``, and a relative ``__import__`` (a constant
    ``level`` above 0) against the ``__package__`` of its globals when they are a dict literal
    naming one as a constant, or the file's own package when they are ``globals()``.
    Named boundary: a call whose name, package, level or globals is not a constant of those
    shapes (a variable, a computed string, a globals dict built elsewhere) names none here;
    such a call cannot be told apart from an import of something else without running it,
    and none exists in the engine. Any other call names none."""
    func = call.func
    name = func.id if isinstance(func, ast.Name) else (
        func.attr if isinstance(func, ast.Attribute) else None)
    if name not in ("__import__", "import_module"):
        return []
    module = _string(_argument(call, 0, "name"))
    if module is None:
        return []
    if name == "import_module":
        if module.startswith("."):
            package = _string(_argument(call, 1, "package"))
            if package is None:
                return []
            level = len(module) - len(module.lstrip("."))
            module = _relative(package, level, module.lstrip("."))
        return [module]
    level_node = _argument(call, 4, "level")
    level = 0
    if level_node is not None:
        if not (isinstance(level_node, ast.Constant) and type(level_node.value) is int):
            return []
        level = level_node.value
    if level > 0:
        scope = _argument(call, 1, "globals")
        package = None
        if isinstance(scope, ast.Dict):
            package = next((_string(v) for k, v in zip(scope.keys, scope.values)
                            if _string(k) == "__package__"), None)
        elif (isinstance(scope, ast.Call) and isinstance(scope.func, ast.Name)
              and scope.func.id == "globals" and not scope.args):
            package = _own_package(rel)
        if not package:
            return []
        module = _relative(package, level, module)
    fromlist = _argument(call, 3, "fromlist")
    children = []
    if isinstance(fromlist, (ast.List, ast.Tuple)):
        children = [f"{module}.{s}" for s in map(_string, fromlist.elts) if s]
    return [module, *children]


def _non_product_files(root: Path):
    """Every ``vaf/**/*.py`` outside ``_PRODUCT``: the engine, and every layer the engine
    imports (``vaf/network``, ``vaf/auth``, ...). A package that does not exist yet is in this
    scope the day it is added."""
    for rel, tree in _files(root, "vaf/**/*.py"):
        if not rel.startswith(_PRODUCT):
            yield rel, tree


def scan_engine_product_imports(root: Path = ROOT) -> list:
    """``file:line`` of every import of a product module (``_PRODUCT_MODULES``) outside the
    product: the statements (dotted, relative and resolved, ``from vaf import tray``,
    function-local) and the dynamic calls with a string constant (``__import__``,
    ``importlib.import_module``)."""
    def names_product(modules) -> bool:
        return any(_is_under(m, p) for m in modules for p in _PRODUCT_MODULES)

    found = []
    for rel, tree in _non_product_files(root):
        for node in tree.imports:
            if names_product(_imported_modules(rel, node)):
                found.append(f"{rel}:{node.lineno}")
        for node in tree.calls:
            if names_product(_dynamically_imported(rel, node)):
                found.append(f"{rel}:{node.lineno}")
    return sorted(found)


def _verdict(found: Counter, baseline: dict, what: str) -> list:
    """What is wrong with ``found`` against ``baseline``, one line per file."""
    wrong = []
    for rel, n in sorted(found.items()):
        allowed = baseline.get(rel, 0)
        if n > allowed:
            wrong.append(f"{rel}: {n} {what}, {allowed} allowed. Reach the framework through "
                         "its public facade (vaf) instead, or move the capability down")
    for rel, allowed in sorted(baseline.items()):
        if found.get(rel, 0) < allowed:
            wrong.append(f"{rel}: the baseline allows {allowed} {what}, the scan finds "
                         f"{found.get(rel, 0)}: lower the entry")
    return wrong


def test_no_new_upward_call():
    """MUTATION: add one get_web_interface().log(...) call in any engine file - red; add
    `import typer` to vaf/core/automation.py - red."""
    calls, importers = scan_web_calls()
    wrong = _verdict(calls, _WEB_CALLS, "call(s) into the web modules")
    wrong += [f"{rel}: imports a web module and is not in _WEB_IMPORTERS"
              for rel in sorted(importers - _WEB_IMPORTERS)]
    wrong += [f"{rel}: no longer imports a web module: remove it from _WEB_IMPORTERS"
              for rel in sorted(_WEB_IMPORTERS - importers)]
    wrong += _verdict(scan_engine_imports("typer"), _ENGINE_TYPER_IMPORTS,
                      "engine import(s) of typer (a CLI group belongs in vaf/cli/cmd)")
    assert wrong == []


def test_the_engine_imports_no_product_package():
    """A hard zero over every vaf/**/*.py outside the product (vaf/harness, vaf/api, vaf/cli,
    vaf/tray.py, vaf/main.py, vaf/__main__.py): nothing there imports vaf.harness, vaf.api, vaf.cli, vaf.tray
    or vaf.main, at module top or inside a function, statically or by a constant name. The scope is the
    product's complement, not a list of engine directories, so a layer the engine imports
    (vaf/network once read the frontend's port through the product's frontend manager) and a
    package added tomorrow are both in it. What the engine has for a browser goes out as
    events (vaf/core/agent_events.py); what it needs from the web side arrives as a hook (the
    runner's `on_ready`, the Composer's `set_local_model_loader`).
    MUTATION: put `from vaf.harness import web_interface` inside a function of
    vaf/tools/coder.py, `import vaf.tray` into vaf/core/automation.py, or a swallowed
    `__import__("vaf.main")` into a module of vaf/mail, or
    `from vaf.api.telegram_bridge import send_telegram_message_direct` into
    `SendTelegramTool.run`, or `__import__("vaf.api.whatsapp_bridge")` into
    vaf/auth/sign_in_alerts.py, or `from vaf.cli.ui import UI` into `Agent._route_tools`, or
    `from vaf.cli.gate import require_admin_password` into vaf/auth/user_admin.py - red."""
    found = scan_engine_product_imports()
    assert found == [], ("the engine imports VAF's product; publish an event or take a hook "
                         f"instead: {found}")
    non_product = {rel for rel, _ in _non_product_files(ROOT)}
    assert not non_product & set(_WEB_CALLS)
    assert not non_product & _WEB_IMPORTERS


def test_the_product_import_scan_sees_every_shape(tmp_path):
    """Each way to import a product module, once, in a miniature tree, and the product's own
    imports of itself not counted. MUTATION: read only the positional name - red (dynamic.py
    lines 15-17); drop the relative __import__ resolution - red (dynamic.py lines 18-20);
    resolve a globals() call no longer - red (dynamic.py line 19); drop the fromlist children -
    red (dynamic.py 11, entries.py 9); scan only the engine directories again - red (the
    vaf/network and vaf/newpkg lines)."""
    core = tmp_path / "vaf" / "core"
    harness = tmp_path / "vaf" / "harness"
    (tmp_path / "vaf" / "tools").mkdir(parents=True)
    core.mkdir(parents=True)
    harness.mkdir(parents=True)
    (harness / "web_interface.py").write_text("from vaf.harness import web_server\n")
    (harness / "web_server.py").write_text("from .web_interface import get_web_interface\n")
    (core / "lazy.py").write_text(
        "def f():\n"
        "    from vaf.harness.web_interface import get_web_interface\n"
        "    return get_web_interface()\n")
    (core / "package_child.py").write_text("from vaf.harness import web_server as ws\n")
    (core / "relative.py").write_text(
        "from ..harness import web_interface\nfrom ..harness.web_server import x\n")
    (core / "dotted.py").write_text("import vaf.harness.web_interface as w\n")
    (core / "clean.py").write_text("from vaf.core import web_ticker, agent_events\n")
    (tmp_path / "vaf" / "tools" / "tool.py").write_text(
        "def g():\n    import vaf.harness.web_server\n")
    # The dynamic shapes: a swallowed __import__, importlib by attribute, by name, relative to
    # a constant package, __import__ of the package with the module in its fromlist, the
    # module passed as `name=`, and a relative __import__ against a literal `__package__`
    # or the file's own globals(); a package, globals or level that is no constant is not
    # resolved (the named boundary).
    (core / "dynamic.py").write_text(
        "import importlib\n"
        "from importlib import import_module\n"
        "def h():\n"
        "    try:\n"
        "        __import__('vaf.harness.web_server')\n"
        "    except Exception:\n"
        "        pass\n"
        "    importlib.import_module('vaf.harness.web_interface')\n"
        "    import_module('vaf.harness.web_server')\n"
        "    importlib.import_module('.web_interface', package='vaf.harness')\n"
        "    __import__('vaf.harness', fromlist=['web_server'])\n"
        "    importlib.import_module('vaf.core.web_ticker')\n"
        "    importlib.import_module(name)\n"
        "    __import__('vaf.core', fromlist=['agent_events'])\n"
        "    importlib.import_module(name='vaf.harness.web_server')\n"
        "    __import__(name='vaf.harness.web_interface')\n"
        "    importlib.import_module(name='.web_server', package='vaf.harness')\n"
        "    __import__('web_server', {'__package__': 'vaf.harness'}, fromlist=['*'], level=1)\n"
        "    __import__('harness.web_interface', globals(), None, ['x'], 2)\n"
        "    __import__('', {'__package__': 'vaf.harness.sub'}, None, ['web_server'], 2)\n"
        "    __import__('web_server', {'__package__': pkg}, fromlist=['*'], level=1)\n"
        "    __import__('web_server', scope, fromlist=['*'], level=1)\n"
        "    __import__('web_server', globals(), fromlist=['*'], level=n)\n"
        "    importlib.import_module(name=name)\n")
    # The other product modules, by every static shape, and the clean neighbours of each:
    # `vaf.maintenance` shares a prefix with `vaf.main` and is no product module.
    (core / "entries.py").write_text(
        "import vaf.tray\n"
        "from vaf import main\n"
        "from vaf import harness\n"
        "from ..harness import web_server\n"
        "from .. import tray\n"
        "import vaf.maintenance\n"
        "from vaf.core import web_ticker\n"
        "def f():\n"
        "    __import__('vaf', fromlist=['tray'])\n"
        "    __import__('vaf', fromlist=['maintenance'])\n")
    # A layer the engine imports, and a package nobody listed: both in scope.
    (tmp_path / "vaf" / "network").mkdir()
    (tmp_path / "vaf" / "network" / "n.py").write_text(
        "def port():\n    from vaf.harness.ui_bundle import current_bundle\n")
    (tmp_path / "vaf" / "newpkg").mkdir()
    (tmp_path / "vaf" / "newpkg" / "a.py").write_text("import vaf.main\n")
    # VAF's HTTP layer and messenger bridges, statically and by a constant name; `vaf.apis`
    # shares a prefix and is no product module.
    (tmp_path / "vaf" / "tools" / "sender.py").write_text(
        "import importlib\n"
        "def send():\n"
        "    from vaf.api import whatsapp_bridge\n"
        "    importlib.import_module('vaf.api.telegram_bridge')\n"
        "    import vaf.apis\n")
    # The product importing itself: not counted.
    for package in ("api", "cli"):
        (tmp_path / "vaf" / package).mkdir()
    (tmp_path / "vaf" / "api" / "r.py").write_text("from vaf.harness.web_server import app\n")
    (tmp_path / "vaf" / "cli" / "c.py").write_text("import vaf.harness.web_interface\n")
    (tmp_path / "vaf" / "tray.py").write_text("from vaf.harness import desktop_window\n"
                                              "import vaf.main\n")
    (tmp_path / "vaf" / "main.py").write_text("import vaf.tray\n")
    assert scan_engine_product_imports(tmp_path) == [
        "vaf/core/dotted.py:1", "vaf/core/dynamic.py:10", "vaf/core/dynamic.py:11",
        "vaf/core/dynamic.py:15", "vaf/core/dynamic.py:16", "vaf/core/dynamic.py:17",
        "vaf/core/dynamic.py:18", "vaf/core/dynamic.py:19", "vaf/core/dynamic.py:20",
        "vaf/core/dynamic.py:5", "vaf/core/dynamic.py:8", "vaf/core/dynamic.py:9",
        "vaf/core/entries.py:1", "vaf/core/entries.py:2", "vaf/core/entries.py:3",
        "vaf/core/entries.py:4", "vaf/core/entries.py:5", "vaf/core/entries.py:9",
        "vaf/core/lazy.py:2", "vaf/core/package_child.py:1",
        "vaf/core/relative.py:1", "vaf/core/relative.py:2", "vaf/network/n.py:2",
        "vaf/newpkg/a.py:1", "vaf/tools/sender.py:3", "vaf/tools/sender.py:4",
        "vaf/tools/tool.py:2"]


def test_no_moved_module_is_left_in_the_engine():
    """The five modules that moved into vaf/harness exist there and nowhere under vaf/core: no
    file, no package of the same name, and no finder (an alias in sys.modules, an import hook)
    answers for the old name. MUTATION: put a web_server.py into vaf/core holding
    `from vaf.harness.web_server import *` - red."""
    import importlib.util

    old_home = ROOT / "vaf" / "core"
    for name in _MOVED:
        assert (ROOT / "vaf" / "harness" / f"{name}.py").is_file(), name
        assert not (old_home / f"{name}.py").exists(), name
        assert not (old_home / name).exists(), name
        old_name = ".".join(("vaf", "core", name))
        assert old_name not in sys.modules, old_name
        assert importlib.util.find_spec(old_name) is None, old_name


def _old_path_patterns() -> list:
    """The forms an old path of a moved module takes, built from parts so that this file does
    not match itself: dotted, slash or backslash, with or without the ``vaf`` in front
    (``vaf<sep>core<sep><name>``, ``core/<name>.py``, a relative ``..core.<name>``), an import
    from the old package (one line, or a parenthesized list), and a path join (``"core" /
    "<name>.py"``, ``"vaf/core", "<name>.py"``). ``core`` must not follow a word character or
    a hyphen, so ``hardcore/<name>`` is no hit; over the tracked tree the widened pattern had
    no false hit when it was introduced. A dot may precede ``core``, so an attribute chain such
    as ``self.core.<name>`` matches too; no tracked file has that form, and one that appears
    fails here by name instead of passing unseen.

    Named boundary: a bare file name in a file tree (a ``web_server.py`` line indented under
    a ``core/`` line) is not matched. Its old home is only in the indentation of lines further
    up, and the bare names stay true wherever the tree is drawn under ``harness/``, so no
    single-line pattern tells the stale tree from the true one."""
    names = "(?:" + "|".join(_MOVED) + ")"
    sep = r"[./\\]+"
    package = r"vaf\.core"
    return [
        re.compile(r"(?<![\w-])core" + sep + names + r"\b"),
        re.compile(r"from\s+" + package + r"\s+import\s+(?:\([^)]*|[^\n]*)\b" + names + r"\b"),
        re.compile(r"core[\"']\s*[/,]\s*[\"']" + names + r"\.py"),
    ]


def test_no_old_path_is_left():
    """No tracked text file names a moved module by its old path; the old import fails, so
    such a line is a broken import, a stale doc or a guard that passes vacuously. CHANGELOG.md
    is left out: release history names what existed when it was written.
    MUTATION: write the old slash path of live_view into a comment of any doc, or add an
    import of web_interface from the old package to a test - red."""
    from test_public_repo_hygiene import _tracked_text_files

    patterns = _old_path_patterns()
    found = []
    for rel, path in _tracked_text_files():
        if rel == "CHANGELOG.md":
            continue
        text = path.read_bytes().decode("utf-8", errors="ignore")
        for pattern in patterns:
            found += [f"{rel}:{text.count(chr(10), 0, m.start()) + 1}"
                      for m in pattern.finditer(text)]
    assert found == [], f"old paths of the moved modules: {sorted(set(found))}"


def test_the_old_path_patterns_see_every_form():
    """Each form once, and the engine's own neighbours not. MUTATIONS: drop the parenthesized
    branch of the import pattern - red; require the ``vaf`` in front of ``core`` again - red
    on the bare forms; drop the look-behind - red on ``hardcore``."""
    parts = ("vaf", "core")
    hits = [
        ".".join(parts + ("live_view",)),
        "/".join(parts + ("web_server",)) + ".py",
        "\\".join(parts + ("desktop_window",)),
        "/".join(parts[1:] + ("display_platform",)) + ".py",
        "\\".join(parts[1:] + ("live_view",)) + ".py",
        "from .." + ".".join(parts[1:] + ("web_interface",)) + " import x",
        "from " + ".".join(parts) + " import backend, web_interface",
        "from " + ".".join(parts) + " import (\n    backend,\n    desktop_window,\n)",
        'ROOT / "vaf" / "' + parts[1] + '"\n    / "display_platform.py"',
        'os.path.join("vaf/' + parts[1] + '", "web_server.py")',
    ]
    clean = [
        ".".join(parts + ("web_ticker",)),
        "hard" + "/".join(parts[1:] + ("web_server",)) + ".py",
        "my-" + "/".join(parts[1:] + ("web_server",)) + ".py",
        "vaf.harness.live_view",
        "vaf/harness/web_server.py",
        "from " + ".".join(parts) + " import backend\nweb_interface = None",
        'ROOT / "vaf" / "harness" / "web_server.py"',
    ]
    patterns = _old_path_patterns()
    for text in hits:
        assert any(p.search(text) for p in patterns), text
    for text in clean:
        assert not any(p.search(text) for p in patterns), text


def test_the_baselines_only_shrink():
    """A new file, a file over its count and an entry above the scan are each reported.
    MUTATION: drop the stale-entry check - red."""
    base = {"vaf/core/a.py": 2}
    assert _verdict(Counter({"vaf/core/a.py": 2}), base, "x") == []
    assert len(_verdict(Counter({"vaf/core/a.py": 3}), base, "x")) == 1
    assert len(_verdict(Counter({"vaf/core/b.py": 1, "vaf/core/a.py": 2}), base, "x")) == 1
    (stale,) = _verdict(Counter({"vaf/core/a.py": 1}), base, "x")
    assert "lower the entry" in stale


def test_the_totals_are_the_ones_the_docstring_names_or_lower():
    """The frozen baselines add up to at most the post-move measurement and the test server's
    three calls."""
    assert sum(_WEB_CALLS.values()) <= 15 and len(_WEB_IMPORTERS) <= 10
    assert sum(_ENGINE_TYPER_IMPORTS.values()) <= 2


def test_the_scan_sees_each_shape_it_counts(tmp_path):
    """Each counted shape, once, in a miniature tree."""
    core = tmp_path / "vaf" / "core"
    core.mkdir(parents=True)
    (tmp_path / "vaf" / "harness").mkdir()
    (tmp_path / "vaf" / "harness" / "web_interface.py").write_text(
        "def get_web_interface(): pass\n")
    (core / "engine.py").write_text(
        "from vaf.harness.web_interface import get_web_interface\n"
        "from vaf.cli.ui import UI\n"
        "def f():\n"
        "    get_web_interface().log('x')\n"
        "    w = get_web_interface()\n"
        "    w.push_update({})\n")
    # A module reached by its dotted name, and a package child imported from its parent.
    (core / "qualified.py").write_text(
        "import vaf.harness.web_interface\n"
        "from vaf import cli\n"
        "def g():\n"
        "    vaf.harness.web_interface.get_web_interface()\n")
    # A typer group in the engine, by both import shapes; `typer_tools` only shares a prefix.
    (core / "group.py").write_text("import typer\n"
                                   "import typer_tools\n"
                                   "def h():\n"
                                   "    from typer.testing import CliRunner\n")
    calls, importers = scan_web_calls(tmp_path)
    assert calls == Counter({"vaf/core/engine.py": 4, "vaf/core/qualified.py": 1})
    assert importers == {"vaf/core/engine.py", "vaf/core/qualified.py"}
    assert scan_engine_imports("vaf.cli", tmp_path) == Counter({"vaf/core/engine.py": 1,
                                                                "vaf/core/qualified.py": 1})
    assert scan_engine_imports("typer", tmp_path) == Counter({"vaf/core/group.py": 2})


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT
    web_calls, web_importers = scan_web_calls(target)
    for title, data in (("_WEB_CALLS", web_calls),
                        ("_ENGINE_TYPER_IMPORTS", scan_engine_imports("typer", target))):
        print(f"# {title}: {sum(data.values())} in {len(data)} files")
        print(f"{title} = {{")
        for rel, n in sorted(data.items()):
            print(f'    "{rel}": {n},')
        print("}")
    print(f"# _WEB_IMPORTERS: {len(web_importers)}")
    print("_WEB_IMPORTERS = frozenset({")
    for rel in sorted(web_importers):
        print(f'    "{rel}",')
    print("})")
