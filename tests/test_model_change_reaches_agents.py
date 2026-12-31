# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A saved change of the local model file reaches the agents that already run.

The file an agent serves was resolved once, in its constructor. A settings save restarted the
one local server on the new file, the running agents kept the old name, and the runner's check
before each turn ("does the server hold my file?") loaded the OLD model back with the next
message, until VAF was restarted.

The runner tests drive the real `run_headless_agent` with the real `ensure_local_model`; only
the server itself is a stand-in (`_Server`). Nothing here may start a process, download a file
or open a connection: `_refuse` answers every such call with a failure.
"""
import asyncio
import threading
import weakref
from pathlib import Path
from types import SimpleNamespace

import pytest

import vaf.core.agent as agent_mod
import vaf.core.backend as backend_mod
from vaf.core.agent import Agent, reload_all_api_backends
from vaf.core.config import Config

from test_runner_turn_binding import (  # noqa: F401 - world is a fixture
    BOB, BOB_SESSION, _command, _run_loop, _task, world)

OLD, NEW = "qwen-old.gguf", "gemma-4-new.gguf"


def _refuse(what):
    def refused(*args, **kwargs):
        raise AssertionError(f"{what} was called")
    return refused


class _Server:
    """The ONE local server: what it holds, and every start asked of it."""

    def __init__(self, holds):
        self.holds, self.starts = holds, []

    def start(self, model_path, *args, **kwargs):
        self.holds = Path(model_path).name
        self.starts.append(self.holds)
        return True

    def get(self, url, *args, **kwargs):
        assert url.startswith("http://127.0.0.1:8080/"), f"a connection to {url}"
        return SimpleNamespace(status_code=200, json=lambda: {"data": [{"id": self.holds}]})


@pytest.fixture
def server(monkeypatch, tmp_path):
    """The live config names OLD, both files are on disk, the server holds OLD."""
    import subprocess

    import huggingface_hub
    import requests
    for name in ("VAF_MODEL_OVERRIDE", "VAF_PROVIDER", "VAF_TOOL_MODEL",
                 "VAF_NO_LOCAL_INFERENCE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(agent_mod, "_LIVE_AGENTS", weakref.WeakSet())
    monkeypatch.setattr(Config, "CONFIG_FILE", tmp_path / "config.json")
    (tmp_path / "models").mkdir()
    for name in (OLD, NEW):
        (tmp_path / "models" / name).write_bytes(b"GGUF")
    stand_in = _Server(OLD)
    monkeypatch.setattr(requests, "get", stand_in.get)
    # The token count asks the server too; it estimates when the server cannot count.
    monkeypatch.setattr(requests, "post", lambda *a, **k: SimpleNamespace(status_code=503))
    monkeypatch.setattr(backend_mod.ServerManager, "__init__", lambda self, *a, **k: None)
    monkeypatch.setattr(backend_mod.ServerManager, "__del__", lambda self: None, raising=False)
    monkeypatch.setattr(backend_mod.ServerManager, "start_server",
                        staticmethod(stand_in.start))
    monkeypatch.setattr(huggingface_hub, "hf_hub_download", _refuse("a model download"))
    monkeypatch.setattr(subprocess, "Popen", _refuse("a process start"))
    _save(model=OLD, provider="local")
    return stand_in


def _save(**values):
    Config.save({**Config.load(), **values})


def _agent(tmp_path, **kwargs):
    """A running agent of provider local that uses the server, as after its first turn."""
    agent = Agent(register_signals=False, run_kind="chat", **kwargs)
    agent.models_dir = str(tmp_path / "models")
    agent.model_path = str(tmp_path / "models" / agent.filename)
    agent.use_server = agent.provider == "local"
    agent.test_model = SimpleNamespace()
    return agent


def _as_a_turn(body):
    """`body` in place of the model's part of `Agent.chat_step`, inside its real wrapper."""
    assert Agent.chat_step.__wrapped__.__name__ == "chat_step"
    return agent_mod._host_stream_guarded(body)


