# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The no-local-model switch of tests/conftest.py follows the suite's helper modules.

A test module that drives its turns through a helper (`app_link_env._run_app_turn`) builds
its agent on the scripted model without naming it, so a guard that read only the module's
own text left the local model allowed there. This module is such a module on purpose: it
names the primitive nowhere (the word is built from two halves below), and it imports a
helper that does.
"""
import app_link_env  # noqa: F401  (the helper that builds on the scripted model)
from conftest import _SCRIPTED_MODULES, uses_a_scripted_model

# Built from halves, so this file's own text never names the primitive and the live test
# below proves the helper, not this module, switched the guard on.
TOKEN = "Scripted" + "Backend"


def test_a_module_that_uses_only_the_helper_runs_with_no_local_model():
    """MUTATION: read only the module's own text in `uses_a_scripted_model` - red; restore the
    dummy-key agent in `app_link_env` and drop its scripted model - red."""
    from vaf.core import inference_profile

    assert inference_profile.refused_by_environment()
    assert not inference_profile.local_inference_allowed()
    # The premise: the helper, and only the helper, names it.
    assert TOKEN in open(app_link_env.__file__, encoding="utf-8").read()


def _write(directory, name, text):
    path = directory / name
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


def test_the_suite_package_path_resolves(tmp_path):
    """`from tests.app_link_env import ...` names the same helper as `from app_link_env`."""
    module = _write(tmp_path, "test_pkg.py", "from tests.app_link_env import BOB\n")
    assert _fresh(module)


def test_other_imports_do_not_count_and_a_cycle_ends(tmp_path):
    """Standard library, `vaf` and relative imports name no helper file; two helpers that
    import each other end the walk. MUTATION: drop the `seen` check - the walk never ends."""
    _write(tmp_path, "helper_a.py", "import helper_b\n")
    _write(tmp_path, "helper_b.py", "import helper_a\n")
    plain = _write(tmp_path, "test_plain.py",
                   "import os, json\nfrom vaf.core import agent\nfrom . import x\nimport helper_a\n")
    broken = _write(tmp_path, "test_broken.py", "def (:\n")
    assert not _fresh(plain)
    assert not _fresh(broken)
    assert not _fresh(tmp_path / "test_missing.py")
