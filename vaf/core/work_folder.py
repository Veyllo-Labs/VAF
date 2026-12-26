# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The folder a turn works in, for a process that serves more than one.

An agent in a terminal works in the folder the terminal was started in, so the process's
current folder answers every question about "here": a relative path, the folder a command runs
in, the project the coder changes, where VAF.md is looked for, the folder the confirmation gate
trusts. A service, or an application with two projects, has one current folder for all of
them and cannot change it for one turn, because other turns run beside it. It declares the
folder instead, for the turn:

    with vaf.work_folder("/home/user/project"):
        agent.run("fix the failing test")

and every one of those questions is answered as in a process started there. With no folder
declared the process's current one counts, as always.

A context variable, like the session and the turn (`vaf.core.subagent_ipc`). Tools run in
copies of the turn's context (`vaf.core.bounded_run`), so they see it, and turns that run at the
same time do not see each other's. NAMED BOUNDARY: a thread that was not given a copy of the
context sees the process's folder.

``VAF_WORK_FOLDER`` carries the folder into a sub-agent's process, whose whole life is one
turn's work. `Platform.open_new_terminal` puts it into the child's environment, and the child
takes it out again at its start (`adopt_inherited_work_folder`). Nobody else reads it: a
command the child runs, a program of somebody else's in it and a `vaf run` typed in a shell
that holds a stale value all work in their own current folder. It is not ``VAF_PARENT_CWD``:
that one is the folder the child process runs in, which names the working memory of an agent
without a chat (`vaf.core.main_persistence`), so parent and child keep sharing one.

WHO ASKS. A function that returns the path it judged resolves against this folder
(`is_safe_path`, `tool_work_folder`, a tool's own resolver). The yes/no questions
(`jail_allows`, `project_dir_refusal`, `is_vaf_state`, `is_host_config`) read a relative path
against the process's folder, so they are asked about an absolute one: a caller that asked them
about a relative path and then opened its text would check one file and open another.
What belongs to the process and not to the turn stays with the current folder: the working
memory of an agent without a chat, the logs, a restart. tests/test_working_folder_readers.py
lists every place that still reads it.

Stdlib only at import, like the one VAF module it takes: the public facade loads it.
"""
from __future__ import annotations

import contextlib
import os
from contextvars import ContextVar
from typing import Iterator

from vaf.core.path_jail import is_remote_path

__all__ = ["WORK_FOLDER_ENV", "adopt_inherited_work_folder", "current_work_folder",
           "declared_work_folder", "in_work_folder", "set_work_folder", "work_folder"]

WORK_FOLDER_ENV = "VAF_WORK_FOLDER"

_declared: ContextVar[str] = ContextVar("vaf_work_folder", default="")
# The folder this process was started to work in: a sub-agent's, for all of its threads.
_inherited = ""


def declared_work_folder() -> str:
    """The folder declared for this turn, or "" when the process's current one counts."""
    return _declared.get() or _inherited


def adopt_inherited_work_folder() -> None:
    """A sub-agent's process, at its start: take over the folder it was started to work in and
    take the variable off the environment, so no command it runs inherits it. As written: a
    folder's name may end in a blank."""
    global _inherited
    _inherited = os.environ.pop(WORK_FOLDER_ENV, "") or _inherited


def current_work_folder() -> str:
    """The folder this turn works in: the declared one, else the process's current folder.

    For a tool that takes a relative path or works "here": in VAF's service the process's
    folder belongs to nobody. Raises what ``os.getcwd()`` raises when that folder is gone."""
    return declared_work_folder() or os.getcwd()


def in_work_folder(path) -> str:
    """``path`` as an absolute path: ``~`` expanded, a relative one read against the folder this
    turn works in. No link is followed and the disk is not asked. A share or device path comes
    back as it is, for the caller's screen to refuse: joined to a folder, on a system without
    them it reads as a name in that folder."""
    text = os.fspath(path)
    if is_remote_path(text):
        return text
    # Joined only to a declared folder, so an absolute path never asks for a current folder
    # that may be gone. Normalised first, as `abspath` does for a process in the folder: on
    # Windows `.\C:\x` becomes `C:\x` that way, which is no name below the folder.
    return os.path.abspath(os.path.join(declared_work_folder(),
                                        os.path.normpath(os.path.expanduser(text))))


def set_work_folder(path) -> None:
    """Declare the folder for this context until the next call; "" or None takes it back. For a
    lane that binds one turn after another (`vaf.core.turn_binding`), with a folder it has
    judged; everybody else uses `work_folder`."""
    _declared.set(os.fspath(path) if path else "")


@contextlib.contextmanager
def work_folder(path) -> Iterator[str]:
    """Everything the agent does inside the ``with`` works in ``path``, whatever folder the
    process runs in. Yields the folder as a real path and puts the one before back on the way
    out, also after an error.

    ``path`` is an existing folder, given as an absolute path (text or a ``Path``); anything
    else raises ``ValueError``. It says where the work happens and gives no access: every tool
    still judges each path for its account."""
    spelled = os.fspath(path) if isinstance(path, (str, os.PathLike)) else None
    if not isinstance(spelled, str) or not os.path.isabs(spelled) or not os.path.isdir(spelled):
        raise ValueError(f"a work folder is an existing folder, given as an absolute path: "
                         f"{path!r}")
    token = _declared.set(os.path.realpath(spelled))
    try:
        yield _declared.get()
    finally:
        _declared.reset(token)