def _turns(monkeypatch, agent, server, tasks, during=()):
    """What each turn found: the file its agent names and the file the server holds.
    `during`: one call per turn, inside it, before that turn looks."""
    seen, hooks = [], list(during)

    def chat_step(self, user_input, stream_callback=None, *args, **kwargs):
        if hooks:
            hooks.pop(0)()
        seen.append((Path(agent.model_path).name, server.holds))
        return "Gern."
    monkeypatch.setattr(agent, "chat_step", _as_a_turn(chat_step).__get__(agent))
    _run_loop(monkeypatch, agent, tasks, None, None)
    return seen


def test_the_next_message_keeps_the_model_that_was_chosen(world, server, monkeypatch, tmp_path):  # noqa: F811
    """The settings save over the WebSocket: the config is written, the tray has restarted the
    server on the new file, `RELOAD_CONFIG` is queued ahead of the chat."""
    agent = _agent(tmp_path)
    _save(model=NEW)
    server.holds = NEW
    seen = _turns(monkeypatch, agent, server,
                  [_command("RELOAD_CONFIG", None), _task(BOB_SESSION, BOB, "Hallo?"),
                   _task(BOB_SESSION, BOB, "Und morgen?")])
    assert seen == [(NEW, NEW), (NEW, NEW)]
    assert server.starts == [], "the check before the turn loaded a model again"


def _patch_route(name=NEW):
    from vaf.api.config_routes import patch_config
    from vaf.core.config import get_local_admin_scope_id
    user = {"username": "admin", "user_scope_id": str(get_local_admin_scope_id()), "role": "admin"}
    asyncio.run(patch_config({"model": name}, SimpleNamespace(
        state=SimpleNamespace(user=user), headers={}, cookies={},
        client=SimpleNamespace(host="127.0.0.1")), user))


def _models_set(name=NEW):
    from vaf.cli.cmd.models import set_model
    set_model(name)


_WRITERS = pytest.mark.parametrize("choose", [_patch_route, _models_set],
                                   ids=["PATCH /api/config", "vaf models set"])


@_WRITERS
def test_a_choice_that_queues_no_reload_reaches_the_next_turn_too(world, server, monkeypatch,  # noqa: F811
                                                                  tmp_path, choose):
    """These writers queue no `RELOAD_CONFIG`. The server still holds OLD here, so the check
    before the turn loads NEW, once, and leaves the one server alone afterwards. MUTATION:
    drop `_begin_local_turn` from the runner's config check - both turns run on OLD, red."""
    agent = _agent(tmp_path)
    choose()
    assert Config.load()["model"] == NEW
    seen = _turns(monkeypatch, agent, server, [_task(BOB_SESSION, BOB, "Hallo?"),
                                               _task(BOB_SESSION, BOB, "Und morgen?")])
    assert seen == [(NEW, NEW), (NEW, NEW)]
    assert server.starts == [NEW]


@_WRITERS
def test_a_file_that_is_not_there_yet_is_followed_once_it_is(world, server, monkeypatch, tmp_path,  # noqa: F811
                                                             choose):
    """The server still holds OLD, so the agent keeps OLD's name and handling, says nothing and
    starts nothing, and takes the file when it has arrived. MUTATION: follow a missing file -
    Gemma handling on the Qwen model and a note before every turn, red."""
    agent = _agent(tmp_path)
    choose("owner/repo/gemma-4-late.gguf")
    identities, notes = [], []
    monkeypatch.setattr("vaf.core.headless_runner.narrate",
                        lambda source, message, *a, **k: notes.append(message))

    def look():
        identities.append((agent.model_mode, agent.repo_id, agent._resolved_model_setting))

    def arrives():
        look()
        (tmp_path / "models" / "gemma-4-late.gguf").write_bytes(b"GGUF")
    seen = _turns(monkeypatch, agent, server,
                  [_task(BOB_SESSION, BOB, f"Hallo {i}?") for i in range(4)],
                  during=[look, arrives, look, look])
    late = "gemma-4-late.gguf"
    assert seen == [(OLD, OLD), (OLD, OLD), (late, late), (late, late)]
    kept, moved = (None, "Veyllo/qwen-old", OLD), ("gemma4", "owner/repo", "owner/repo/" + late)
    assert identities == [kept, kept, moved, moved]
    assert server.starts == [late]
    assert len([n for n in notes if n.startswith("Switching the local model")]) == 1


