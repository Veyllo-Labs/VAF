# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The end of a process stops the local model server once, however many agents it built.

Whether another VAF process still uses the server is asked twice, with a wait before each look.
Every agent asked it for itself: 0.5 s and more per agent, 2.6 s on Windows, one after the other,
in a process that built many (vaf/core/agent.py `_exit_cleanup`).

A process whose agents never used that server does none of it: the server is another program's.
"""
from types import SimpleNamespace

import pytest

import vaf
from fake_clock import only_on_thread
from vaf.core import agent as agent_module


@pytest.fixture
def ending(monkeypatch, tmp_path):
    """Agents of a process that ends when the test says so. `looks`: how often the process table
    was read; `stopped`: the managers stopped, "new" for one made at the end."""
    seen = SimpleNamespace(looks=0, stopped=[], waited=0.0, others=0, handlers=[])

    def _look(self):
        seen.looks += 1
        return seen.others

    monkeypatch.setattr(agent_module, "_EXIT_AGENTS", [])
    # Building an agent opens stores that register handlers of their own.
    monkeypatch.setattr(agent_module.atexit, "register", lambda handler, *a, **k: (
        seen.handlers.append(handler) if handler.__module__ == agent_module.__name__ else None))
    monkeypatch.setattr(agent_module.Agent, "_check_other_vaf_processes", _look)
    monkeypatch.setattr(agent_module.Platform, "vaf_dir", staticmethod(lambda: tmp_path))

    def _agent(server=None, persist=False, use_server=None):
        agent = agent_module.Agent(backend=vaf.ScriptedBackend(["ok"]), register_signals=False)
        agent.server = server
        agent.use_server = server is not None if use_server is None else use_server
        agent.config = {"persist_server": persist}
        return agent

    def _end(manager=None):
        def _wait(seconds):
            seen.waited += seconds
        with monkeypatch.context() as at_the_end:
            at_the_end.setattr(agent_module.time, "sleep", only_on_thread(_wait))
            at_the_end.setattr(agent_module, "ServerManager",
                               manager or (lambda: _server(seen, "new")))
            for handler in seen.handlers:
                handler()

    seen.agent, seen.end = _agent, _end
    return seen


def _server(seen, name, fails=False):
    def _stop():
        seen.stopped.append(name)
        if fails:
            raise OSError("gone")
    return SimpleNamespace(stop_server=_stop)


def test_many_agents_cost_one_look(ending):
    """MUTATION: register an exit handler per agent again; ask once per agent - red."""
    shared = _server(ending, "shared")
    for server in (None, shared, shared, _server(ending, "own"), None):
        ending.agent(server)
    assert len(ending.handlers) == 1
    ending.end()
    assert ending.looks == 2 and ending.waited == pytest.approx(0.5)
    assert ending.stopped == ["new", "shared", "own"]


def test_every_server_of_the_process_is_stopped(ending):
    """Also after one that could not be. MUTATIONS: stop the last agent's server only; end at the
    first failure - red."""
    ending.agent(_server(ending, "first", fails=True))
    ending.agent(_server(ending, "second"))
    ending.end()
    assert ending.stopped == ["new", "first", "second"]


def test_another_vaf_process_keeps_the_server(ending):
    """MUTATION: drop the look - red."""
    ending.agent(_server(ending, "own"))
    ending.others = 1
    ending.end()
    assert ending.stopped == [] and ending.looks == 1


def test_a_server_that_is_to_stay_is_left_alone(ending):
    """`persist_server` is asked per agent. MUTATION: ask the last agent for all - red."""
    ending.agent(_server(ending, "stays"), persist=True)
    ending.agent(_server(ending, "goes"))
    ending.end()
    assert ending.stopped == ["new", "goes"]
    ending.stopped.clear()
    ending.handlers.clear()
    ending.agent(_server(ending, "stays"), persist=True)
    ending.end()
    assert ending.stopped == [] and ending.looks == 2


def test_a_server_used_without_a_manager_is_stopped(ending):
    """A change of the local model in the settings uses the server without holding a manager
    (`reload_local_model`). MUTATION: also require `a.server` in `_exit_cleanup` - red."""
    ending.agent(None, use_server=True)
    ending.end()
    assert ending.looks == 2 and ending.stopped == ["new"]


def test_a_process_that_never_used_the_server_ends_at_once(ending):
    """No look at the process table, no wait, no manager. MUTATION: drop `a.use_server` from the
    filter in `_exit_cleanup` - red."""
    for _ in range(2):
        ending.agent(None)
    # Switched to an API provider: the manager is gone, or still held by a failed teardown.
    ending.agent(_server(ending, "held"), use_server=False)
    ending.end()
    assert (ending.looks, ending.waited, ending.stopped) == (0, 0.0, [])


@pytest.mark.parametrize("health", [200, 503, None])
@pytest.mark.parametrize("uses_it", [False, True])
def test_another_programs_server_and_its_record_survive(ending, monkeypatch, tmp_path, health,
                                                        uses_it):
    """The real `ServerManager` over a `server.pid` that names another program's server, which
    is ready (200), still loads its model (503) or does not answer. Making a manager alone kills
    the last two and drops the record. An agent that does use the server is the control: it
    still clears what a crash left behind. Nothing is started or killed here. MUTATION: drop
    `a.use_server` from the filter in `_exit_cleanup` - red."""
    from vaf.core import backend

    def _health(url, timeout=None):
        if health is None:
            raise OSError("no answer")
        return SimpleNamespace(status_code=health)

    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    record = tmp_path / ".vaf" / "server.pid"
    record.parent.mkdir()
    record.write_text("4242", encoding="utf-8")
    killed = []
    manager = backend.ServerManager
    monkeypatch.setattr(backend, "requests", SimpleNamespace(get=_health))
    monkeypatch.setattr(backend.time, "sleep", only_on_thread(lambda seconds: None))
    monkeypatch.setattr(manager, "_is_process_running", lambda self, pid: True)
    monkeypatch.setattr(manager, "_looks_like_llama_server", lambda self, pid: True)
    monkeypatch.setattr(manager, "_kill_process", lambda self, pid: killed.append(pid))
    monkeypatch.setattr(manager, "_create_job_object", lambda self: None)

    ending.agent(None, use_server=uses_it)
    ending.end(manager)
    if uses_it:
        assert killed == ([] if health == 200 else [4242])
    else:
        assert killed == [] and record.read_text(encoding="utf-8") == "4242"
