# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Contract: BaseTool declarations, the file_access hard error, self.log(), user_jail, is_vaf_state,
open_for_write.

docs/EMBEDDING.md ("Writing a tool" plus the multi-tenant identity_kwargs /
file_access block) promises a stranger three things pinned here: the declarative
class attributes a tool sets and their defaults, the class-definition-time
TypeError that stops a file_access declaration from running UNCONFINED, and the
two supported runtime helpers - self.log(message) and vaf.user_jail. Error
messages are pinned by substring only; the exact prose may be reworded.
"""
import inspect
import os
from pathlib import Path

import pytest

import vaf
from vaf import BaseTool

# Synthetic scope (repo convention): obviously fake, can never collide with a
# host machine's configured local_admin_scope_id, so the jail resolves non-admin.
SYNTHETIC_SCOPE = "deadbeef-0000-0000-0000-000000000000"


class ZzContractProbeTool(BaseTool):
    """Minimal concrete tool for the log/schema pins.

    Synthetic zz_ name: module-scope BaseTool subclasses are safe (no global
    registry at class-definition time), but the name must stay clear of the
    repo's roster-scanning tests when this suite runs in-repo.
    """

    name = "zz_contract_probe"
    description = "Probe tool for the embedder contract suite"

    def run(self, **kwargs) -> str:
        return "ok"


@pytest.fixture()
def _debug_logging_on(monkeypatch):
    """Force the debug-log switch on for the self.log() pins.

    The switch reads the host's config file (default True); a host that turned
    debug_logs_enabled off would fail every log-write assertion without this.
    The pin here is the WRITE path, not the switch.
    """
    import vaf.core.log_helper as log_helper  # test-harness seam: the switch self.log() consults

    monkeypatch.setattr(log_helper, "is_debug_logging_enabled", lambda: True)


def _tool_log_lines(log_dir):
    files = sorted(Path(log_dir).glob("tools_*.log"))
    assert files, f"self.log() wrote no tools_<date>.log in {log_dir}"
    assert len(files) == 1
    return files[0].read_text(encoding="utf-8").splitlines()


# -- 1. Declarative class attributes ----------------------------------------


def test_basetool_ships_the_documented_declaration_defaults():
    """EMBEDDING.md tells a tool author which knobs exist and that omitting one
    means the safe default; renaming or re-defaulting any of these breaks every
    third-party tool that relied on the documented default."""
    assert BaseTool.permission_level == "read"
    assert BaseTool.side_effect_class == "none"
    assert BaseTool.admin_only is False
    assert BaseTool.coder_only is False
    assert BaseTool.channel_restrictions == ()
    assert BaseTool.identity_kwargs == ()
    assert BaseTool.file_access is None
    assert BaseTool.input_examples == []
    assert BaseTool.result_is_deliverable is False
    assert BaseTool.failure_openers == ()
    assert BaseTool.category == "general"
    assert isinstance(BaseTool.parameters, dict)


def test_run_is_abstract_and_a_runless_subclass_cannot_be_instantiated():
    """run() is the one method a tool MUST implement; a BaseTool that silently
    accepted a runless subclass would defer the failure to dispatch time."""
    assert inspect.isabstract(BaseTool)

    class ZzNoRunTool(BaseTool):
        name = "zz_no_run"

    with pytest.raises(TypeError):
        ZzNoRunTool()


# -- 2. file_access declaration: hard error at class definition time ---------


def test_an_invalid_file_access_mode_raises_typeerror_at_class_definition():
    """The mode vocabulary is closed; a typo must fail when the class is
    defined, not silently run without a boundary."""
    with pytest.raises(TypeError, match=r"'read', 'write' or None"):

        class ZzBadModeTool(BaseTool):
            name = "zz_bad_mode"
            file_access = "lesen"

            def run(self, **kwargs) -> str:
                return ""


def test_file_access_without_identity_kwargs_raises_the_unconfined_typeerror():
    """Documented hard error: without identity_kwargs the dispatcher passes no
    scope, user_jail installs nothing, and the tool would run UNCONFINED while
    looking confined. Class-definition time is the only moment before
    production where that is noticed."""
    with pytest.raises(TypeError) as excinfo:

        class ZzUnconfinedTool(BaseTool):
            name = "zz_unconfined"
            file_access = "write"

            def run(self, **kwargs) -> str:
                return ""

    message = str(excinfo.value)
    assert "identity_kwargs" in message
    assert "UNCONFINED" in message


def test_a_partial_identity_declaration_is_rejected_the_same_way():
    """Both 'user_scope_id' AND 'user_role' are required: the jail resolves
    admin-ness from the role, so a scope-only declaration is still a gap."""
    with pytest.raises(TypeError) as excinfo:

        class ZzHalfDeclaredTool(BaseTool):
            name = "zz_half_declared"
            file_access = "write"
            identity_kwargs = ("user_scope_id",)

            def run(self, **kwargs) -> str:
                return ""

    message = str(excinfo.value)
    assert "identity_kwargs" in message
    assert "UNCONFINED" in message


def test_the_full_identity_declaration_defines_cleanly_for_both_modes():
    """The accepted control case: the pairing EMBEDDING.md tells an author to
    write must keep defining without error, for 'read' and 'write' alike."""
    for mode in ("read", "write"):

        class ZzDeclaredTool(BaseTool):
            name = f"zz_declared_{mode}"
            file_access = mode
            identity_kwargs = ("user_scope_id", "user_role")

            def run(self, **kwargs) -> str:
                return ""

        assert issubclass(ZzDeclaredTool, BaseTool)


# -- 3. self.log() ------------------------------------------------------------


def test_self_log_writes_one_line_with_the_tool_name_to_the_dated_tools_log(
    contract_log_dir, _debug_logging_on
):
    """The supported way for a tool to log: tools_<date>.log in the VAF log
    directory (VAF_LOG_DIR redirect honored), tool name filled in."""
    ZzContractProbeTool().log("probe message")
    lines = _tool_log_lines(contract_log_dir)
    assert len(lines) == 1
    assert "[zz_contract_probe]" in lines[0]
    assert "probe message" in lines[0]


def test_self_log_never_raises_and_keeps_every_entry_on_one_line(
    contract_log_dir, _debug_logging_on
):
    """Documented: log() never raises - a broken log line must not be able to
    fail a tool call - and one call is one line, so a multiline message cannot
    corrupt the line-oriented log file."""
    tool = ZzContractProbeTool()
    tool.log(None)
    tool.log([1, "two", {"three": 3}])
    tool.log("first half\nsecond half\rthird piece")
    lines = _tool_log_lines(contract_log_dir)
    assert len(lines) == 3, "each log() call must append exactly one line"
    multiline_entry = lines[2]
    assert "first half" in multiline_entry
    assert "second half" in multiline_entry
    assert "third piece" in multiline_entry


def test_self_log_truncates_a_very_long_message(contract_log_dir, _debug_logging_on):
    """Domain logs have no rotation, so an unbounded message would be an
    unbounded file; the exact cap value is incidental, the truncation is not."""
    ZzContractProbeTool().log("x" * 50_000)
    lines = _tool_log_lines(contract_log_dir)
    assert len(lines) == 1
    assert len(lines[0]) < 10_000, "a 50k message must be truncated on disk"


# -- 4. get_schema() ----------------------------------------------------------


def test_get_schema_returns_the_openai_function_shape():
    """Tool schemas cross into every provider backend in this exact envelope;
    a reshaped dict breaks each embedder's own schema plumbing."""
    schema = ZzContractProbeTool().get_schema()
    assert schema["type"] == "function"
    function = schema["function"]
    assert function["name"] == "zz_contract_probe"
    assert isinstance(function["description"], str) and function["description"]
    assert isinstance(function["parameters"], dict)


