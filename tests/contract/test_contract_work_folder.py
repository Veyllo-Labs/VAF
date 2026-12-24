# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The embedder contract for `vaf.work_folder` and `vaf.current_work_folder`
(docs/EMBEDDING.md, "One process, several project folders").

One process, two projects, and a tool of a stranger's own that takes a relative path: all of it
from the FACADE alone.
"""
import contextvars
import os
import subprocess
import sys
import textwrap
import threading

import pytest

import vaf


@pytest.fixture
def projects(tmp_path, monkeypatch):
    for name in ("alpha", "beta", "process"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "notes.txt").write_text(name, encoding="utf-8")
    monkeypatch.chdir(tmp_path / "process")
    return [os.path.realpath(tmp_path / name) for name in ("alpha", "beta")]


class ReadNote(vaf.BaseTool):
    name = "read_note"
    description = "Reads a text file of the project."
    parameters = {"type": "object", "properties": {"path": {"type": "string"}},
                  "required": ["path"]}

    def run(self, path, **_who):
        with open(os.path.join(vaf.current_work_folder(), path), encoding="utf-8") as f:
            return f.read()


def test_the_names_resolve_from_the_facade():
    import vaf.core.work_folder as wf
    assert vaf.work_folder is wf.work_folder
    assert vaf.current_work_folder is wf.current_work_folder


def test_a_tool_reads_the_declared_projects_file(projects):
    """Through `ToolCaller`, whose worker thread sees the folder too."""
    tools = vaf.ToolCaller({"read_note": ReadNote()})
    answers = [tools.execute("read_note", {"path": "notes.txt"})]
    for folder in projects:
        with vaf.work_folder(folder):
            answers.append(tools.execute("read_note", {"path": "notes.txt"}))
    assert answers == ["process", "alpha", "beta"]


def test_the_with_yields_the_folder_and_restores_the_one_before(projects):
    alpha, beta = projects
    with vaf.work_folder(alpha) as named:
        assert named == vaf.current_work_folder() == alpha
        with pytest.raises(KeyError):
            with vaf.work_folder(beta):
                raise KeyError("stop")
        assert vaf.current_work_folder() == alpha
    assert vaf.current_work_folder() == os.getcwd()


@pytest.mark.parametrize("wrong", [None, 7, b"/", "alpha", "", os.path.join(os.path.abspath(os.sep), "no", "such")])
def test_anything_but_an_existing_absolute_folder_is_refused(projects, wrong):
    with pytest.raises(ValueError):
        with vaf.work_folder(wrong):
            pass


def test_a_thread_needs_a_copy_of_the_context(projects):
    seen = []

    def look():
        seen.append(vaf.current_work_folder())

    with vaf.work_folder(projects[0]):
        for target in (look, contextvars.copy_context().run):
            args = (look,) if target is not look else ()
            thread = threading.Thread(target=target, args=args)
            thread.start()
            thread.join()
    assert seen == [os.getcwd(), projects[0]]


def test_importing_the_pair_loads_no_engine():
    code = textwrap.dedent("""
        import sys, vaf
        vaf.work_folder, vaf.current_work_folder()
        assert "vaf.core.agent" not in sys.modules
    """)
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          env={**os.environ})
    assert done.returncode == 0, done.stderr
