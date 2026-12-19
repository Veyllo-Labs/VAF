# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""How `uses_a_scripted_model` (tests/conftest.py) walks a module's imports.

Synthetic modules in a scratch directory; the live case, a real module that only imports a
real helper, is test_scripted_model_guard_reads_helpers.py. The primitive's name is built
from two halves so this file's own text does not name it.
"""
from conftest import _SCRIPTED_MODULES, uses_a_scripted_model

TOKEN = "Scripted" + "Backend"


def _write(directory, name, text):
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _fresh(path):
    _SCRIPTED_MODULES.pop(str(path), None)
    return uses_a_scripted_model(path)


def test_a_helper_imported_at_any_depth_counts(tmp_path):
    """From the top, inside a function, two helpers down, and as `import x`. MUTATION: walk
    only the module's top-level statements - red (the function-level import)."""
    _write(tmp_path, "helper_scripted.py", f"from vaf import {TOKEN}\n")
    _write(tmp_path, "helper_middle.py", "from helper_scripted import thing\n")
    top = _write(tmp_path, "test_top.py", "from helper_scripted import thing\n")
    nested = _write(tmp_path, "test_nested.py",
                    "def test_x():\n    from helper_scripted import thing\n")
    deep = _write(tmp_path, "test_deep.py", "import helper_middle\n")
    assert _fresh(top) and _fresh(nested) and _fresh(deep)


def test_every_spelling_of_a_helper_import_counts(tmp_path):
    """Relative imports and `from <package> import <module>`, beside the package-path form.
    MUTATION: drop the per-alias lookup - red (`from . import`, `from pkg import`)."""
    _write(tmp_path, "helper_scripted.py", f"from vaf import {TOKEN}\n")
    _write(tmp_path, "pkg/helper_scripted.py", f"from vaf import {TOKEN}\n")
    _write(tmp_path, "pkg/sub/placeholder.py", "")
    spellings = {
        "test_rel_module.py": "from .helper_scripted import thing\n",
        "test_rel_alias.py": "from . import helper_scripted\n",
        "test_pkg_alias.py": "from pkg import helper_scripted\n",
        "test_pkg_dotted.py": "import pkg.helper_scripted\n",
        "pkg/sub/test_up.py": "from .. import helper_scripted\n",
    }
    for name, text in spellings.items():
        assert _fresh(_write(tmp_path, name, text)), name


def test_the_suite_package_path_resolves(tmp_path):
    """`from tests.app_link_env import ...` and `from tests import app_link_env` name the
    suite's real helper, from anywhere."""
    for text in ("from tests.app_link_env import BOB\n", "from tests import app_link_env\n"):
        assert _fresh(_write(tmp_path, f"test_pkg_{len(text)}.py", text)), text


def test_conftest_is_no_helper(tmp_path):
    """A conftest names the primitive in its own prose and is loaded for every module anyway:
    importing it marks nothing. MUTATION: let conftest count as a helper - red."""
    _write(tmp_path, "conftest.py", f"# builds nothing on {TOKEN}\n")
    for text in ("from conftest import bind_chat_stages\n", "import conftest\n",
                 "from tests.conftest import bind_chat_stages\n", "from tests import conftest\n"):
        assert not _fresh(_write(tmp_path, f"test_conf_{len(text)}.py", text)), text


def test_other_imports_do_not_count_and_a_cycle_ends(tmp_path):
    """Standard library and `vaf` imports name no helper file; two helpers that import each
    other end the walk. MUTATION: drop the `seen` check - the walk never ends."""
    _write(tmp_path, "helper_a.py", "import helper_b\n")
    _write(tmp_path, "helper_b.py", "import helper_a\n")
    plain = _write(tmp_path, "test_plain.py",
                   "import os, json\nfrom vaf.core import agent\nfrom os import path\n"
                   "import helper_a\n")
    broken = _write(tmp_path, "test_broken.py", "def (:\n")
    assert not _fresh(plain)
    assert not _fresh(broken)
    assert not _fresh(tmp_path / "test_missing.py")