# -- 5. user_jail --------------------------------------------------------------


def test_user_jail_is_callable_from_the_facade_and_a_falsy_scope_is_a_no_op():
    """Documented direct-consumer case (coder, workflow engine, automations):
    no scope means no jail, and the context manager must still enter and exit
    cleanly rather than force callers to special-case scopeless runs."""
    assert callable(vaf.user_jail)
    with vaf.user_jail("", None):
        pass


def test_user_jail_write_mode_enters_and_exits_cleanly_without_touching_the_filesystem(
    monkeypatch,
):
    """mode='write' is pure path composition: entering the jail must need no
    real per-user directories, so an embedder can wrap any tool body without
    provisioning anything first. Pinned by recording every directory-creation
    attempt during a steady-state entry."""
    jail = vaf.user_jail
    with jail(SYNTHETIC_SCOPE, "user", mode="write"):
        pass  # warm-up: the jail's function-local imports resolve before we patch
    created = []
    monkeypatch.setattr(Path, "mkdir", lambda self, *a, **k: created.append(str(self)))
    monkeypatch.setattr(os, "makedirs", lambda *a, **k: created.append(str(a[0]) if a else "?"))
    monkeypatch.setattr(os, "mkdir", lambda *a, **k: created.append(str(a[0]) if a else "?"))
    with jail(SYNTHETIC_SCOPE, "user", mode="write"):
        pass
    assert created == [], f"user_jail(mode='write') created directories: {created}"