def test_a_change_during_a_reply_waits_for_the_next_turn(world, server, monkeypatch, tmp_path):  # noqa: F811
    """A broadcast on another thread's command, in the middle of a turn: file and identity stay
    until the turn is over, and nothing is loaded for it. MUTATION: drop `_in_a_turn(self)` -
    red."""
    agent = _agent(tmp_path)
    identities = []

    def change():
        _save(model=NEW)
        reload_all_api_backends(force=True)
        identities.append((agent.filename, agent.model_mode, agent._resolved_model_setting))
    seen = _turns(monkeypatch, agent, server, [_task(BOB_SESSION, BOB, "Hallo?"),
                                               _task(BOB_SESSION, BOB, "Und morgen?")],
                  during=[change])
    assert identities == [(OLD, None, OLD)]
    assert seen == [(OLD, OLD), (NEW, NEW)]
    assert server.starts == [NEW]


@pytest.mark.parametrize("replying", ["in chat_step", "around chat_step"])
def test_a_second_worker_does_not_take_the_server_from_a_running_reply(world, server,  # noqa: F811
                                                                       monkeypatch, tmp_path,
                                                                       replying):
    """Two workers can share the one server (`max_parallel_local_workers`). While the first is
    in its turn on OLD, the second one's turn runs on OLD as well; the next one after it moves.
    "around": the first worker has settled its file and not reached the model yet. MUTATION:
    drop the look at the other agents, or either half of `_in_a_turn` - red."""
    first, second = _agent(tmp_path), _agent(tmp_path)

    def second_worker():
        _save(model=NEW)
        return _turns(monkeypatch, second, server, [_task(BOB_SESSION, BOB, "Hallo?")])

    if replying == "in chat_step":
        turn = _as_a_turn(lambda self, user_input, stream_callback=None: second_worker())
        beside = turn(first, "Hi")
    else:
        first._begin_local_turn(Config.load())
        beside = second_worker()
        first._end_local_turn()
    assert beside == [(OLD, OLD)] and server.starts == []
    assert _turns(monkeypatch, second, server, [_task(BOB_SESSION, BOB, "Und jetzt?")]) == [(NEW, NEW)]
    assert server.starts == [NEW]

    second._begin_local_turn(Config.load())      # the second is in a turn on NEW now
    first._begin_local_turn(Config.load())
    assert first.filename == NEW, "the first worker would load OLD back under that reply"


def test_a_worker_that_may_not_move_yet_takes_the_file_in_use(world, server, monkeypatch, tmp_path):  # noqa: F811
    """Two choices in a row, no `RELOAD_CONFIG` in between: the first worker replies on NEW, the
    second still names OLD and may not take the third file yet. Loading OLD would cut the reply
    off, so its turn runs on NEW as well, and the next one on the third file. MUTATION: keep the
    own file in `_begin_local_turn`, or record the newest setting with the borrowed file - red."""
    third = "gemma-4-third.gguf"
    (tmp_path / "models" / third).write_bytes(b"GGUF")
    first, second = _agent(tmp_path), _agent(tmp_path)
    _save(model=NEW)
    server.holds = NEW
    first._begin_local_turn(Config.load())
    _save(model=third)
    assert _turns(monkeypatch, second, server, [_task(BOB_SESSION, BOB, "Hallo?")]) == [(NEW, NEW)]
    assert (second.model_mode, server.starts) == ("gemma4", [])
    first._end_local_turn()
    assert _turns(monkeypatch, second, server, [_task(BOB_SESSION, BOB, "Und jetzt?")]) == [(third, third)]
    assert server.starts == [third]


def test_a_worker_already_on_the_chosen_file_takes_the_file_in_use_too(server, tmp_path):
    """Its setting did not change, the reply beside it runs on another file all the same.
    MUTATION: return early on an unchanged setting - red. An embedded agent keeps the file its
    caller chose. MUTATION: drop `_keeps_its_local_model` there - red."""
    replying = _agent(tmp_path)
    _save(model=NEW)
    chosen, embedded = _agent(tmp_path), _agent(tmp_path, config_overrides={"model": NEW})
    replying._chat_step_depth = 1
    chosen._begin_local_turn(Config.load())
    embedded._begin_local_turn(Config.load())
    assert (chosen.filename, embedded.filename) == (OLD, NEW)
    chosen._end_local_turn()
    replying._chat_step_depth = 0
    embedded._end_local_turn()
    chosen._begin_local_turn(Config.load())
    assert chosen.filename == NEW


