# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The end of a process stops the local model server once, however many agents it built.

Whether another VAF process still uses the server is asked twice, with a wait before each look.
Every agent asked it for itself: 0.5 s and more per agent, 2.6 s on Windows, one after the other,
in a process that built many (vaf/core/agent.py `_exit_cleanup`).

A process whose agents neither used that server nor started it does none of it: the server is
another program's.
"""
import gc
import signal
import subprocess
import sys
import threading
import weakref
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
    monkeypatch.setattr(agent_module, "_exit_handler_registered", False)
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


def _server(seen, name, fails=False, started=False):
    def _stop():
        seen.stopped.append(name)
        if fails:
            raise OSError("gone")
    return SimpleNamespace(stop_server=_stop, started_a_server=lambda: started)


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
    """No look at the process table, no wait, no manager. MUTATION: ask nothing but
    `persist_server` in `_exit_cleanup` - red."""
    for _ in range(2):
        ending.agent(None)
    # Switched to an API provider: the manager is gone, or still held with nothing of its own.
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
    still clears what a crash left behind. Nothing is started or killed here. MUTATION: ask
    nothing but `persist_server` in `_exit_cleanup` - red."""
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


def test_a_server_this_program_only_started_is_stopped_by_its_own_manager(ending):
    """No manager is made for it: making one would kill another program's server that is still
    loading. The rest is as for a used one: another VAF and `persist_server` keep it.
    MUTATIONS: filter by `use_server` alone; leave out `used=` in `_exit_cleanup` - red."""
    ending.agent(_server(ending, "started", started=True), use_server=False)
    ending.agent(None)
    ending.end()
    assert ending.stopped == ["started"] and ending.looks == 2

    ending.stopped.clear()
    ending.handlers.clear()
    ending.agent(_server(ending, "stays", started=True), persist=True, use_server=False)
    ending.end()
    assert ending.stopped == [] and ending.looks == 2

    ending.handlers.clear()
    ending.agent(_server(ending, "in use", started=True), use_server=False)
    ending.others = 1
    ending.end()
    assert ending.stopped == [] and ending.looks == 3


def test_a_manager_that_cannot_say_does_not_stop_the_end_of_the_others(ending):
    """MUTATION: ask `started_a_server` without the guard in `_started_a_server` - red."""
    def _broken():
        raise OSError("no such handle")
    broken = _server(ending, "broken")
    broken.started_a_server = _broken
    ending.agent(broken, use_server=False)
    ending.agent(_server(ending, "started", started=True), use_server=False)
    ending.agent(_server(ending, "used"))
    ending.end()
    assert ending.stopped == ["new", "started", "used"]


def test_a_repeated_vllm_load_keeps_the_manager_that_started_it(ending, monkeypatch):
    """MUTATION: make a new manager in `_load_vllm_engine` whatever this agent holds - red."""
    starts = []
    for started in (True, False):
        server = _server(ending, "vllm", started=started)
        server.ensure_model_present = lambda: "/model"
        server.start_server = lambda *a, **k: starts.append(a) or True
        agent = ending.agent(server)
        monkeypatch.setattr(agent, "_apply_local_model_identity", lambda: None)
        monkeypatch.setattr(agent_module, "ServerManager", lambda **k: SimpleNamespace(
            ensure_model_present=server.ensure_model_present, start_server=server.start_server))
        agent._load_vllm_engine()
        assert (agent.server is server) is started
    assert len(starts) == 2


@pytest.mark.parametrize("ends_by_itself, answers_again", [
    (False, None), (True, None), (False, 0), (False, 1)])
def test_an_interrupted_model_load_leaves_no_server_behind(ending, monkeypatch, tmp_path,
                                                           ends_by_itself, answers_again):
    """The real `load_model`, stopped by a Ctrl+C while the server it started maps the model: the
    agent never says `use_server`, and the process it started is alive. The end of the program
    stops that process. The server is a stand-in process of the test (Python, asleep). One that
    died by itself, a start that failed, is nothing to stop. With `answers_again` the load is
    repeated and finds the server ready, at once or after that many looks: it stays the server of
    the manager that started it. MUTATIONS: filter by `use_server` alone in `_exit_cleanup`; make
    a new manager on either reuse of a running server in `load_model` - red."""
    from vaf.core import backend, inference_profile
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    (tmp_path / ".vaf").mkdir()
    children = []

    def _start(self, model_path, **kwargs):
        code = "" if ends_by_itself else "import time; time.sleep(120)"
        self.process = subprocess.Popen([sys.executable, "-c", code])
        children.append(self.process)
        if ends_by_itself:
            self.process.wait(30)
        raise KeyboardInterrupt

    def _nothing_answers(*a, **k):
        raise OSError("refused")

    agent = ending.agent(None)
    agent.provider = "local"
    agent.model_path = __file__
    agent.config = {"persist_server": False, "force_server": True}
    monkeypatch.setattr(inference_profile, "local_inference_allowed", lambda: True)
    monkeypatch.setattr(agent_module.local_engine, "current", lambda: "llama.cpp")
    monkeypatch.setattr(agent, "ensure_model_exists", lambda: None)
    monkeypatch.setattr(agent_module.requests, "get", _nothing_answers)
    monkeypatch.setattr(backend.ServerManager, "start_server", _start)
    monkeypatch.setattr(backend.ServerManager, "_create_job_object", lambda self: None)
    try:
        with monkeypatch.context() as while_loading:
            while_loading.setattr(agent_module.time, "sleep", only_on_thread(lambda s: None))
            with pytest.raises(KeyboardInterrupt):
                agent.load_model()
        assert agent.use_server is False and agent.server.process is children[0]

        if answers_again is not None:
            looks = [None] * answers_again

            def _ready(*a, **k):
                if looks:
                    looks.pop()
                    raise OSError("refused")
                return SimpleNamespace(status_code=200)
            monkeypatch.setattr(agent_module.requests, "get", _ready)
            with monkeypatch.context() as repeated:
                repeated.setattr(agent_module.time, "sleep", only_on_thread(lambda s: None))
                agent.load_model()
            assert agent.use_server is True and len(children) == 1
            ending.end()
            assert children[0].poll() is not None, "the server this program started runs on"
            return

        def _no_new_manager():
            raise AssertionError("a manager was made for a server that was never used")

        # The handle is the child itself, so its end is read from the process, not from a record.
        ending.end(_no_new_manager)
        assert children[0].poll() is not None, "the server this program started runs on"
        assert ending.looks == (0 if ends_by_itself else 2)
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(30)