def test_user_jail_mode_is_keyword_only():
    """The signature is user_jail(user_scope_id, user_role=None, *, mode=...);
    a positional third argument must fail loudly instead of being read as a
    mode, because a silent reinterpretation would change which roots a tool
    may touch."""
    with pytest.raises(TypeError):
        with vaf.user_jail(SYNTHETIC_SCOPE, "user", "write"):
            pass


# -- 6. jail_allows ------------------------------------------------------------


@pytest.fixture()
def _scratch_documents(tmp_path, monkeypatch):
    """The per-account tree lives under the home's Documents; point both home variables
    at a scratch directory (Path.home() reads USERPROFILE on Windows, HOME elsewhere)."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return tmp_path / "Documents"


def test_jail_allows_lets_an_account_reach_its_own_tree_in_both_modes(_scratch_documents):
    """The documented question a route asks before serving or storing a file for an
    account: its own project tree is inside, for reading and for writing. The file need
    not exist yet - a save route asks before it creates."""
    own = _scratch_documents / "VAF_Projects" / "deadbeef" / "chat" / "notes.md"
    for mode in ("read", "write"):
        assert vaf.jail_allows(own, user_scope_id=SYNTHETIC_SCOPE, user_role="user", mode=mode)


def test_jail_allows_refuses_another_account_and_the_owner_home(_scratch_documents):
    """Another account's tree and the machine owner's own documents are outside every
    non-admin account's boundary."""
    other = _scratch_documents / "VAF_Projects" / "ffff0000" / "report.docx"
    owner = _scratch_documents / "taxes.pdf"
    for target in (other, owner):
        assert not vaf.jail_allows(target, user_scope_id=SYNTHETIC_SCOPE, user_role="user")


def test_jail_allows_with_no_scope_is_unconfined_like_user_jail(_scratch_documents):
    """Same meaning as user_jail's falsy scope: a direct consumer with no account. A
    request lane refuses a scope-less account before it asks - documented, not enforced
    here, because this function cannot tell those two cases apart."""
    assert vaf.jail_allows(_scratch_documents / "taxes.pdf", user_scope_id="", user_role=None)


def test_jail_allows_takes_the_identity_by_keyword_only():
    """A positional scope or role would be one transposition away from asking about the
    wrong account."""
    with pytest.raises(TypeError):
        vaf.jail_allows("/tmp/x", SYNTHETIC_SCOPE)


# -- 6b. walk_allowed ----------------------------------------------------------


class _CountLinesBelow(vaf.BaseTool):
    """The example of docs/EMBEDDING.md, "A tool that walks a folder"."""
    name = "count_lines_below"
    description = "Counts the lines of every Python file below a folder."
    identity_kwargs = ("user_scope_id", "user_role")
    file_access = "read"
    parameters = {"type": "object", "properties": {"folder": {"type": "string"}},
                  "required": ["folder"]}

    def run(self, folder, **who):
        try:
            walk = vaf.walk_allowed(folder, skip=lambda name: name.startswith("."),
                                    wanted=lambda name: name.endswith(".py"))
            lines = 0
            for here, dirs, files in walk:
                for entry in files:
                    with entry.open() as f:
                        lines += sum(1 for _ in f)
        except vaf.PathEscape as refused:
            return f"Error: {refused}"
        return f"{lines} lines, {walk.left_out} entries left out"


