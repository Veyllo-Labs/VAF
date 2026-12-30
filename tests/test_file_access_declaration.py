# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The two properties `file_access` stands on, neither of which existed until this file.

`BaseTool.file_access` turns "this tool touches files" into a declaration and installs the
per-user boundary around `run()`, so it holds on every lane - including the direct `.run()`
calls the coder, the workflow engine and automations make, which no dispatcher ever sees.

It was built and measured, and then three mutations were run against the full suite. One
(breaking the key the wrapper reads) turned nine tests red. The other two stayed GREEN:

  - neutralising the narrowing rule in `user_jail`
  - neutralising the hard error that rejects a mode without an identity

By the house rule those two properties therefore did not exist, however carefully they were
written. This file is what makes them exist. Both are the load-bearing half:

WHY THE HARD ERROR IS LOAD-BEARING. `user_jail` installs nothing for a falsy scope - correct,
because a direct consumer has no user - so a tool that declares a mode but never receives an
identity runs completely unconfined WHILE LOOKING CONFINED. That is the exact failure the
declaration exists to remove, reproduced one layer up. And it would be inherited: custom
tools are loaded as "the first BaseTool subclass found", so a stranger writes one line, reads
in the embedding guide that it confines, and gets nothing. Class-definition time is the only
moment this is noticed before production.

WHY THE NARROWING IS LOAD-BEARING. It closes a widening that is live today rather than a
hypothetical one. The librarian installs the default `write` mode around its whole run; its
read sub-tools enter `read`, which reaches further by the folders of the skills this user may
see. Stated at its true size: those extra roots are skills the caller IS separately entitled
to, decided by another authority - it widened onto the caller's own data, not onto someone
else's. The mechanism is the forbidden one all the same, and the next widening will not be
that harmless.

