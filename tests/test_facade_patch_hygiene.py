# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A test that replaces a name on the `vaf` facade leaves the facade as it found it.

Most facade names are lazy: `vaf.__getattr__` (PEP 562) imports the owning core module and
returns its attribute on every access, and nothing is stored in `vars(vaf)`. So
`from vaf import answer_confirmation` always reaches the CURRENT
`vaf.core.confirmation_store.answer_confirmation`, and a test that patches the store module
is heard by every caller that imports through the facade.

`monkeypatch.setattr(vaf, name, fake)` breaks that for the rest of the process (up to pytest
9.1; 9.2 deletes a key that was absent, and requirements.txt allows both). It reads the old
value through `__getattr__` (the real function) and its undo WRITES that value into
`vars(vaf)` instead of deleting the key. From then on the facade serves a frozen copy, and a
later test's patch of the core module is bypassed. Seen as a CI failure that only an order
could produce: a live-view test patched `vaf.stop_session` and `vaf.answer_confirmation`, and
the terminal bridge test after it, which patches `confirmation_store.answer_confirmation`,
got the real function back through `from vaf import answer_confirmation`. Each file passed
alone.

The safe spelling is `monkeypatch.setitem(vars(vaf), name, fake)`: its undo deletes a key
that was absent and restores one that was present, so it is right for a lazy name and an
eagerly bound one alike. The guard refuses every `.setattr` on the facade module, not only
the lazy names, because which names are lazy changes as the facade grows: a name moved from
eager to lazy would silently turn a correct site into this leak. No allowlist: every site has
the honest form. The one file skipped is this one, whose last test performs the bad spelling
on purpose to measure it.

Named boundary: `unittest.mock.patch.object(vaf, name)` and `mock.patch("vaf.name")` are not
refused, because they delete the attribute on exit when it was not in `vars(vaf)`. The guard
matches the call's shape and does not follow values, so these spellings are not seen: the
facade reached as `sys.modules["vaf"]` or `importlib.import_module("vaf")`, a copy of the
module under another name (`v = vaf`), the builtin `setattr(vaf, name, fake)`, a direct
assignment `vaf.name = fake`, and `setattr` with its target passed as a keyword
(`target=vaf`). The last three are not monkeypatch at all and have no undo to leak through,
but they replace the name for the rest of the process all the same. A grep for each under
tests/ came back empty.
"""
import ast
from pathlib import Path

import pytest

_TESTS = Path(__file__).resolve().parent
_SAFE = 'monkeypatch.setitem(vars(vaf), "<name>", fake)'


def _facade_aliases(tree):
    """The names a file binds to the facade module itself, at any level (a test may
    import it inside the function): `import vaf`, `import vaf as x`, and a bare
    `import vaf.core.trust`, which binds `vaf` to the facade too. `import vaf.core.trust
    as t` binds the submodule, not the facade."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "vaf":
                    names.add(alias.asname or "vaf")
                elif alias.name.startswith("vaf.") and not alias.asname:
                    names.add("vaf")
    return names


def _facade_setattrs(source, filename="<test>"):
    """(line, snippet) for every `<x>.setattr(<facade>, ...)` and every
    `<x>.setattr("vaf.<name>", ...)` in `source`."""
    tree = ast.parse(source, filename=filename)
    aliases = _facade_aliases(tree)
    hits = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "setattr" and node.args):
            continue
        target = node.args[0]
        on_module = isinstance(target, ast.Name) and target.id in aliases
        dotted = (isinstance(target, ast.Constant) and isinstance(target.value, str)
                  and target.value.startswith("vaf.") and target.value.count(".") == 1)
        if on_module or dotted:
            hits.append((node.lineno, ast.get_source_segment(source, node) or ""))
    return hits


def test_no_test_patches_a_facade_name_with_setattr():
    found = []
    for path in sorted(_TESTS.rglob("*.py")):
        if path == Path(__file__).resolve():
            continue
        source = path.read_text(encoding="utf-8")
        if "setattr" not in source or "vaf" not in source:
            continue
        for line, snippet in _facade_setattrs(source, str(path)):
            found.append(f"{path.relative_to(_TESTS).as_posix()}:{line}: {snippet.splitlines()[0]}")
    assert not found, (
        "setattr on the vaf facade caches the real value in vars(vaf) on undo, so later "
        f"patches of the core module are bypassed; write {_SAFE} instead:\n" + "\n".join(found))


@pytest.mark.parametrize("source, expected", [
    ('import vaf\ndef t(monkeypatch):\n    monkeypatch.setattr(vaf, "stop_session", f)\n', 1),
    ('def t(monkeypatch):\n    import vaf as v\n    monkeypatch.setattr(v, "x", f, raising=False)\n', 1),
    ('def t(mp):\n    mp.setattr("vaf.answer_confirmation", f)\n', 1),
    ('import vaf\ndef t(monkeypatch):\n    monkeypatch.setitem(vars(vaf), "stop_session", f)\n', 0),
    ('import vaf.core.trust\ndef t(monkeypatch):\n    monkeypatch.setattr(vaf, "x", f)\n', 1),
    ('import vaf.core.trust as trust\ndef t(monkeypatch):\n    monkeypatch.setattr(trust, "x", f)\n', 0),
    ('def t(monkeypatch):\n    monkeypatch.setattr("vaf.core.trust.x", f)\n', 0),
    ('def t(monkeypatch, vaf):\n    monkeypatch.setattr(vaf, "x", f)\n', 0),
])
def test_the_scan_sees_each_shape(source, expected):
    assert len(_facade_setattrs(source)) == expected


def test_the_safe_spelling_leaves_the_facade_lazy():
    """The reason for the rule, measured: before pytest 9.2 setattr's undo caches the value;
    setitem's never does. MUTATION: patch the first half with setattr - red before 9.2."""
    import vaf
    # Light names only: reading `Agent` through __getattr__ would import the whole engine
    # (390 modules) into a process that may not have loaded it. Several candidates, so a
    # different suite order cannot leave the probe without an uncached one.
    light = ("strip_think_blocks", "pending_confirmation", "wait_for_confirmation")
    name = next((n for n in light if n not in vars(vaf)), None)
    assert name, f"every probe name is cached in vars(vaf), a facade patch leaked: {light}"
    mp = pytest.MonkeyPatch()
    try:
        mp.setitem(vars(vaf), name, object())
        mp.undo()
        assert name not in vars(vaf)
        mp.setattr(vaf, name, object(), raising=False)
        mp.undo()
        assert (name in vars(vaf)) == (pytest.version_tuple < (9, 2))
    finally:
        vars(vaf).pop(name, None)