def test_a_borrowed_file_is_given_back_when_its_agent_runs_another_than_it_chose(server, tmp_path):
    """The agent beside it loaded a replacement for the chosen file, which is there again now.
    MUTATION: record the other agent's setting with the borrowed file - the replacement stays,
    red."""
    replacement = tmp_path / "models" / "replacement.gguf"
    replacement.write_bytes(b"GGUF")
    agent = _agent(tmp_path)
    _save(model=NEW)
    replaced = _agent(tmp_path)
    replaced.filename, replaced.model_path = replacement.name, str(replacement)
    replaced._chat_step_depth = 1
    agent._begin_local_turn(Config.load())
    assert agent.filename == replacement.name
    agent._end_local_turn()
    replaced._chat_step_depth = 0
    agent._begin_local_turn(Config.load())
    assert agent.filename == NEW


def test_a_file_that_is_still_missing_is_not_in_use(server, tmp_path):
    """The agent beside it has yet to download its file, the server holds OLD. MUTATION: take
    the other agent's file without looking at the disk - red."""
    agent = _agent(tmp_path)
    _save(model="owner/repo/gemma-4-late.gguf")
    fetching = _agent(tmp_path)
    fetching._holds_local_file = True
    agent._begin_local_turn(Config.load())
    assert (agent.filename, agent.model_mode) == (OLD, None)


def test_an_error_ends_the_turn(server, tmp_path):
    """MUTATION: uncount only after a normal return - the agent never follows again, red."""
    agent = _agent(tmp_path)

    def fails(self, user_input, stream_callback=None):
        assert agent_mod._in_a_turn(self)
        raise ValueError("no answer")
    with pytest.raises(ValueError, match="no answer"):
        _as_a_turn(fails)(agent, "Hi")
    assert not agent_mod._in_a_turn(agent)


def test_a_call_inside_a_turn_does_not_end_it(server, tmp_path):
    """MUTATION: a flag in place of the depth - red."""
    agent, inside = _agent(tmp_path), []

    def outer(self, user_input, stream_callback=None):
        _as_a_turn(lambda self, user_input, stream_callback=None: "inner")(self, "Hi")
        inside.append(agent_mod._in_a_turn(self))
    _as_a_turn(outer)(agent, "Hi")
    assert inside == [True] and not agent_mod._in_a_turn(agent)


def test_a_turn_broken_off_before_it_was_counted_is_made_good(server, tmp_path):
    """Ctrl+C between the `try` and the count leaves -1. MUTATION: take any number but 0 for a
    turn, or count on from -1 - red."""
    agent, inside = _agent(tmp_path), []
    agent._chat_step_depth = -1
    assert not agent_mod._in_a_turn(agent)
    _as_a_turn(lambda self, user_input, stream_callback=None:
               inside.append(agent_mod._in_a_turn(self)))(agent, "Hi")
    assert inside == [True] and not agent_mod._in_a_turn(agent)


def test_a_reload_that_found_the_agent_idle_does_not_cross_the_start_of_a_turn(server, monkeypatch,
                                                                              tmp_path):
    """The reload of a settings save has seen no turn and is about to change the file when the
    turn starts: either the turn waits those few steps and runs on the new file, or it runs on
    the old one, never on both. MUTATION: count the turn outside `_LOCAL_FILE_LOCK` - the file
    changes inside it, red. MUTATION: run the turn under that lock - red."""
    agent = _agent(tmp_path)
    found_idle, turn_starts, seen = threading.Event(), threading.Event(), []

    class Lock:
        real = agent_mod._LOCAL_FILE_LOCK

        def __enter__(self):
            if threading.current_thread() is not reload:
                turn_starts.set()
            self.real.acquire()

        def __exit__(self, *exc):
            self.real.release()
    take = agent._take_local_file

    def slow_take(*args):
        found_idle.set()
        assert turn_starts.wait(20)
        take(*args)
    monkeypatch.setattr(agent_mod, "_LOCAL_FILE_LOCK", Lock())
    monkeypatch.setattr(agent, "_take_local_file", slow_take)
    reload = threading.Thread(target=agent.reload_api_backend, kwargs={"force": True}, daemon=True)

    def body(self, user_input, stream_callback=None):
        turn_starts.set()
        seen.append((agent.filename, agent.model_mode))
        reload.join(20)
        seen.append((agent.filename, agent.model_mode))
        other = threading.Thread(target=lambda: seen.append(Lock.real.acquire(blocking=False)
                                                            and not Lock.real.release()))
        other.start()
        other.join(20)
    _save(model=NEW)
    reload.start()
    assert found_idle.wait(20)
    _as_a_turn(body)(agent, "Hi")
    assert seen == [(NEW, "gemma4"), (NEW, "gemma4"), True]


