# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The no-local-model switch of tests/conftest.py follows the suite's helper modules.

A test module that drives its turns through a helper (`app_link_env._run_app_turn`) builds
its agent on the scripted model without naming it, so a guard that read only the module's
own text left the local model allowed there. This module is such a module on purpose: its
one suite import is that helper, it names the primitive nowhere (the word below is built
from two halves), and it imports nothing from conftest, so the switch can only have come
on through the helper. The walk's own cases are in test_scripted_model_guard_walk.py.
"""
import app_link_env  # noqa: F401  (the helper that builds on the scripted model)

TOKEN = "Scripted" + "Backend"


def test_a_module_that_uses_only_the_helper_runs_with_no_local_model():
    """MUTATION: read only the module's own text in `uses_a_scripted_model` - red; restore the
    dummy-key agent in `app_link_env` and drop its scripted model - red on the guard's own
    assertion."""
    from vaf.core import inference_profile

    assert inference_profile.refused_by_environment()
    assert not inference_profile.local_inference_allowed()
    # The premise, checked after the guard so a mutation shows on the guard itself.
    assert TOKEN in open(app_link_env.__file__, encoding="utf-8").read()