def test_walk_allowed_gives_a_tool_what_its_caller_may_read(_scratch_documents):
    """Every entry below the folder is judged, not the folder alone; a refused start raises
    PathEscape with a sentence for the model."""
    projects = _scratch_documents / "VAF_Projects"
    mine, other = projects / "deadbeef" / "site", projects / "ffff0000" / "site"
    for folder in (mine / "src", mine / "node_modules", other):
        folder.mkdir(parents=True)
    (mine / "src" / "app.py").write_text("a = 1\nb = 2\n")
    (mine / "node_modules" / "x.py").write_text("x = 1\n")
    (other / "theirs.py").write_text("t = 1\n")
    expected = 1
    try:
        (mine / "theirs.py").symlink_to(other / "theirs.py")
        expected = 2
    except (OSError, NotImplementedError):
        pass                                    # a host without links: one entry less
    caller = vaf.ToolCaller({"count_lines_below": _CountLinesBelow()},
                            user_scope_id=SYNTHETIC_SCOPE, user_role="user")
    assert caller.execute("count_lines_below", {"folder": str(mine)}) == (
        f"2 lines, {expected} entries left out")
    assert caller.execute("count_lines_below", {"folder": str(other)}).startswith(
        "Error: Access denied")


def test_the_entries_of_walk_allowed(tmp_path):
    """The documented attributes, the steering through `dirs` and a file as the start."""
    (tmp_path / "keep").mkdir()
    (tmp_path / "leave").mkdir()
    (tmp_path / "keep" / "a.txt").write_text("text")
    (tmp_path / "leave" / "b.txt").write_text("text")
    seen = {}
    for folder, dirs, files in vaf.walk_allowed(str(tmp_path), stats=True):
        dirs[:] = [d for d in dirs if d.name == "keep"]
        seen.update({e.path: e for e in dirs + files})
    assert sorted(seen) == [str(tmp_path / "keep"), str(tmp_path / "keep" / "a.txt")]
    entry = seen[str(tmp_path / "keep" / "a.txt")]
    assert (entry.name, entry.is_file, entry.is_dir, entry.is_link) == ("a.txt", True, False, False)
    assert entry.stat().st_size == 4
    with entry.open() as fh:
        assert fh.read() == b"text"
    ((_folder, _dirs, files),) = list(vaf.walk_allowed(entry.path))
    assert [f.path for f in files] == [entry.path]


class _ReadWorkbook(vaf.BaseTool):
    """The example of docs/EMBEDDING.md, "A tool that reads one file"."""
    name = "read_workbook_file"
    description = "Shows an Excel workbook."
    identity_kwargs = ("user_scope_id", "user_role")
    file_access = "read"
    parameters = {"type": "object", "properties": {"path": {"type": "string"}},
                  "required": ["path"]}

    def run(self, path, **who):
        try:
            entry = vaf.walk_allowed(path).start()
            if not entry.is_file:
                return "Error: there is no such file."
            with entry.open() as fh:
                return vaf.workbook_text(fh, queue_key=who.get("user_scope_id"))
        except (vaf.PathEscape, OSError, vaf.OfficeFileUnreadable) as e:
            return f"Error: {vaf.describe_error(e)}"


def test_a_judged_entry_goes_into_a_document_reader(_scratch_documents, monkeypatch):
    """One file for a caller, judged once and read as the file that was judged: the readers
    accept what `entry.open()` gives."""
    openpyxl = pytest.importorskip("openpyxl")
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "0")
    projects = _scratch_documents / "VAF_Projects"
    for name in ("deadbeef", "ffff0000"):
        (projects / name).mkdir(parents=True)
        book = openpyxl.Workbook()
        book.active["A1"] = f"text of {name}"
        book.save(projects / name / "book.xlsx")
    caller = vaf.ToolCaller({"read_workbook_file": _ReadWorkbook()},
                            user_scope_id=SYNTHETIC_SCOPE, user_role="user")

    def read(path):
        return caller.execute("read_workbook_file", {"path": str(path)})

    assert "text of deadbeef" in read(projects / "deadbeef" / "book.xlsx")
    assert read(projects / "ffff0000" / "book.xlsx").startswith("Error: Access denied")
    assert read(projects / "deadbeef" / "none.xlsx") == "Error: there is no such file."