def test_a_save_during_a_turn_never_empties_the_identity(server, monkeypatch, tmp_path):
    """Naming the identity again must not show an empty one in between, in which the running
    reply would treat a Gemma model as any other. MUTATION: reset the fields before the model's
    name is read - red."""
    _save(model=NEW)
    agent, between = _agent(tmp_path), []
    name_of = agent_mod._active_local_model_name

    def look(which):
        between.append((which.model_mode, which.is_gemma_local, which.model_display_name))
        return name_of(which)
    monkeypatch.setattr(agent_mod, "_active_local_model_name", look)

    def body(self, user_input, stream_callback=None):
        _save(language="de")
        assert reload_all_api_backends(force=True) == 1
    _as_a_turn(body)(agent, "Hi")
    assert between == [("gemma4", True, "Gemma")]


@pytest.mark.parametrize("step", ["the next turn", "a settings save"])
def test_an_engine_switched_by_another_process_is_followed(server, monkeypatch, tmp_path, step):
    """`vaf engine` in a terminal writes the setting and refreshes the agents of its own process
    only; the GGUF setting stays. Without a look of its own the running service would go on with
    Gemma handling for the Qwen that vLLM serves. MUTATION: drop the look at the start of
    `chat_step`, or the identity from the local branch of `reload_api_backend` - its case red."""
    _save(model=NEW)
    agent = _agent(tmp_path)
    pinned = _agent(tmp_path, config_overrides={"model": NEW})
    assert agent.model_mode == pinned.model_mode == "gemma4"

    class Reached(Exception):
        pass

    def reached(*args):
        raise Reached
    for which in (agent, pinned):
        monkeypatch.setattr(which, "_refresh_cross_chat_hints", reached)
    _save(local_engine="vllm", vllm_model="Qwen/Qwen3-8B-AWQ")
    if step == "the next turn":
        for which in (agent, pinned):
            with pytest.raises(Reached):
                which.chat_step("Hallo?")
    else:
        assert reload_all_api_backends(force=True) == 1
    assert (agent.model_mode, agent.is_gemma_local, agent.model_display_name) == (None, False, "Qwen")
    assert pinned.model_mode == "gemma4", "its caller chose the model"


@pytest.mark.parametrize("step", ["load_model", "_local_model_in"])
def test_a_worker_that_ends_lets_its_file_go(world, server, monkeypatch, tmp_path, step):  # noqa: F811
    """`load_model` ends the thread when nothing can run the model, and an interrupt can end it
    while the file is being named. The agent stays among the living ones (the end of the process
    looks at it), so a hold it kept would leave every other worker on its file for good.
    MUTATION: let the file go at the top of the loop only - red."""
    first, second = _agent(tmp_path), _agent(tmp_path)
    first.use_server = False
    _save(model="another.gguf")
    reached = []

    def ends(*args, **kwargs):
        reached.append(step)
        raise SystemExit(1)
    monkeypatch.setattr(first, step, ends)
    with pytest.raises(SystemExit):
        _run_loop(monkeypatch, first, [_task(BOB_SESSION, BOB, "Hallo?")], None, None)
    assert reached == [step] and first in agent_mod.live_agents()
    _save(model=NEW)
    second._begin_local_turn(Config.load())
    assert second.filename == NEW