The last part asks the question the two properties cannot: does every tool that takes a path
DECLARE it? The mechanism was proven on classes this file writes itself, and the guard on the
shared path rule (test_path_tools_ask_the_shared_rule.py) counts a tool as fine once it asks
`is_safe_path`. That rule knows the caller only while a jail is installed, so a tool that asks
without declaring passes both and is confined by neither.
"""
import importlib
import pathlib
import pkgutil
import sys
from unittest.mock import patch

import pytest

from vaf.tools.base import BaseTool
from vaf.tools.filesystem import ReadFileTool, _librarian_scope_ctx, user_jail

SCOPE = "deadbeef-0000-0000-0000-000000000000"   # synthetic; never a real scope UUID


# ── the hard error ───────────────────────────────────────────────────────────

def test_declaring_a_mode_without_an_identity_is_rejected_at_class_definition():
    """The failure this whole declaration exists to prevent, one layer up."""
    with pytest.raises(TypeError) as err:
        class NoIdentity(BaseTool):
            name = "zz_no_identity"
            description = "x"
            parameters = {"type": "object", "properties": {}}
            file_access = "write"

            def run(self, **kwargs):
                return "written"

    msg = str(err.value)
    assert "identity_kwargs" in msg and "UNCONFINED" in msg, (
        f"the error must name what is missing and what happens without it: {msg}"
    )


def test_a_partial_identity_is_rejected_too():
    """A scope alone is not enough: `compute_user_jail` needs the role to recognise a SECOND
    administrator, who would otherwise be jailed here while every other gate treats them as
    a full admin."""
    with pytest.raises(TypeError):
        class ScopeOnly(BaseTool):
            name = "zz_scope_only"
            description = "x"
            parameters = {"type": "object", "properties": {}}
            file_access = "read"
            identity_kwargs = ("user_scope_id",)

            def run(self, **kwargs):
                return "read"


def test_an_unknown_mode_is_rejected():
    """A typo must fail loudly rather than resolve to "no jail" - the same polarity lesson as
    the workflow switch, where a mistyped value silently meant the permissive branch."""
    with pytest.raises(TypeError) as err:
        class BadMode(BaseTool):
            name = "zz_bad_mode"
            description = "x"
            parameters = {"type": "object", "properties": {}}
            file_access = "lesen"
            identity_kwargs = ("user_scope_id", "user_role")

            def run(self, **kwargs):
                return ""

    assert "'read', 'write' or None" in str(err.value)


def test_a_correct_declaration_is_accepted_and_wrapped():
    """The control. Without it every assertion above would also hold for a base class that
    rejected everything."""
    class Fine(BaseTool):
        name = "zz_fine"
        description = "x"
        parameters = {"type": "object", "properties": {}}
        file_access = "read"
        identity_kwargs = ("user_scope_id", "user_role")

        def run(self, **kwargs):
            return "JAILED" if _librarian_scope_ctx.get(None) else "free"

    assert getattr(Fine.run, "_vaf_jailed", False)
    assert Fine().run() == "free", "a direct consumer with no scope must be unaffected"
    assert Fine().run(user_scope_id=SCOPE, user_role="user") == "JAILED"


# ── nesting narrows, asserted on ACCESS rather than on root counts ───────────

def _skill_file(tmp_path):
    d = tmp_path / "skills" / "shared_skill"
    d.mkdir(parents=True)
    f = d / "reference.md"
    f.write_text("skill reference material")
    return d, f


def test_a_read_inside_an_outer_write_jail_cannot_reach_the_skill_folders(tmp_path):
    """THE regression, and deliberately a behavioural test.

    Counting `allowed_roots` would pass while `_librarian_jail_ok` changed shape underneath
    it; what has to stay true is that the ACCESS is refused. The pair matters: the same read
    must succeed without the outer jail, or this would also pass for a rule that simply
    denies everything.
    """
    skill_dir, skill_file = _skill_file(tmp_path)

    with patch("vaf.tools.filesystem._visible_skill_roots", return_value=[skill_dir]):
        alone = ReadFileTool().run(path=str(skill_file), user_scope_id=SCOPE, user_role="user")
        with user_jail(SCOPE, "user", mode="write"):
            nested = ReadFileTool().run(path=str(skill_file), user_scope_id=SCOPE,
                                        user_role="user")

    assert "skill reference material" in alone, (
        f"precondition: read mode reaches visible skill folders on its own - got {alone[:80]!r}"
    )
    assert "denied" in nested.lower() or "[ERROR]" in nested, (
        "the inner read jail added a root the outer write jail did not have; nesting widened"
    )


def test_an_inner_admin_cannot_lift_an_outer_jail():
    """The other direction of the same rule. An inner resolution to admin means "no jail",
    and letting that replace an outer one would turn nesting into an escape hatch."""
    with user_jail(SCOPE, "user", mode="write"):
        outer = _librarian_scope_ctx.get(None)
        with user_jail(SCOPE, "admin", mode="write"):
            inner = _librarian_scope_ctx.get(None)

    assert outer, "precondition: the outer jail is installed"
    assert inner, "the inner admin resolution lifted the outer jail"
    assert inner.get("is_admin") is False


def test_narrowing_does_not_fire_without_an_outer_jail():
    """Guards the control half: the rule must only shrink what it INHERITS. A read tool on
    its own keeps the skill folders, which is the whole reason read mode exists."""
    fake = pathlib.Path("/vaf-test-skill-root")
    with patch("vaf.tools.filesystem._visible_skill_roots", return_value=[fake]):
        with user_jail(SCOPE, "user", mode="read"):
            roots = {str(r) for r in _librarian_scope_ctx.get()["allowed_roots"]}
    assert str(fake) in roots


# ── the class guard: a tool that takes a path declares its mode, or says why not ─────────────

#: The last word of a parameter name that may name a file or folder (`project_path`, `base_dir`).
_PATH_WORDS = frozenset(
    "path paths file files filename filepath dir directory folder folders src dst dest "
    "destination source target cwd attachment attachments workspace root output".split())

_PROJECT_FOLDER = ("the folder is judged for the caller by project_dir_refusal before the work; "
                   "that work is git subprocesses, which an in-process jail cannot see")
_NOTES_FOLDER = ("the folder is judged for the caller by tool_work_folder and its .vaf by "
                 "jail_allows, before anything is created")

#: Tools with such a parameter, or that ask `is_safe_path`, and no `file_access`. Each with the
#: technical reason. The IMAP mailboxes and the paths inside a GitHub repository or a sandbox
#: container are named once, in NOT_A_LOCAL_PATH of the sibling guard.
NO_FILE_ACCESS = {
    # Another boundary, asked for the caller.
    "librarian_agent": "its identity may arrive through the environment of a child process, which "
                       "the declaration cannot see; it installs the same jail by hand around its run",
    "cloud_storage": "save installs the read jail around the one path the model names; around the "
                     "whole run it would refuse the tool's own temporary downloads",
    "render_check": "render_page renders only files below the caller's own project root "
                    "(account_reaches)",
    "coding_agent": "project_path is judged for the caller (jail_allows, write) before a run "
                    "starts; the tools inside carry their own declaration",
    "git_init": _PROJECT_FOLDER,
    "git_add_commit": _PROJECT_FOLDER,
    "git_status": _PROJECT_FOLDER,
    "git_log": _PROJECT_FOLDER,
    "project_history": _PROJECT_FOLDER,
    "project_rollback": _PROJECT_FOLDER,
    "update_codex": _NOTES_FOLDER,
    "add_memory": _NOTES_FOLDER,
    "bash": "the folder it runs in is bound by trusted code and judged for the caller "
            "(run_in_workspace); cwd is a folder inside that jailed shell",
    "thinking_workspace_read": "contained_path holds the path inside the caller's own workspace",
    "thinking_workspace_write": "contained_path holds the path inside the caller's own workspace; "
                                "source is a label of the task",
    # No file of this computer.
    "python_sandbox": "export_files names files inside the run's own container folder; the target "
                      "is always the chat's workspace",
    "sandbox_exec": "cwd is a folder inside the caller's own sandbox container",
    "room_send": "names of files in the room's shared folder, cleaned to relative names and only "
                 "written into the message; nothing is opened",
    "create_agent_workflow": "keep_files only exempts files of the run's own folder from its "
                             "clean-up; output is the name of a step's result",
    "document_editor": "opens nothing: it asks the caller's jail (jail_allows) before it says whether "
                       "the path exists, and the file route that serves the file asks it again",
    "repair_report": "min_words_target is a number of words",
    "research_agent": "min_words_target is a number of words",
    # Written after the tool returned, where a declaration here does not reach: the runner
    # (vaf/core/automation.py) asks the jail of the task's account for every write and every
    # file it sends. See test_automation_report_stays_in_the_account.py.
    "create_automation": "opens nothing: it asks the runner's own question about the path "
                         "(output_path_refusal, over jail_allows) before it stores it",
    "update_automation": "the same question, for the account the stored task runs as",
}


def _parameter_names(schema):
    """Every parameter name of a JSON schema, those of nested objects included."""
    if not isinstance(schema, dict):
        return
    for name, inner in (schema.get("properties") or {}).items():
        yield name
        yield from _parameter_names(inner)
    for key in ("items", "allOf", "anyOf", "oneOf"):
        value = schema.get(key)
        for inner in (value if isinstance(value, list) else [value]):
            yield from _parameter_names(inner)


def _path_parameters(cls):
    from test_path_tools_ask_the_shared_rule import NOT_A_LOCAL_PATH
    return sorted({n for n in _parameter_names(getattr(cls, "parameters", None))
                   if n.lower().rsplit("_", 1)[-1] in _PATH_WORDS
                   and (cls.name, n) not in NOT_A_LOCAL_PATH})


def _touches_paths(cls):
    """The path parameters, or the shared rule asked in the class's own body."""
    import inspect
    asks = ["is_safe_path"] if "is_safe_path(" in inspect.getsource(cls) else []
    return _path_parameters(cls) + asks


