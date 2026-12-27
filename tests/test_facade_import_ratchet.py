# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The product imports every public name from ``vaf``, never through its internal module.

VAF is the framework, and its web server, HTTP routes, CLI, terminal app and tray are a
product built on it. A stranger building their own product reads ``vaf.__all__`` and
``docs/EMBEDDING.md``; every place VAF's own product reaches a public name through
``vaf.core.<module>`` instead is a place where the product and the stranger stand on
different ground, and where a renamed export or a moved module breaks only one of them.

WHAT IS COUNTED. Over the product's files (``vaf/harness/**``, ``vaf/tray.py``,
``vaf/main.py``, ``vaf/api/**``, ``vaf/cli/**``, ``examples/**`` and the ``from vaf...``
statements in the python blocks of ``docs/EMBEDDING.md``), two shapes:

(a) ``from M import N`` where M is internal (``vaf.<anything>``, but not ``vaf`` itself,
    ``vaf.api*``, ``vaf.cli*`` or ``vaf.harness*``; relative forms resolved), and the object
    ``M.N`` IS an object the facade exports;
(b) ``<alias>.<attr>`` where the alias is bound by an import to an internal module and the
    attribute IS a facade object (``from vaf.core import revocation`` then
    ``revocation.revoke_account(...)``).

The match is by OBJECT IDENTITY, not by name. The facade renames five exports on the way out
(``describe_room_entry`` is ``vaf.core.a2a.room.describe``, ``room_invitation`` is
``vaf.core.a2a.invite.invitation``, ``fold_room_owners``/``_tasks``/``_votes``), and
``vaf.CoreAgent`` is ``vaf.core.agent.Agent``; a name match misses all of those and counts
a module that happens to share a public name (``from vaf.core import code_audit`` is the
module, ``vaf.code_audit`` the function in it). The facade is derived at run time from
``vaf.__all__``: there is no hand-written table to forget.

THE MEASUREMENT. Counted by name, the product imported 164 public names through their
internal paths. Counted by identity, 174 in 30 files of the web modules, routes, CLI and
tray, plus 7 in ``vaf/main.py``, 5 module-attribute uses, 2 in the examples and 2 in
EMBEDDING's code. All of them were converted in one change, so the count is 0 and the guard
allows 0: a ratchet that can only go down and stands at 0 is a ban.

THE RULE THAT FOLLOWS FROM DERIVING THE FACADE AT RUN TIME. Exporting a name whose object
the product already imports internally turns this guard red in that same commit. The export
therefore converts its product importers in the same change: the framework gains the name and
the product starts using it at once, in one step.

NAMED BOUNDARIES. The counts are sizes, not ratchets: they grow with the code and with the
facade, and nothing pins them. The figures in parentheses below were taken when this guard's
count went to 0 and count shape (a) only, the engine's including the two engine-directory
entries. Counted with ``scan`` (both shapes, duplicate hits removed), the same areas hold: the
engine 454 imports in 172 files, ``headless_runner.py`` 17, ``app_link/*`` 15 in 6 files (486
in 179 together); ``tests/**`` outside ``tests/contract`` 1279 in 312 files;
``tests/contract/**`` 48 in 11 files. Moving the web modules into ``vaf/harness`` changed none
of these counts: the web modules lay outside these areas before the move and after it.

- The engine (``vaf/core/**``, ``vaf/tools``, ``vaf/memory``, ``vaf/workflows``,
  ``vaf/cloud``, ``vaf/auth``, ``vaf/whare_wananga``, ``vaf/framework.py``; 445 in 171
  files), deliberately internal. The facade is built ON the engine, and an engine module
  that imports from ``vaf`` closes a cycle through the facade's own lazy loader. Probe:
  ``vaf/core/a2a/room.py`` taking ``StoreError`` from ``vaf`` made both ``vaf.Room`` and
  ``import vaf.core.a2a.room`` fail with "cannot import name 'BOOKKEEPING_KINDS' from
  partially initialized module". ``from vaf import __version__`` is the one safe form there,
  because ``__version__`` is bound eagerly.
- ``vaf/core/headless_runner.py`` (15) and ``vaf/core/app_link/*`` (9 in 4 files): they sit
  in the engine directory and the engine imports them. When they move into a product package,
  this guard's scope covers them and forces their conversion in that same move.
- ``tests/**`` (625 in 251 files): a test pins the module it tests, by its own path.
- ``tests/contract/**`` (3): two pin ``vaf.CoreAgent is vaf.core.agent.Agent`` and one saves
  and restores a resolver through a getter that is not on the facade.
- ``scripts/router_eval.py`` (1): developer tooling, not product.

THE CYCLE HAZARD, pinned below. Resolving the facade loads ``vaf.cli`` itself
(``vaf.cli.tui``, ``vaf.cli.autosuggest``, ``vaf.cli.ui``, ``vaf.cli.themes``), and the
product now imports from ``vaf`` at module top in places (``vaf/cli/tui.py``,
``vaf/cli/cmd/run.py``). A fresh interpreter that imports one of those first and then
resolves every public name proves the loop closes.

A PATCH THAT DOES NOT REACH THE FACADE. ``vaf.CoreAgent`` is bound when ``vaf.framework`` is
imported, so a test that patches ``vaf.core.agent.Agent`` does not change it; product code
that builds its agent through ``vaf`` needs ``vaf.framework.CoreAgent`` patched.
"""
import ast
import functools
import importlib
import os
import re
import subprocess
import sys
import textwrap
from collections import namedtuple
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_PRODUCT_FILES = ("vaf/tray.py", "vaf/main.py")
_PRODUCT_GLOBS = ("vaf/harness/**/*.py", "vaf/api/**/*.py", "vaf/cli/**/*.py",
                  "examples/**/*.py")