def test_an_open_file_is_a_source_like_a_path(tmp_path, monkeypatch):
    """Read from its start whatever its position, and left open for whoever opened it."""
    openpyxl = pytest.importorskip("openpyxl")
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "0")
    book = openpyxl.Workbook()
    book.active["A1"] = "a cell"
    path = tmp_path / "book.xlsx"
    book.save(path)
    with open(path, "rb") as fh:
        fh.seek(9)
        assert vaf.workbook_text(fh) == vaf.workbook_text(path)
        assert vaf.read_workbook(fh).to_dict() == vaf.read_workbook(path).to_dict()
        assert vaf.open_workbook(fh).active["A1"].value == "a cell"
        assert not fh.closed


# -- 7. is_vaf_state -----------------------------------------------------------


def test_is_vaf_state_answers_for_the_data_and_config_folders(tmp_path, monkeypatch):
    """The documented question a write surface asks: VAF's data folder (where its custom
    tools run from), its config folder (the tool grants) and ~/.vaf are VAF's own state,
    the people's Documents are not. The path need not exist yet."""
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(tmp_path / "home"))
    for var in ("XDG_DATA_HOME", "LOCALAPPDATA"):
        monkeypatch.setenv(var, str(tmp_path / "data"))
    for var in ("XDG_CONFIG_HOME", "APPDATA"):
        monkeypatch.setenv(var, str(tmp_path / "config"))
    assert vaf.is_vaf_state(tmp_path / "data" / "vaf" / "custom_tools" / "x.py")
    assert vaf.is_vaf_state(str(tmp_path / "config" / "vaf" / "trust" / "a.json"))
    assert vaf.is_vaf_state(tmp_path / "home" / ".vaf" / "skills" / "s" / "SKILL.md")
    assert not vaf.is_vaf_state(tmp_path / "home" / "Documents" / "VAF_Projects" / "p" / "a.py")
    assert not vaf.is_vaf_state(tmp_path / "data" / "other" / "x.py")


# -- 8. open_for_write ---------------------------------------------------------


def test_open_for_write_writes_an_ordinary_file_and_refuses_a_link(tmp_path, monkeypatch):
    """The documented open for a path someone else chose: a regular file is written (text
    and binary), a link at the name is refused as WriteRefused (a PermissionError) and its
    target is left untouched."""
    for var in ("XDG_DATA_HOME", "LOCALAPPDATA"):
        monkeypatch.setenv(var, str(tmp_path / "data"))
    with vaf.open_for_write(tmp_path / "a.txt", "w", encoding="utf-8") as fh:
        fh.write("hello")
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "hello"
    with vaf.open_for_write(str(tmp_path / "b.bin")) as fh:
        fh.write(b"\x00")
    target = tmp_path / "elsewhere.txt"
    target.write_text("kept")
    try:
        os.symlink(target, tmp_path / "link.txt")
    except (OSError, NotImplementedError):
        pytest.skip("this host cannot create symlinks")
    with pytest.raises(vaf.WriteRefused):
        vaf.open_for_write(tmp_path / "link.txt")
    assert isinstance(vaf.WriteRefused("x"), PermissionError)
    assert target.read_text() == "kept"


def test_open_for_write_with_dir_fd_writes_in_the_held_folder(tmp_path, monkeypatch):
    """`dir_fd`: the file is opened relative to the caller's folder handle, not through the
    folder's path; another folder moved to the name is not touched. Without folder handles
    the keyword is refused."""
    for var in ("XDG_DATA_HOME", "LOCALAPPDATA"):
        monkeypatch.setenv(var, str(tmp_path / "data"))
    from vaf.core import path_jail
    held = tmp_path / "held"
    held.mkdir()
    if not path_jail._DIR_FD:
        with pytest.raises(ValueError):
            vaf.open_for_write(held / "a.txt", dir_fd=0)
        return
    fd = os.open(str(held), os.O_RDONLY)
    try:
        os.rename(held, tmp_path / "aside")
        held.mkdir()
        with vaf.open_for_write(held / "a.txt", "w", encoding="utf-8", dir_fd=fd) as fh:
            fh.write("mine")
    finally:
        os.close(fd)
    assert (tmp_path / "aside" / "a.txt").read_text(encoding="utf-8") == "mine"
    assert not (held / "a.txt").exists()