def _shipped_tools():
    """Every tool class defined in vaf/tools. An import that fails fails the guard: a module
    skipped in silence would be a tool nobody looked at."""
    import vaf.tools
    modules = {f"vaf.tools.{mod.name}" for mod in pkgutil.iter_modules(vaf.tools.__path__)}
    for name in sorted(modules):
        importlib.import_module(name)

    def below(cls):
        for sub in cls.__subclasses__():
            yield sub
            yield from below(sub)
    # The class the module itself holds: other tests build stand-ins, some of which claim the
    # module of a shipped tool.
    return {c for c in below(BaseTool)
            if c.__module__ in modules and getattr(c, "name", None)
            and getattr(sys.modules[c.__module__], c.__name__, None) is c}


def test_every_tool_that_takes_a_path_declares_its_file_access():
    """A new tool with a path and no declaration is red on the day it is written.

    NAMED BOUNDARY: a path is recognised by its parameter's name. A tool that hides one in a
    free text or under another word is seen only when it asks `is_safe_path` itself."""
    tools = _shipped_tools()
    assert len(tools) > 100, "the collector lost most of the tools"
    undeclared = {c.name: _touches_paths(c) for c in tools
                  if not c.file_access and _touches_paths(c) and c.name not in NO_FILE_ACCESS}
    assert not undeclared, (
        f"tool(s) take a path without declaring file_access: {undeclared}. Without it no "
        "account's boundary is installed around run(), and is_safe_path answers for every "
        'caller alike. Declare identity_kwargs = ("user_role", "user_scope_id") and '
        'file_access = "read" or "write", or name the tool in NO_FILE_ACCESS with the '
        "technical reason."
    )


def test_the_tools_without_a_declaration_are_still_that():
    """The list only shrinks: a tool that declares, lost its path or is gone leaves it."""
    left = {c.name for c in _shipped_tools() if not c.file_access and _touches_paths(c)}
    assert sorted(set(NO_FILE_ACCESS) - left) == []
    for name, reason in NO_FILE_ACCESS.items():
        assert len(reason) > 25, f"{name} is listed without a usable reason"


@pytest.mark.parametrize("schema,found", [
    ({"local_path": {}}, ["local_path"]),
    ({"items": {"type": "array", "items": {"type": "object", "properties": {"src": {}}}}},
     ["src"]),
    ({"file_id": {}, "text": {}}, []),
])
def test_the_guard_recognises_a_path_parameter(schema, found):
    class Probe:
        name = "zz_probe"
        parameters = {"type": "object", "properties": schema}
    assert _path_parameters(Probe) == found