def test_a_finished_agent_without_a_server_is_freed(ending):
    """VAF works for weeks and builds an agent for each automation and thinking run. MUTATION:
    keep every agent on the list (no `_leave_exit_list` in `shutdown`) - red."""
    agent = ending.agent(None)
    gone = weakref.ref(agent)
    agent.shutdown()
    del agent
    gc.collect()
    assert gone() is None


def test_the_agent_of_a_scheduled_run_registers_no_signal_and_is_freed(ending):
    """Automations and thinking runs build theirs with `register_signals` left at True, on a
    thread of their own, where Python refuses a handler. The handlers of the process stay, and
    none of them holds the agent. MUTATION: keep every agent on the list - red."""
    before = [signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)]
    gone, console = [], []

    def _run():
        agent = agent_module.Agent(backend=vaf.ScriptedBackend(["ok"]), run_kind="automation")
        gone.append(weakref.ref(agent))
        # Windows: its console handler is registered after the signals, so it is not reached.
        console.append(hasattr(agent, "_win_handler_ref"))
        agent.shutdown()

    run = threading.Thread(target=_run)
    run.start()
    run.join(120)
    gc.collect()
    assert gone and gone[0]() is None
    assert console == [False]
    assert [signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)] == before


@pytest.mark.parametrize("started, used", [(False, True), (True, False)])
def test_a_finished_agent_with_a_part_in_a_server_still_stops_it(ending, monkeypatch, started,
                                                                 used):
    """Its `shutdown` left the server running, because another VAF used it then. One that only
    started it (an interrupted load) is asked too. MUTATIONS: drop every agent in
    `_leave_exit_list`; ask only one of the two questions there - red."""
    monkeypatch.setattr(agent_module.Agent, "_count_active_sessions", lambda self: 0)
    monkeypatch.setattr(agent_module, "requests", SimpleNamespace(
        get=lambda *a, **k: SimpleNamespace(status_code=200)))
    from vaf.core import backend
    record = agent_module.Platform.vaf_dir() / "server.pid"
    record.write_text("4242", encoding="utf-8")
    monkeypatch.setattr(backend, "ServerManager", lambda: SimpleNamespace(
        pid_file=str(record), _is_process_running=lambda pid: True))
    ending.others = 1
    agent = ending.agent(_server(ending, "own", started=started), use_server=used)
    agent.shutdown()
    del agent
    gc.collect()
    assert ending.stopped == []
    ending.others = 0
    ending.end()
    assert ending.stopped == (["new", "own"] if used else ["own"])


def test_an_agent_windows_can_still_call_is_kept(ending):
    """The console handler's callback lives on the agent and Windows keeps its pointer.
    MUTATION: drop the `_win_handler_ref` clause in `_leave_exit_list` - red."""
    agent = ending.agent(None)
    agent._win_handler_ref = object()
    agent.shutdown()
    assert agent_module._EXIT_AGENTS == [agent]


def test_a_signal_never_waits_for_the_list(ending):
    """A signal's `shutdown` runs inside the code it interrupted, which may hold the list's lock.
    MUTATION: leave the list whatever `signum` says - red."""
    agent = ending.agent(None)
    with agent_module._EXIT_AGENTS_LOCK:
        stopping = threading.Thread(target=agent.shutdown, args=(15,), daemon=True)
        stopping.start()
        stopping.join(20)
        assert not stopping.is_alive()


def test_the_handler_exists_once_after_the_list_ran_empty(ending):
    """MUTATIONS: register whenever the list is empty; never say in `_exit_cleanup` that the
    handler is used up - red."""
    for _ in range(3):
        ending.agent(None).shutdown()
    assert agent_module._EXIT_AGENTS == [] and len(ending.handlers) == 1
    ending.agent(_server(ending, "own"))
    assert len(ending.handlers) == 1
    ending.end()
    assert ending.stopped == ["new", "own"]
    ending.agent(None)
    assert len(ending.handlers) == 2
