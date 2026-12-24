# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The harness registers its account-allowlist resolver - on every lane, provably.

The framework primitive (`set_account_allowlist_resolver`) is only as good as the
registration that feeds it: a harness process that forgot to register silently serves
every scoped tenant unrestricted. Registration lives at MODULE level in vaf/main.py
because that module is the one convergence point of every product process - the console
script, tray/web (`vaf tray`), and all subagent children (`vaf subagent run`), both
started through the package folder (vaf/__main__.py imports vaf.main) - while an embedder imports only `vaf` and correctly stays unregistered.

THE LIBRARIAN-CHILD LANE is proven by composition, each conjunct mutation-tested on its
own: (i) the funnel consults the registry (tests/test_tool_account_allowlist.py), (ii) any
process that imports vaf.main has the registry populated (the subprocess test here - and
an older `-m vaf.main` start executes a strict superset of a plain import, so moving the registration
under `if __name__ == "__main__":` turns the plain-import test red), (iii) every subagent
child is started with vaf_command's command line (each place is called here), and running that
line registers the resolvers (the run test here), (iv) the child's ToolCaller carries scope and
role from the env (tests/test_coder_identity_boundary.py and the librarian's own dispatch tests).
"""
import ast
import os
import subprocess
import sys

import pytest

from spawn_sites import ROOT, SITES, recorded_starts, run_site
from vaf.core.python_start import vaf_command


def test_importing_vaf_main_registers_the_harness_resolver():
    """Subprocess on purpose, twice over: in-process, `import vaf.main` is a no-op when an
    earlier test already imported it (sys.modules), and a fresh import would register the
    real resolver into the running suite. VAF_SKIP_DEP_CHECK=1 is load-bearing: it makes
    this test red if the registration ever moves INSIDE bootstrap(), whose early return
    on that flag would skip it on exactly the lanes (CI, app bundles) where it matters.
    The `is` assert pins that the registered object IS the harness resolver, not a
    wrapper that could drift from it.
    """
    script = (
        "import vaf.main\n"
        "from vaf.core.tool_dispatch import (\n"
        "    get_account_allowlist_resolver, get_agent_persona_resolver,\n"
        "    get_workflow_allowlist_resolver)\n"
        "from vaf.auth.permissions import resolve_allowed_tools, resolve_allowed_workflows\n"
        "from vaf.auth.user_workspace import agent_display_name\n"
        "assert get_account_allowlist_resolver() is resolve_allowed_tools, (\n"
        "    'vaf.main did not register the harness account-allowlist resolver')\n"
        "assert get_workflow_allowlist_resolver() is resolve_allowed_workflows, (\n"
        "    'vaf.main did not register the harness workflow-allowlist resolver')\n"
        "assert get_agent_persona_resolver() is agent_display_name, (\n"
        "    'vaf.main did not register the persona resolver - every agent would '\n"
        "    'introduce itself to rooms as the product name')\n"
        "print('REGISTERED_OK')\n"
    )
    env = dict(os.environ)
    env["VAF_SKIP_DEP_CHECK"] = "1"
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True, text=True, timeout=300, cwd=str(ROOT), env=env,
    )
    assert result.returncode == 0, (
        "importing vaf.main no longer registers the harness resolver - every scoped "
        "tenant in every product process would run unrestricted.\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )
    assert "REGISTERED_OK" in result.stdout


@pytest.mark.parametrize("site", SITES)
def test_subagent_children_are_spawned_through_vaf_main(monkeypatch, tmp_path, site):
    """The child lane inherits the registration only because every place that starts a child
    does it with vaf_command, which runs the package folder and with it vaf.main.main. Each
    place is called through its product code and its real command line is compared. The opener
    hands that list to the program as it is, piped and in a window
    (tests/test_spawn_without_a_shell.py). MUTATION: start another module in spawn_subagent -
    red."""
    for name in ("VAF_IN_SUBAGENT_TERMINAL", "VAF_IN_WORKFLOW_TERMINAL"):
        monkeypatch.setenv(name, "")
    starts = recorded_starts(monkeypatch.setattr, tmp_path)
    run_site(site, "build the report", monkeypatch.setattr, tmp_path)
    (argv, _title, _env), = starts.opened
    entry = vaf_command()
    assert argv[:len(entry)] == entry and argv[len(entry)] in ("subagent", "workflow"), (
        f"{site}: the child does not enter through vaf/main.py and would start without the "
        "account-allowlist registration")


def test_the_program_a_child_is_started_with_registers_the_resolver(tmp_path):
    """The command line itself, run in a fresh interpreter up to its `--help`: afterwards the
    resolvers are there. MUTATION: let vaf/__main__.py run another module's app - red."""
    program = vaf_command("subagent", "run", "coding_agent", "--help")[1:]
    script = (
        "import runpy, sys\n"
        f"sys.argv = {program!r}\n"
        "try:\n"
        "    runpy.run_path(sys.argv[0], run_name='__main__')\n"
        "except SystemExit as end:\n"
        "    assert not end.code, end.code\n"
        "from vaf.core.tool_dispatch import (get_account_allowlist_resolver,\n"
        "                                    get_workflow_allowlist_resolver)\n"
        "tools, workflows = get_account_allowlist_resolver(), get_workflow_allowlist_resolver()\n"
        "from vaf.auth.permissions import resolve_allowed_tools, resolve_allowed_workflows\n"
        "assert tools is resolve_allowed_tools and workflows is resolve_allowed_workflows\n"
        "print('REGISTERED_OK')\n"
    )
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=300, cwd=str(tmp_path),
                          env={**os.environ, "VAF_SKIP_DEP_CHECK": "1"})
    assert done.returncode == 0 and "REGISTERED_OK" in done.stdout, (done.stdout[-1000:], done.stderr[-3000:])


def test_nothing_else_opens_a_process_of_vafs_own():
    """The spawn primitive and the automation window (its command line:
    tests/test_start_folder_imports.py) are the only two that call the opener. The places that
    call the primitive: tests/test_spawn_without_a_shell.py. MUTATION: open one elsewhere - red."""
    callers = []
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if "open_new_terminal" in source:
            callers += [path.relative_to(ROOT).as_posix() for node in ast.walk(ast.parse(source))
                        if isinstance(node, ast.Attribute) and node.attr == "open_new_terminal"]
    assert callers == ["vaf/core/automation.py", "vaf/core/subagent_spawn.py"]