_DOC = "docs/EMBEDDING.md"

Hit = namedtuple("Hit", "rel line facade_name local shape")


# ---------------------------------------------------------------------------------------
# The facade, derived at run time.
# ---------------------------------------------------------------------------------------

class FacadeResolver:
    """``resolve(module, name)`` -> the facade name of ``module.name``, or None.

    Built from ``vaf.__all__`` by resolving every name and keying the objects by identity.
    A module is imported only when it is not loaded yet AND ``name`` could be a facade
    object at all (a name in ``__all__`` or the ``__name__`` of a facade object), so the scan
    does not drag the whole tree into the test process.
    """

    def __init__(self, facade=None):
        if facade is None:
            import vaf
            facade = {name: getattr(vaf, name) for name in vaf.__all__}
        self._objects = list(facade.values())          # keeps every id() below alive
        self._modules = {}
        self._by_id = {}
        for name, obj in facade.items():
            self._by_id.setdefault(id(obj), name)
        self.candidates = set(facade)
        for obj in self._objects:
            own = getattr(obj, "__name__", None)
            if isinstance(own, str):
                self.candidates.add(own)

    def _module(self, module: str):
        if module not in self._modules:
            try:
                self._modules[module] = sys.modules.get(module) or importlib.import_module(module)
            except Exception:
                # Not a module (an attribute chain such as ``room.Room``), or one whose
                # optional dependency is absent: neither hands out a facade object here.
                self._modules[module] = None
        return self._modules[module]

    def resolve(self, module: str, name: str):
        if name not in self.candidates:
            return None
        mod = self._module(module)
        if mod is None:
            return None
        sentinel = object()
        obj = getattr(mod, name, sentinel)
        if obj is sentinel:
            return None
        return self._by_id.get(id(obj))


# ---------------------------------------------------------------------------------------
# The scan.
# ---------------------------------------------------------------------------------------

def _modname(rel: str) -> str:
    return rel[:-3].replace("/", ".").removesuffix(".__init__")


def _resolve_from(rel: str, node: ast.ImportFrom) -> str:
    if node.level == 0:
        return node.module or ""
    pkg = _modname(rel).split(".")
    if not rel.endswith("__init__.py"):
        pkg = pkg[:-1]
    pkg = pkg[: len(pkg) - (node.level - 1)]
    return ".".join(pkg + ([node.module] if node.module else []))