def test_open_for_write_appends_and_refuses_a_link_the_same_way(tmp_path, monkeypatch):
    """"a" and "ab" append to an existing file (never truncate it) with the same checks:
    a link at the name is refused and its target left untouched.
    MUTATION: truncate in append mode too - red."""
    for var in ("XDG_DATA_HOME", "LOCALAPPDATA"):
        monkeypatch.setenv(var, str(tmp_path / "data"))
    (tmp_path / "log.txt").write_text("one\n", encoding="utf-8")
    with vaf.open_for_write(tmp_path / "log.txt", "a", encoding="utf-8") as fh:
        fh.write("two\n")
    with vaf.open_for_write(tmp_path / "log.txt", "ab") as fh:
        fh.write(b"three\n")
    assert (tmp_path / "log.txt").read_bytes().replace(b"\r\n", b"\n") == b"one\ntwo\nthree\n"
    with pytest.raises(ValueError):
        vaf.open_for_write(tmp_path / "log.txt", "r")
    target = tmp_path / "elsewhere.txt"
    target.write_text("kept")
    try:
        os.symlink(target, tmp_path / "link.txt")
    except (OSError, NotImplementedError):
        pytest.skip("this host cannot create symlinks")
    with pytest.raises(vaf.WriteRefused):
        vaf.open_for_write(tmp_path / "link.txt", "a", encoding="utf-8")
    assert target.read_text() == "kept"


def test_open_for_write_refuses_vafs_own_data(tmp_path, monkeypatch):
    for var in ("XDG_DATA_HOME", "LOCALAPPDATA"):
        monkeypatch.setenv(var, str(tmp_path / "data"))
    (tmp_path / "data" / "vaf" / "custom_tools").mkdir(parents=True)
    with pytest.raises(vaf.WriteRefused):
        vaf.open_for_write(tmp_path / "data" / "vaf" / "custom_tools" / "x.py")
    assert not (tmp_path / "data" / "vaf" / "custom_tools" / "x.py").exists()


@pytest.mark.parametrize("asked, subject, now, now_subject, refused", [
    (None, None, "First connection to h2", None, False),   # not consulted: nothing to compare
    ("", None, None, None, False),                         # nothing asked, nothing asked now
    ("First connection to h1", None, "First connection to h1", None, False),
    ("First connection to h1", None, "First connection to h2", None, True),
    ("", None, "First connection to h2", None, True),     # a server forgotten since the gate
    ("", "h1", None, "h1", False),
    ("", "h1", None, "h2", True),                          # a stored value changed since
])
def test_changed_since_asked_refuses_exactly_when_the_question_or_its_subject_moved(
        asked, subject, now, now_subject, refused):
    """EMBEDDING.md: `self.changed_since_asked(kwargs, now, subject)` returns a refusal text
    when the question the funnel put (`_call_question`) or what it covered (`_call_subject`)
    differs from the one `run` computes, else None, and None when nothing was asked."""
    kwargs = {"_call_question": asked}
    if subject is not None:
        kwargs["_call_subject"] = subject
    out = ZzContractProbeTool().changed_since_asked(kwargs, now, now_subject)
    assert (out is not None) is refused
    if refused:
        assert out.startswith("Error:") and "h2" not in out, "the refusal names no value"


@pytest.mark.parametrize("kwargs, may", [
    ({"_call_confirmed": True, "_call_question": "First connection to h"}, True),
    ({"_call_confirmed": True}, True),
    ({"_call_confirmed": True, "_call_question": None}, True),
    ({"_call_confirmed": True, "_call_question": ""}, False),
    ({"_call_confirmed": False, "_call_question": "First connection to h"}, False),
    ({}, False),
])
def test_first_contact_confirmed_is_the_documented_truth_table(kwargs, may):
    """EMBEDDING.md: `self.first_contact_confirmed(kwargs)` is True when the call is confirmed
    and the question put was the tool's own, or no question was consulted (a direct call or
    an authorizer's allow()); False when nothing of its own was asked ("") or the call is not
    confirmed."""
    assert ZzContractProbeTool().first_contact_confirmed(kwargs) is may
