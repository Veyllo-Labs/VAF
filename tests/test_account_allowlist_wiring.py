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
child is spawned through the package folder (the spawn-shape test here), (iv) the child's
ToolCaller carries scope and role from the env (tests/test_coder_identity_boundary.py and
the librarian's own dispatch tests).
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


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


def test_subagent_children_are_spawned_through_vaf_main():
    """The child lane inherits the registration only because every spawner goes through
    vaf/main.py. That argv is built in ONE place - vaf_command, which runs the package
    folder and with it vaf.main.main (tests/test_start_folder_imports.py) - so the proof
    splits in two: the spawn primitive uses it (vaf/core/subagent_spawn.py), and every
    spawner file uses the primitive instead of a private terminal spawn (a private
    spawn with a different entry module would start children with an EMPTY
    registry - scoped tenants unrestricted inside that child)."""
    spawn_src = (ROOT / "vaf/core/subagent_spawn.py").read_bytes().decode("utf-8", errors="replace")
    assert "cmd_parts = vaf_command(*head)" in spawn_src, (
        "the spawn primitive no longer enters through vaf/main.py - children start "
        "without the account-allowlist registration; register the resolver in the new "
        "entry module and update the module docstring's composition proof"
    )
    spawners = (
        "vaf/tools/coder.py",
        "vaf/tools/librarian.py",
        "vaf/tools/research_agent.py",
        "vaf/tools/document_agent.py",
        "vaf/tools/browser_agent.py",
    )
    missing = []
    for rel in spawners:
        src = (ROOT / rel).read_bytes().decode("utf-8", errors="replace")
        uses_primitive = "spawn_subagent" in src
        legacy_inline = "'-m', 'vaf.main'" in src or '"-m", "vaf.main"' in src
        if not (uses_primitive or legacy_inline):
            missing.append(rel)
        elif "open_new_terminal" in src and not legacy_inline:
            # A file that opens terminals itself while claiming the primitive is
            # a bypass, not a conversion.
            missing.append(rel + " (private open_new_terminal)")
    assert not missing, (
        f"subagent spawners bypass the vaf.main entry: {missing} - their "
        f"children start without the account-allowlist registration; spawn through "
        f"vaf.core.subagent_spawn.spawn_subagent or update the composition proof"
    )