def test_the_file_is_held_also_when_following_failed(server, monkeypatch, tmp_path):
    """The runner goes on with the turn after such an error. MUTATION: drop the `finally` of
    `_begin_local_turn` - red."""
    agent = _agent(tmp_path)
    monkeypatch.setattr(agent, "_local_model_in", _refuse("a name"))
    _save(model=NEW)
    with pytest.raises(AssertionError, match="a name was called"):
        agent._begin_local_turn(Config.load())
    assert agent._holds_local_file and agent.filename == OLD


@pytest.mark.parametrize("step", ["_begin_local_turn", "_follow_local_model"])
def test_the_name_is_resolved_before_the_lock_and_held_before_it_is_free(server, monkeypatch,
                                                                         tmp_path, step):
    """"auto" may run the graphics card detection, and another worker's turn would wait for it.
    MUTATION: resolve under the lock - red. MUTATION: hold the file only after the lock is
    released, where another worker can look in between - red."""
    agent, seen = _agent(tmp_path), []
    resolve = agent._local_model_in

    class Lock:
        taken = False

        def __enter__(self):
            self.taken = True

        def __exit__(self, *exc):
            self.taken = False
            seen.append(("free", agent._holds_local_file))
    lock = Lock()

    def resolving(config):
        seen.append(("resolving", lock.taken))
        return resolve(config)
    monkeypatch.setattr(agent_mod, "_LOCAL_FILE_LOCK", lock)
    monkeypatch.setattr(agent, "_local_model_in", resolving)
    _save(model=NEW)
    getattr(agent, step)(Config.load())
    assert seen == [("resolving", False), ("free", step == "_begin_local_turn")]
    assert agent.filename == NEW


def test_a_turn_the_local_server_does_not_serve_holds_nobody_up(server, tmp_path):
    """MUTATION: drop `_uses_the_local_server` - red."""
    cloud, local = _agent(tmp_path), _agent(tmp_path)
    cloud.provider, cloud.api_backend = "deepseek", object()
    cloud._chat_step_depth = 1
    _save(model=NEW)
    local._begin_local_turn(Config.load())
    assert local.filename == NEW


def test_the_runner_lets_the_file_go_after_the_turn(world, server, monkeypatch, tmp_path):  # noqa: F811
    """MUTATION: drop `_end_local_turn` from the runner's loop - no agent ever follows again, red."""
    agent, held = _agent(tmp_path), []
    _turns(monkeypatch, agent, server, [_task(BOB_SESSION, BOB, "Hallo?")],
           during=[lambda: held.append(agent._holds_local_file)])
    assert held == [True] and not agent_mod._in_a_turn(agent)


def test_every_running_agent_names_the_new_file_and_its_identity(server, tmp_path):
    """MUTATION: drop `_follow_local_model` from the local branch of `reload_api_backend` -
    red."""
    agents = [_agent(tmp_path), _agent(tmp_path)]
    assert {(a.filename, a.model_mode) for a in agents} == {(OLD, None)}
    for name, mode, shown in ((NEW, "gemma4", "Gemma"), (OLD, None, "Qwen")):
        _save(model="owner/repo/" + name)
        assert reload_all_api_backends(force=True) == 2
        for a in agents:
            assert a.model_path == str(tmp_path / "models" / name) and a.filename == name
            assert a.repo_id == "owner/repo"
            assert (a.model_mode, a.model_display_name) == (mode, shown)
    assert server.starts == []


def _pinned(monkeypatch, tmp_path):
    monkeypatch.setenv("VAF_MODEL_OVERRIDE", "owner/pinned/" + OLD)
    _save(model="another.gguf")         # the pin decides, not the setting
    return _agent(tmp_path)


def _embedded(monkeypatch, tmp_path):
    return _agent(tmp_path, config_overrides={"model": OLD})


def _in_process(monkeypatch, tmp_path):
    agent = _agent(tmp_path)
    agent.llm = object()
    return agent