def _under(module: str, package: str) -> bool:
    return module == package or module.startswith(package + ".")


def is_internal(module: str) -> bool:
    """A ``vaf`` module a public name must not be imported through."""
    if not module.startswith("vaf."):
        return False
    return not any(_under(module, product)
                   for product in ("vaf.api", "vaf.cli", "vaf.harness"))


def _dotted(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    parts.append(node.id)
    return list(reversed(parts))


def scan_tree(tree, rel: str, resolver, line_offset: int = 0) -> list:
    """Every hit in one parsed file. ``rel`` decides how relative imports resolve."""
    hits, bound = [], {}
    nodes = list(ast.walk(tree))
    for node in nodes:
        if isinstance(node, ast.ImportFrom):
            module = _resolve_from(rel, node)
            for alias in node.names:
                if alias.name == "*":
                    continue
                local = alias.asname or alias.name
                # A name bound to a submodule makes ``local.attr`` a module-attribute use.
                bound[local] = f"{module}.{alias.name}"
                if not is_internal(module):
                    continue
                facade_name = resolver.resolve(module, alias.name)
                if facade_name is not None:
                    hits.append(Hit(rel, node.lineno + line_offset, facade_name, local, "from"))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    bound[alias.asname] = alias.name
                else:
                    head = alias.name.split(".")[0]
                    bound[head] = head
    for node in nodes:
        if not isinstance(node, ast.Attribute) or node.attr not in resolver.candidates:
            continue
        chain = _dotted(node.value)
        if not chain or chain[0] not in bound:
            continue
        module = ".".join([bound[chain[0]], *chain[1:]])
        if not is_internal(module):
            continue
        facade_name = resolver.resolve(module, node.attr)
        if facade_name is not None:
            hits.append(Hit(rel, node.lineno + line_offset, facade_name, node.attr,
                            "attribute"))
    return hits


_FENCE = re.compile(r"^([ \t]*)```python[^\n]*\n(.*?)^\1```", re.M | re.S)
_FROM_VAF = re.compile(r"^[ \t]*from\s+vaf[.\w]*\s+import\s+(\([^)]*\)|[^\n]*)", re.M)


def _doc_trees(text: str):
    """(tree, line offset) per python block; a block that does not parse as a whole is
    read one ``from vaf`` statement at a time."""
    for fence in _FENCE.finditer(text):
        # A block inside a list item is indented as a whole; the line numbers stay put.
        body = textwrap.dedent(fence.group(2))
        first = text.count("\n", 0, fence.start(2))
        try:
            yield ast.parse(body), first
            continue
        except SyntaxError:
            pass
        for stmt in _FROM_VAF.finditer(body):
            source = stmt.group(0).strip()
            try:
                tree = ast.parse(source)
            except SyntaxError:
                continue
            yield tree, first + body.count("\n", 0, stmt.start())


def product_files(root: Path):
    seen = []
    for rel in _PRODUCT_FILES:
        if (root / rel).is_file():
            seen.append(rel)
    for pattern in _PRODUCT_GLOBS:
        seen += [p.relative_to(root).as_posix() for p in sorted(root.glob(pattern))]
    return seen


def scan(root: Path, resolver) -> list:
    hits = []
    for rel in product_files(root):
        tree = ast.parse((root / rel).read_bytes())
        # Examples are not inside the package; their relative imports never reach vaf.
        hits += scan_tree(tree, rel, resolver)
    doc = root / _DOC
    if doc.is_file():
        for tree, offset in _doc_trees(doc.read_bytes().decode("utf-8")):
            hits += scan_tree(tree, _DOC, resolver, offset)
    return sorted(set(hits))


@functools.lru_cache(maxsize=None)
def _real_resolver():
    return FacadeResolver()


def _replacement(hit: Hit) -> str:
    if hit.shape == "attribute":
        return (f"write `from vaf import {hit.facade_name}` and call `{hit.facade_name}(...)` "
                "without the module prefix")
    if hit.local != hit.facade_name:
        return f"write `from vaf import {hit.facade_name} as {hit.local}`"
    return f"write `from vaf import {hit.facade_name}`"


# ---------------------------------------------------------------------------------------
# The guard.
# ---------------------------------------------------------------------------------------

def test_no_harness_module_imports_a_public_name_through_its_internal_path():
    hits = scan(ROOT, _real_resolver())
    assert not hits, (
        "the product reaches a public name through its internal module:\n  "
        + "\n  ".join(f"{h.rel}:{h.line}: {_replacement(h)}" for h in hits)
        + "\nA stranger builds on `vaf`; VAF's own product must stand on the same ground. "
        "Keep the statement where it is (same function, same try) and change only its source. "
        "If you just exported this name, converting the product files that import it belongs "
        "to the same change."
    )


def test_the_hint_can_be_copied_and_followed():
    """Only code stands inside the backticks. MUTATION: put the prose back into them - red."""
    def hint(local, shape):
        return _replacement(Hit("vaf/api/x.py", 3, "revoke_account", local, shape))

    assert hint("revoke_account", "attribute") == (
        "write `from vaf import revoke_account` and call `revoke_account(...)` without the "
        "module prefix")
    assert hint("revoke_account", "from") == "write `from vaf import revoke_account`"
    assert hint("_revoke", "from") == "write `from vaf import revoke_account as _revoke`"


def _mini_tree(root: Path):
    files = {
        "vaf/__init__.py": "",
        "vaf/core/__init__.py": "",
        "vaf/core/pub.py": "def public(): pass\ndef renamed_inner(): pass\nprivate = 1\n",
        "vaf/core/twin.py": "def public(): pass\n",
        "vaf/harness/web_server.py": (
            "from vaf.core.pub import public\n"
            "from vaf.core.pub import renamed_inner as inner\n"
            "from vaf.core.pub import private, public as p2\n"
            "from vaf.core.twin import public as not_the_same\n"
            "from vaf import public as fine\n"
            "def f():\n"
            "    from vaf.core import pub\n"
            "    return pub.public(), pub.private\n"
        ),
        "vaf/cli/__init__.py": "",
        "vaf/cli/tool.py": (
            "def g():\n"
            "    try:\n"
            "        from ..core.pub import public\n"
            "    except ImportError:\n"
            "        pass\n"
            "    from .other import public\n"
            "import vaf.core.pub\n"
            "x = vaf.core.pub.renamed_inner\n"
        ),
        "vaf/api/__init__.py": "",
        "vaf/api/other.py": "from vaf.core.pub import public\n",
    }
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


class _StubResolver(FacadeResolver):
    """The resolver over a miniature tree: each module is executed from ``tmp_path``, and
    the names in ``shared`` are the facade's own objects, so they keep their identity in
    every module that holds them."""

    def __init__(self, root: Path, facade: dict, shared: dict):
        self._root = root
        self._shared = shared
        self._loaded = {}
        super().__init__(facade)

    def _module(self, module: str):
        if module not in self._loaded:
            path = self._root.joinpath(*module.split(".")).with_suffix(".py")
            mod = None
            if path.is_file():
                mod = type(sys)(module)
                exec(compile(path.read_text(), str(path), "exec"), mod.__dict__)
                mod.__dict__.update(self._shared.get(module, {}))
            self._loaded[module] = mod
        return self._loaded[module]


def test_the_scan_sees_each_shape(tmp_path):
    """MUTATION: match by name instead of identity (the twin goes red); drop the relative
    import resolution; drop the attribute shape."""
    _mini_tree(tmp_path)
    pub = {}
    exec(compile((tmp_path / "vaf/core/pub.py").read_text(), "pub", "exec"), pub)
    facade = {"public": pub["public"], "renamed_export": pub["renamed_inner"]}
    shared = {"vaf.core.pub": {k: pub[k] for k in ("public", "renamed_inner", "private")}}
    resolver = _StubResolver(tmp_path, facade, shared)

    got = {tuple(hit) for hit in scan(tmp_path, resolver)}
    assert got == {
        # absolute
        ("vaf/harness/web_server.py", 1, "public", "public", "from"),
        # a renamed export, under its internal name
        ("vaf/harness/web_server.py", 2, "renamed_export", "inner", "from"),
        # a mixed statement: only the public name counts, under its alias
        ("vaf/harness/web_server.py", 3, "public", "p2", "from"),
        # the module-attribute shape inside a function (the module itself is not counted)
        ("vaf/harness/web_server.py", 8, "public", "public", "attribute"),
        # relative, inside a function and a try
        ("vaf/cli/tool.py", 3, "public", "public", "from"),
        # an attribute chain through `import vaf.core.pub`
        ("vaf/cli/tool.py", 8, "renamed_export", "renamed_inner", "attribute"),
        # the routes are product too
        ("vaf/api/other.py", 1, "public", "public", "from"),
    }, sorted(got)
    # Not counted: the same-named object of another module (vaf.core.twin), the facade
    # itself (`from vaf import`), and a source inside the product (`from .other`).


def test_the_resolver_knows_the_renamed_exports():
    resolver = _real_resolver()
    assert resolver.resolve("vaf.core.a2a.room", "describe") == "describe_room_entry"
    assert resolver.resolve("vaf.core.a2a.invite", "invitation") == "room_invitation"
    assert resolver.resolve("vaf.core.agent", "Agent") == "CoreAgent"
    assert resolver.resolve("vaf.version", "__version__") == "__version__"
    assert resolver.resolve("vaf.core", "code_audit") is None


def test_the_doc_blocks_are_read_even_when_one_does_not_parse():
    text = ("intro\n"
            "```python\n"
            "from vaf.core.pub import public\n"
            "```\n"
            "- a list item:\n"
            "\n"
            "  ```python\n"
            "  from vaf.core.pub import public\n"
            "  ```\n"
            "```python\n"
            "x = (\n"
            "from vaf.core.pub import (public,\n"
            "                          private)\n"
            "```\n")
    found = []
    for tree, offset in _doc_trees(text):
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                found.append((node.lineno + offset, [a.name for a in node.names]))
    assert found == [(3, ["public"]), (8, ["public"]), (12, ["public", "private"])]


# ---------------------------------------------------------------------------------------
# The cycle hazard, in fresh interpreters.
# ---------------------------------------------------------------------------------------

_RESOLVE_ALL = (
    "import importlib, sys\n"
    "importlib.import_module(sys.argv[1])\n"
    "import vaf\n"
    "missing = []\n"
    "for name in vaf.__all__:\n"
    "    try:\n"
    "        getattr(vaf, name)\n"
    "    except Exception as exc:\n"
    "        missing.append(f'{name}: {type(exc).__name__}: {exc}')\n"
    "print('\\n'.join(missing))\n"
    "sys.exit(1 if missing else 0)\n"
)


def test_the_facade_resolves_after_the_cli_modules_it_loads(tmp_path):
    env = dict(os.environ)
    env.update(HOME=str(tmp_path), USERPROFILE=str(tmp_path),
               XDG_CONFIG_HOME=str(tmp_path / "config"),
               XDG_DATA_HOME=str(tmp_path / "data"),
               XDG_CACHE_HOME=str(tmp_path / "cache"),
               XDG_STATE_HOME=str(tmp_path / "state"),
               LOCALAPPDATA=str(tmp_path / "data"), APPDATA=str(tmp_path / "config"),
               PYTHONPATH=os.pathsep.join([str(ROOT), env.get("PYTHONPATH", "")]).rstrip(
                   os.pathsep))
    for first in ("vaf.cli.tui", "vaf.cli.cmd.run"):
        done = subprocess.run([sys.executable, "-c", _RESOLVE_ALL, first], cwd=str(tmp_path),
                              env=env, capture_output=True, text=True, timeout=180)
        assert done.returncode == 0, (
            f"importing {first} first leaves the facade unable to resolve:\n"
            f"{done.stdout}\n{done.stderr[-3000:]}"
        )