@pytest.mark.parametrize("make", [_pinned, _embedded, _in_process])
def test_an_agent_that_may_not_follow_keeps_its_model(server, monkeypatch, tmp_path, make):
    """MUTATION: drop one of the three conditions of `_follow_local_model` - its case red
    (the embedded one is refused by `reload_api_backend` before that as well). MUTATION: read
    no `VAF_MODEL_OVERRIDE` in `_local_model_in` - the pinned case red."""
    agent = make(monkeypatch, tmp_path)
    _save(model=NEW)
    assert agent._follow_local_model(Config.load()) is False
    reload_all_api_backends(force=True)
    assert (agent.filename, Path(agent.model_path).name) == (OLD, OLD)
    assert agent.model_mode is None and server.starts == []


def test_an_api_agent_loads_nothing_and_finds_the_file_when_it_turns_local(server, tmp_path):
    """The model file was changed while an API provider answered. Afterwards the switch to
    local uses the file the settings name then. MUTATION: drop the resolution - red."""
    _save(provider="deepseek", api_key_deepseek="sk-test")
    agent = _agent(tmp_path)
    assert agent.provider == "deepseek"
    _save(model=NEW)
    reload_all_api_backends(force=True)
    assert agent.provider == "deepseek" and agent.use_server is False and agent.llm is None
    _save(provider="local")
    assert agent.reload_api_backend() is True
    assert (agent.provider, agent.filename, agent.model_mode) == ("local", NEW, "gemma4")
    assert agent.use_server is False and server.starts == []


def test_an_api_agent_that_turns_local_with_its_old_file_takes_that_identity(server, tmp_path):
    """The file did not change, but the agent carried the API model's name until now. MUTATION:
    drop `_apply_local_model_identity` from the local branch of `reload_api_backend` - red."""
    _save(provider="deepseek", api_key_deepseek="sk-test", model=NEW)
    agent = _agent(tmp_path)
    assert (agent.model_display_name, agent.model_mode) != ("Gemma", "gemma4")
    _save(provider="local")
    assert agent.reload_api_backend() is True
    assert (agent.filename, agent.model_display_name, agent.model_mode) == (NEW, "Gemma", "gemma4")


def test_an_unrelated_save_keeps_the_file_that_replaced_a_missing_one(server, tmp_path):
    """`ensure_model_exists` heals a file nobody can download to the default for this machine;
    the setting still names the first one, which may turn up later. MUTATION: resolve on every
    reload instead of on a changed setting, or note the file instead of the setting - red."""
    _save(model="owner/repo/gone.gguf")
    agent = _agent(tmp_path)
    agent.model_path, agent.filename = str(tmp_path / "models" / OLD), OLD
    (tmp_path / "models" / "gone.gguf").write_bytes(b"GGUF")
    _save(language="de")
    assert agent.reload_api_backend(force=True) is True
    assert agent._follow_local_model(Config.load()) is False
    assert (agent.filename, Path(agent.model_path).name) == (OLD, OLD)


@pytest.mark.parametrize("setting", ["qwen3.5-4b", "auto", "", "mmproj-F16.gguf",
                                     "owner/name", "owner/repo/x.gguf", 5, True, " ", "\t",
                                     "..\\..\\x.gguf", "C:\\x\\y.gguf", "C:\\x.gguf", "C:\\",
                                     "/x.gguf", "owner/repo/"])
def test_the_agent_and_the_server_start_mean_the_same_file(server, monkeypatch, tmp_path, setting):
    """The tray starts the server with what `ensure_model_available` answers. An agent that
    reads the same setting differently finds a foreign model on the server before every turn.
    MUTATION: name the file from the raw setting in `_local_model_in`, or let a setting that is
    no text, or a blank one, through in `_usable_model_ref` - red."""
    import vaf.core.gpu_detection as gpu
    monkeypatch.setattr(gpu, "recommended_default_model", lambda: "owner/repo/default.gguf")
    monkeypatch.setattr(backend_mod.Path, "is_file", lambda self: True)
    monkeypatch.setattr(agent_mod.os.path, "isfile", lambda path: True)
    agent = _agent(tmp_path)
    _save(model=setting)
    agent.reload_api_backend(force=True)
    assert agent.model_path == backend_mod.ensure_model_available(setting, agent.models_dir)
    assert agent.filename == Path(agent.model_path).name
    fresh = _agent(tmp_path)            # and one that starts with this setting
    assert (fresh.filename, fresh.model_path) == (agent.filename, agent.model_path)
