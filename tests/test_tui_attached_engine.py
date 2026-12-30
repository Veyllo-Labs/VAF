# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The attached terminal switches the local engine, its vLLM model and GPU memory, and the local
model file (vaf/cli/tui_app/service_bridge.py, THE LOCAL ENGINE), and the one request to a route it
does that with (`ws_client.service_request`).

`attach_harness.FakeService` plays the socket and `Route` the route; the tests named `real` ask
VAF's own app, sign-in, origin guard and all, with only the switch itself replaced. Nothing here
starts, stops, installs or downloads an engine or a model: `no_engine` makes each of those raise.
Each test names the mutation it catches.
"""
import http.client
import json
import random
import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest
from textual.widgets import Static

from attach_harness import Recorder, press
from test_tui_app_smoke import _lane_done, smoke_app  # noqa: F401
from test_tui_attached_switch import (  # noqa: F401 (the fixtures)
    _saves, _toasts, config_file, key_check, missing)
from test_tui_service_bridge import (  # noqa: F401 (the fixtures)
    CHAT, _notes, _run, _settle, _start, _until, attached_app, boot, live_service)
from vaf.cli.tui_app import service_bridge as sb
from vaf.cli.tui_app.screens import (
    ENGINE_UNREADABLE, FOR_EVERYONE, ConfirmScreen, SettingsScreen, choose_local_model)
from vaf.core import local_engine as le
from vaf.core.config import Config
from vaf.harness import ws_client
from vaf.harness.ws_client import ServiceRefused, service_request

TOKEN = "synthetic-token-0123456789"
ASK_UNKNOWN = ("VAF could not tell whether replies are being written with the local model. Any that "
               "are may be cut off. Switch anyway?")
ASK_ONE = "1 reply is being written with the local model. It may be cut off. Switch anyway?"
ASK_TWO = ("2 replies are being written with the local model. They may be cut off. Switch "
           "anyway?")
DONE = {"status": "done", "code": "switched_vllm", "text": "The local engine is vLLM.",
        "detail": "", "note": "", "engine": "vllm"}


@pytest.fixture(autouse=True)
def no_engine(monkeypatch):
    """Whatever starts, stops, installs or downloads an engine or a model, or moves a container,
    fails the test that reaches it. `hit` is asked at the end, since a job's thread swallows it."""
    import vaf.api.system_routes as sr
    from vaf.core import backend, vllm_server
    hit = []

    def forbid(owner, name):
        def _real(*a, **k):
            hit.append(name)
            raise AssertionError(f"the real {name} was reached")
        monkeypatch.setattr(owner, name, _real)
    forbid(le, "apply")
    forbid(le, "uninstall_vllm")
    for name in ("install", "ensure_model", "first_start", "stop"):
        forbid(vllm_server, name)
    for name in ("start_server", "stop_server", "ensure_model_present"):
        forbid(backend.ServerManager, name)
    forbid(backend, "ensure_model_available")
    for name in ("_start_job", "repair_service_stack", "spawn_update_process"):
        forbid(sr, name)
    yield
    assert hit == []


def _state(**changes):
    return dict({
        "engine": "llama", "profile": "local",
        "support": {"level": "supported", "code": "supported", "reason": "vLLM runs here."},
        "vllm": {"pin": "0.32.0", "needs_install": False, "model_setting": "auto",
                 "model": "Qwen/Qwen3-4B-AWQ", "auto_model": "Qwen/Qwen3-4B-AWQ",
                 "curated": [{"repo": "Qwen/Qwen3-4B-AWQ", "weights_gb": 2.67}],
                 "memory": {"total_mb": 10240, "configured": 0, "auto_share": 0.8, "steps": []}},
        "llama": {"model": "a.gguf"}, "conflicts": [], "running_replies": 0,
        "job": {"running": False, "started_at": None, "result": None}}, **changes)


class Route:
    """The local engine's route. A POST starts a job; every GET after it shows the next of
    `jobs`, the last one from then on."""

    def __init__(self):
        self.state, self.asked, self.refuses = _state(), [], None
        self.previews = []              # the `?model=` of each GET that had one
        self.jobs = [{"running": False, "result": DONE}]
        self.before = lambda: None      # called in a GET, on the asking thread

    def __call__(self, token, method, path, body=None, *, base=None, look=None, **_k):
        look()
        path, _, query = path.partition("?")
        assert path == "/api/system/local-engine" and base == "http://127.0.0.1:8001"
        self.previews += [query] if query else []
        self.asked.append((method, body, token))
        if self.refuses is not None:
            raise ServiceRefused(*self.refuses)
        if method == "POST":
            self.state = dict(self.state, job={"started_at": "t1", **self.jobs[0]})
            return {"started": True, "engine": body["engine"], "started_at": "t1"}
        self.before()
        answer = self.state
        if answer["job"]["started_at"] == "t1":
            job = self.jobs.pop(0) if len(self.jobs) > 1 else self.jobs[0]
            answer = self.state = dict(self.state, job={"started_at": "t1", **job})
        return answer

    @property
    def posts(self):
        return [body for method, body, _token in self.asked if method == "POST"]


@pytest.fixture
def route(boot, monkeypatch):  # noqa: F811
    """The service runs, listens on its port, and answers the route."""
    boot.running = SimpleNamespace(pid=4711)
    monkeypatch.setattr(sb, "JOB_POLL_S", 0.01)
    fake = Route()
    monkeypatch.setattr(ws_client, "service_request", fake)
    Config.set("provider", "local")
    return fake


def _idle(bridge):
    return _until(lambda: not bridge._switching)


def _said(events):
    """Everything said in the chat, in order."""
    return [c[1] if c[0] == "system_note" else f"{c[1]}: {c[2]}"
            for c in events.calls if c[0] in ("system_note", "event_note")]


# ── the engine, its model and its memory ────────────────────────────────────────────

@pytest.mark.parametrize("call, body", [
    (dict(engine="vllm"), {"engine": "vllm", "install": False}),
    (dict(engine="vllm", install=True, model="a/b"),
     {"engine": "vllm", "install": True, "model": "a/b"}),
    (dict(engine="vllm", gpu_share=0.0), {"engine": "vllm", "install": False, "gpu_share": 0.0}),
])
def test_a_switch_is_the_routes_job(boot, route, call, body):  # noqa: F811
    """What is asked for goes out as the route names it, and the job's steps and its end are said.
    MUTATION: send another field name; drop a share of 0 (automatic); say the same step at every
    poll - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    step = {"running": True, "phase": "download_model", "step": 1, "steps": 4}
    route.jobs = [step, step, dict(step, phase="fit_check", step=2),
                  {"running": False, "result": DONE}]
    bridge.apply_engine(**call)
    assert _idle(bridge)
    assert route.posts == [body] and {t for *_x, t in route.asked} == {"tok"}
    assert _said(events) == ["Engine: 2/4 downloading the model",
                             "Engine: 3/4 checking that the model fits",
                             "The local engine is vLLM."]
    assert "chrome_changed" in events.names()


@pytest.mark.parametrize("result, sentence", [
    (dict(DONE, status="failed", code="no_fit", text="Too small.", detail="It stays llama."),
     "Engine: Too small. It stays llama."),
    ({"error": "boom-internal"}, "Engine: " + sb.ENGINE_BROKE_NOTE)])
def test_a_switch_that_failed_says_so_and_moves_no_provider(boot, route, result,  # noqa: F811
                                                            sentence):
    """MUTATION: move the provider without asking how it ended; show the job's own error - red."""
    Config.set("provider", "openai")
    bridge, events = boot.run(CHAT)
    _start(bridge)
    route.jobs = [dict({"running": False, "result": None}, **(
        result if "error" in result else {"result": result}))]
    bridge.apply_engine("vllm", make_local=True)
    assert _idle(bridge)
    assert _said(events) == [sentence]
    assert Config.get("provider") == "openai" and _saves(boot.service) == []


@pytest.mark.parametrize("log, named", [("/srv/vaf/logs/vllm_install.log",) * 2,
                                        (None, sb.SERVICE_LOG)])
def test_a_failed_install_names_the_services_log(boot, route, log, named):  # noqa: F811
    """The installer ran in the service, whose folders can be others; an older service does not
    say where. MUTATION: this terminal's own path - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    route.jobs = [{"running": False, **({"log": log} if log else {}), "result": dict(
        DONE, status="failed", code="install_failed", text="pip failed.")}]
    bridge.apply_engine("vllm", install=True)
    assert _idle(bridge) and _said(events) == [f"Engine: pip failed. Details: {named}"]


def test_a_provider_that_did_not_follow_is_said_as_that(boot, route, monkeypatch):  # noqa: F811
    """The engine did switch. MUTATION: the sentence of a failed engine switch - red."""
    from vaf.core import provider_switch
    Config.set("provider", "openai")
    bridge, events = boot.run(CHAT)
    _start(bridge)

    def broken(*a, **k):
        raise RuntimeError("boom-internal")
    monkeypatch.setattr(provider_switch, "switch_provider", broken)
    bridge.apply_engine("vllm", make_local=True)
    assert _idle(bridge)
    assert _said(events) == ["The local engine is vLLM.", "Provider: " + sb.PROVIDER_LEFT_NOTE]


@pytest.mark.parametrize("engine_first", [True, False])
def test_a_no_to_the_download_says_what_is_so(attached_app, route, missing,  # noqa: F811
                                              engine_first):
    """After an engine switch "nothing was switched" would be false. MUTATION: one note for both -
    red."""
    Config.set("provider", "openai")
    missing.name = "Qwen/Qwen3-4B-AWQ"
    app = attached_app.app
    said = _toasts(app)

    async def drive(pilot):
        await pilot.pause()
        if engine_first:
            app._bridge.apply_engine("vllm", make_local=True)
        else:
            app._bridge.apply_provider_change("local")
        assert await _settle(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        assert "downloads it now, 2.67 GB." in app.screen._question
        await press(pilot, "n")
        assert await _settle(pilot, lambda: said)
    _run(app, drive)
    assert said == [sb.ENGINE_ONLY_NOTE if engine_first else "Nothing was switched."]
    assert Config.get("provider") == "openai"


@pytest.mark.parametrize("make_local", [True, False])
def test_the_chat_moves_after_a_done_switch(boot, route, make_local):  # noqa: F811
    """With an API provider an engine picked to run the chat on brings the provider along, by the
    provider switch every terminal has; a vLLM model or share does not. MUTATION: ignore
    `make_local` - red."""
    Config.set("provider", "openai")
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.apply_engine("llama", make_local=make_local)
    assert _idle(bridge)
    assert Config.get("provider") == ("local" if make_local else "openai")
    assert _saves(boot.service) == ([{"provider": "local"}] if make_local else [])


@pytest.mark.parametrize("status, said", [
    (400, "vLLM needs an NVIDIA GPU."), (403, "Only an admin can do this."),
    (409, "A repair is running; wait for it to finish first.")])
def test_a_refusal_is_the_services_own_sentence(boot, route, status, said):  # noqa: F811
    bridge, events = boot.run(CHAT)
    _start(bridge)
    route.refuses = (said, status)
    bridge.apply_engine("vllm")
    assert _idle(bridge) and _said(events) == [f"Engine: {said}"]


@pytest.mark.parametrize("how", ["restarted", "silent", "back"])
def test_a_switch_whose_connection_ends(boot, route, monkeypatch, how):  # noqa: F811
    """A service started again has no such job, one that stays silent is asked only so long, and
    one that comes back in time still tells the end. MUTATION: take the job of another start; ask
    for ever; give up at the first silence - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    monkeypatch.setattr(sb, "JOB_LOST_S", 0.0 if how == "silent" else 60.0)
    route.jobs = [{"running": True}, {"running": True}, {"running": False, "result": DONE}]
    polls = []

    def before():
        if route.posts:
            polls.append(1)
            if how == "restarted":
                route.state = _state()
            elif how == "silent" or len(polls) < 3:
                raise ServiceRefused("gone")
    route.before = before
    bridge.apply_engine("vllm")
    assert _idle(bridge)
    assert _said(events) == (["The local engine is vLLM."] if how == "back"
                             else [f"Engine: {sb.JOB_LOST_NOTE}"])


def test_one_switch_at_a_time(boot, route):  # noqa: F811
    """While the service installs, a second switch of any kind is refused with its reason.
    MUTATION: leave `_switching` empty for an engine switch - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    go = threading.Event()
    route.before = lambda: go.wait(30)
    try:
        bridge.apply_engine("vllm")
        assert bridge.command_refusal("model") == sb.LOCAL_SWITCH_NOTE
        bridge.apply_engine("llama")
        bridge.apply_local_model("b.gguf")
        bridge.apply_provider_change("anthropic", "claude-x")
        assert _said(events) == [sb.LOCAL_SWITCH_NOTE] * 3
    finally:
        go.set()
    assert _idle(bridge) and bridge.command_refusal("model") == ""
    assert [p["engine"] for p in route.posts] == ["vllm"] and _saves(boot.service) == []


# ── the local model file ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("provider", ["local", "openai"])
def test_a_model_file_is_saved_by_the_service(boot, route, provider):  # noqa: F811
    """The one `model` key goes out, and it is said once the file has it. MUTATION: write it here
    - red."""
    Config.set("provider", provider)
    boot.service.models = ["b.gguf", 7, "a.gguf"]
    bridge, events = boot.run(CHAT)
    _start(bridge)
    assert bridge.list_local_models() == ["a.gguf", "b.gguf"]
    boot.service.hold = True
    bridge.apply_local_model("b.gguf")
    assert _until(lambda: _saves(boot.service))
    assert _saves(boot.service) == [{"model": "b.gguf"}] and Config.get("model") != "b.gguf"
    assert _said(events) == []
    while boot.service.serve():
        pass
    assert _idle(bridge) and Config.get("model") == "b.gguf"
    note = sb.MODEL_SET_NOTE if provider == "local" else sb.MODEL_KEPT_NOTE
    assert _said(events) == [note.format(name="b.gguf")]


@pytest.mark.parametrize("what, sentence", [
    ("drop", "Model: b.gguf: the VAF service did not take it over."),
    ("error", "Model: b.gguf: the VAF service did not take it over: disk full."),
    ("silence", "Model: b.gguf: the VAF service did not confirm it."),
    ("vllm", "Model: " + sb.GGUF_UNDER_VLLM_NOTE)])
def test_a_model_file_that_was_not_taken_is_said(boot, route, monkeypatch, what,  # noqa: F811
                                                 sentence):
    """Under vLLM a GGUF means nothing. MUTATION: trust `success` - red."""
    boot.service.save_drops = what == "drop"
    boot.service.save_error = "disk full" if what == "error" else ""
    if what == "silence":
        monkeypatch.setattr(sb, "SAVE_TIMEOUT_S", 0.05)
        boot.service.silent.add("save_config")
    elif what == "vllm":
        Config.set("local_engine", "vllm")
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.apply_local_model("b.gguf")
    assert _idle(bridge) and _said(events) == [sentence]
    assert Config.get("model") != "b.gguf"
    assert bool(_saves(boot.service)) is (what != "vllm")


def test_a_list_of_models_without_an_answer(boot, route, monkeypatch):  # noqa: F811
    """The wait ends by itself, and with the connection. MUTATION: do not end the open requests
    with the connection - red."""
    monkeypatch.setattr(sb, "SAVE_TIMEOUT_S", 0.05)
    boot.service.silent.add("get_models")
    bridge, _events = boot.run(CHAT)
    _start(bridge)
    with pytest.raises(sb.AttachedUnavailable, match="did not answer"):
        bridge.list_local_models()
    monkeypatch.setattr(sb, "SAVE_TIMEOUT_S", 300.0)
    raised = []

    def ask():
        try:
            bridge.list_local_models()
        except sb.AttachedUnavailable as exc:
            raised.append(str(exc))
    asking = threading.Thread(target=ask, daemon=True)
    asking.start()
    assert _until(lambda: len(bridge._model_lists) == 2)
    boot.running = None                             # it stays away
    boot.service.close()
    asking.join(30)
    assert len(raised) == 1 and bridge._model_lists == []


def test_a_request_is_listed_with_the_connection_it_goes_out_on(boot, route):  # noqa: F811
    """The connection ends and comes back between the call and the lock: the answer still finds
    the request. MUTATION: take the list before the lock - red."""
    boot.service.models = ["a.gguf"]
    bridge, _events = boot.run(CHAT)
    _start(bridge)
    real, before = bridge._save_lock, bridge._model_lists

    class Lock:
        def __enter__(self):
            real.acquire()
            if bridge._model_lists is before:       # as `_connection_ended` does
                bridge._model_lists = []

        def __exit__(self, *_exc):
            real.release()
    bridge._save_lock = Lock()
    assert bridge.list_local_models() == ["a.gguf"] and before == []


# ── the replies being written ───────────────────────────────────────────────────────

def test_the_model_picker_says_whom_a_switch_reaches(attached_app):  # noqa: F811
    """It switches for everybody too. MUTATION: leave the line out - red."""
    from textual.widgets import Static

    from vaf.cli.tui_app.screens import ModelScreen
    app = attached_app.app

    async def drive(pilot):
        await pilot.pause()
        for attached in (True, False):
            attached_app.bridge.attached = attached
            app.push_screen(ModelScreen())
            assert await _settle(pilot, lambda: isinstance(app.screen, ModelScreen))
            await pilot.pause()
            shown = " ".join(str(w.render()) for w in app.screen.query(Static))
            assert (FOR_EVERYONE in shown) is attached
            app.pop_screen()
            await pilot.pause()
    _run(app, drive)


def _pick(app, what):
    """What the engine's and the model file's rows call."""
    if what == "engine":
        app.switch_engine("vllm")
    else:
        choose_local_model(app, "b.gguf")


@pytest.mark.parametrize("what", ["engine", "model"])
@pytest.mark.parametrize("running, question, answer", [
    (0, "", ""), (1, ASK_ONE, "n"), (2, ASK_TWO, "escape"), (2, ASK_TWO, "enter"),
    (2, ASK_TWO, "y"), ("no field", "", ""), (None, ASK_UNKNOWN, "enter"),
    ("2", "", ""), (True, "", "")])
def test_other_replies_are_asked_about(attached_app, route, what, running, question,  # noqa: F811
                                       answer):
    """Only `y` switches: the Enter that made the pick is easily pressed twice, and the window
    names what it does here. A no is said. A service that gives no number is switched as a browser
    does it. MUTATION: Enter answers yes; the old row of keys; no note after a no; ignore the
    count; ask without the field; take a count that failed for none - red."""
    app, bridge, service = attached_app.app, attached_app.bridge, attached_app.service
    route.state = _state(running_replies=running)
    if running == "no field":
        del route.state["running_replies"]
    said = _toasts(app)

    def changed():
        return bool(route.posts or _saves(service))

    async def drive(pilot):
        await pilot.pause()
        _pick(app, what)
        if question:
            assert await _settle(pilot, lambda: isinstance(app.screen, ConfirmScreen))
            assert app.screen._question == question and not changed()
            assert "n / enter / esc no" in str(app.screen._keys.render())
            await press(pilot, answer)
            assert await _settle(pilot, lambda: not isinstance(app.screen, ConfirmScreen))
        if answer in ("", "y"):
            assert await _settle(pilot, changed)
        assert await _settle(pilot, lambda: not bridge._switching)
        assert not isinstance(app.screen, ConfirmScreen)
    _run(app, drive)
    assert changed() is (answer in ("", "y"))
    assert (said[-1] == "Nothing was switched.") is (not changed())


def test_an_api_main_chat_does_not_hide_other_replies(attached_app, route):  # noqa: F811
    """The service counts what runs on the local model, a sub-agent with a provider of its own
    among them, and an engine switch cuts it off whatever this chat runs on. MUTATION: ask with a
    local main provider only - red."""
    app = attached_app.app
    Config.set("provider", "openai")
    route.state = _state(running_replies=1)

    async def drive(pilot):
        await pilot.pause()
        app._model_chosen(("local", "", False, "vllm"))
        assert await _settle(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        assert app.screen._question == ASK_ONE and route.posts == []
        await press(pilot, "n")
    _run(app, drive)
    assert route.posts == [] and Config.get("provider") == "openai"


def test_enter_still_means_yes_elsewhere(attached_app):  # noqa: F811
    """MUTATION: make no the answer of Enter for every question - red."""
    app, answers = attached_app.app, []

    async def drive(pilot):
        await pilot.pause()
        app.ask_yes("Download several GB?", lambda: answers.append("yes"))
        assert await _settle(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        assert "n / esc no" in str(app.screen._keys.render())
        await press(pilot, "enter")
        assert await _settle(pilot, lambda: answers)
    _run(app, drive)


def test_a_model_file_for_an_api_provider_is_not_asked_about(attached_app, route):  # noqa: F811
    """It cuts off nothing. MUTATION: ask whatever the provider is - red."""
    Config.set("provider", "openai")
    route.state = _state(running_replies=4)

    async def drive(pilot):
        await pilot.pause()
        _pick(attached_app.app, "model")
        assert await _settle(pilot, lambda: Config.get("model") == "b.gguf")
    _run(attached_app.app, drive)
    assert route.asked == []


@pytest.mark.parametrize("what", ["engine", "model"])
@pytest.mark.parametrize("when", ["before", "meanwhile"])
def test_an_own_reply_refuses_the_switch(attached_app, route, what, when):  # noqa: F811
    """As for a provider switch, and again once the state is there, which takes a moment. The toast
    can stand over Settings, where esc stops nothing. MUTATION: drop either look; the sentence with
    esc in the toast - red."""
    app, bridge = attached_app.app, attached_app.bridge
    said = _toasts(app)

    async def drive(pilot):
        await pilot.pause()
        if when == "before":
            bridge.submit_turn("a question")
        else:
            route.before = lambda: bridge.busy or bridge.submit_turn("a question")
        _pick(app, what)
        assert await _settle(pilot, lambda: sb.REPLY_PLAIN_NOTE.format(what="switch") in said)
        await pilot.pause()
    _run(app, drive)
    assert "esc" not in sb.REPLY_PLAIN_NOTE and not any("see the chat" in s for s in said)
    assert route.posts == [] and _saves(attached_app.service) == []
    assert bool(route.asked) is (when == "meanwhile")


def test_a_setting_that_waits_for_a_reply_names_no_key(boot, route):  # noqa: F811
    """The context limit is changed in Settings too. MUTATION: the chat's sentence - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.submit_turn("a question")
    bridge.save_service_setting("n_ctx", 4096)
    assert events.of("setting_saved")[-1][-1] == sb.REPLY_PLAIN_NOTE.format(what="change it")


# ── a pick that was replaced ────────────────────────────────────────────────────────

class Held:
    """The state requests of a bridge, each answered when the test says so."""

    def __init__(self, monkeypatch, kind, answer):
        self.asked, self.answer = [], answer

        def engine_state(bridge, model=None):
            go = threading.Event()
            self.asked.append(go)
            assert go.wait(60)
            return answer
        monkeypatch.setattr(kind, "engine_state", engine_state)

    def release(self):
        for go in self.asked:
            go.set()


@pytest.fixture(params=["attached", "own agent"])
def terminal(request, monkeypatch, route):  # noqa: F811
    """Either kind of terminal over a stand-in switch: `calls` is what was handed to its bridge."""
    fixture = request.getfixturevalue(
        "attached_app" if request.param == "attached" else "smoke_app")
    app, bridge, calls = fixture.app, fixture.bridge, []
    if request.param != "attached":
        # Its polls run on the agent's lane, which refuses a pick while it is busy.
        for tick in ("drain_tick", "queue_tick"):
            monkeypatch.setattr(type(bridge), tick, lambda self: None)
    monkeypatch.setattr(type(bridge), "apply_engine",
                        lambda self, engine, **kw: calls.append((engine, kw)))
    monkeypatch.setattr(type(bridge), "apply_provider_change",
                        lambda self, *a, **kw: calls.append(a))
    monkeypatch.setattr(Config, "get_api_key", classmethod(lambda cls, provider: "a key"))
    yield SimpleNamespace(app=app, bridge=bridge, calls=calls, said=_toasts(app),
                          held=Held(monkeypatch, type(bridge), _state()))
    if request.param != "attached":
        bridge.shutdown()


async def _started(pilot, terminal):
    """The app is up, and its agent's lane is through with the session list and the context usage
    of the start: it refuses a pick until then, which a slow machine shows."""
    await pilot.pause()
    if not getattr(terminal.bridge, "attached", False):
        assert await _lane_done(pilot, terminal.bridge)
        assert await _settle(pilot, lambda: not terminal.bridge.busy)


@pytest.mark.parametrize("then, wanted", [
    (("local", "", False, "llama"), ("local",)),
    (("openai", "gpt-x", False, None), ("openai", "gpt-x")),
    (None, "vllm")])
def test_a_newer_pick_replaces_one_whose_state_is_late(terminal, then, wanted):
    """`local · vLLM` is picked and, while its state is on the way, something else: only that
    counts. Leaving the picker without a choice changes nothing. MUTATION: act on every answer;
    replace the pick for an engine only, or for a cancelled picker as well - red."""
    app, held = terminal.app, terminal.held
    Config.set("provider", "anthropic")

    async def drive(pilot):
        await _started(pilot, terminal)
        app._model_chosen(("local", "", False, "vllm"))
        assert await _settle(pilot, lambda: len(held.asked) == 1)
        app._model_chosen(then)
        held.release()
        assert await _settle(pilot, lambda: not _querying())
        await pilot.pause()
    _run(app, drive)
    assert [c if then else c[0] for c in terminal.calls] == [wanted]


def _querying():
    return [t for t in threading.enumerate() if t.name == "vaf-tui-query"]


def test_two_picks_ask_one_question(terminal):
    """MUTATION: act on every answer - red."""
    app, held = terminal.app, terminal.held
    Config.set("provider", "anthropic")
    held.answer["vllm"].update(needs_install=True, download_gb_at_least=4.0)

    async def drive(pilot):
        await _started(pilot, terminal)
        for asked in (1, 2):
            app._model_chosen(("local", "", False, "vllm"))
            assert await _settle(pilot, lambda: len(held.asked) == asked)
        held.release()
        assert await _settle(pilot, lambda: isinstance(app.screen, ConfirmScreen)
                             and not _querying())
        await pilot.pause()
        assert len([s for s in app.screen_stack if isinstance(s, ConfirmScreen)]) == 1
        await press(pilot, "y")
        assert await _settle(pilot, lambda: terminal.calls)
        assert not isinstance(app.screen, ConfirmScreen)
    _run(app, drive)
    assert len(terminal.calls) == 1


def test_a_question_waits_for_the_one_that_is_open(terminal):
    """MUTATION: push it on top - red."""
    app, held = terminal.app, terminal.held
    Config.set("provider", "anthropic")
    held.answer["vllm"].update(needs_install=True, download_gb_at_least=4.0)

    async def drive(pilot):
        await _started(pilot, terminal)
        app._model_chosen(("local", "", False, "vllm"))
        assert await _settle(pilot, lambda: held.asked)
        app.push_screen(ConfirmScreen("Another one?"))
        await pilot.pause()
        held.release()
        assert await _settle(pilot, lambda: not _querying())
        await pilot.pause(0.5)
        assert app.screen._question == "Another one?" and len(app.screen_stack) == 2
        await press(pilot, "n")
        assert await _settle(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        assert "Install vLLM" in app.screen._question
    _run(app, drive)


def test_a_pick_of_closed_settings_still_counts(terminal):
    """Settings are left while the state is on the way: the switch goes on and says so, and the
    closed screen is not drawn again. MUTATION: draw it without the look - red."""
    app = terminal.app
    Config.set("provider", "local")

    async def drive(pilot):
        await _started(pilot, terminal)
        screen = SettingsScreen()
        app.push_screen(screen)
        await pilot.pause()
        # Another model than the shown state's, so that both kinds of terminal ask.
        screen._switch_engine("vllm", model="a/b")
        assert await _settle(pilot, lambda: terminal.held.asked)
        await pilot.press("escape")
        assert await _settle(pilot, lambda: app.screen is not screen)
        Config.set("local_engine", "vllm")      # by a browser meanwhile: the menu has other rows
        terminal.held.release()
        assert await _settle(pilot, lambda: terminal.calls and not _querying())
        await pilot.pause()
    _run(app, drive)
    assert len(terminal.calls) == 1
    assert "see the chat for progress" in terminal.said[-1]


# ── one question before a download ──────────────────────────────────────────────────

@pytest.mark.parametrize("model, size", [("Qwen/Qwen3-4B-AWQ", "2.67 GB"),
                                         ("some one/x&y", "several GB")])
@pytest.mark.parametrize("running", [0, 2])
def test_a_model_that_is_not_here_is_asked_about_once(attached_app, route, model,  # noqa: F811
                                                      size, running):
    """The state is asked for the chosen model, and its download and the replies are one question.
    MUTATION: read the stored model's state; send the name unquoted; ask twice - red."""
    app = attached_app.app
    route.state = _state(running_replies=running,
                         vllm=dict(_state()["vllm"], model_downloaded=False))

    async def drive(pilot):
        await pilot.pause()
        app.switch_engine("vllm", model=model)
        assert await _settle(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        assert app.screen._question == (
            f"{model} ({size}) is not on this machine yet. "
            + ("It is downloaded first. " + ASK_TWO if running else "Download it and switch?"))
        assert route.posts == []
        await press(pilot, "y")
        assert await _settle(pilot, lambda: route.posts and not app._bridge._switching)
        assert not isinstance(app.screen, ConfirmScreen)
    _run(app, drive)
    assert route.posts == [{"engine": "vllm", "install": False, "model": model}]
    assert [parse_qs(q) for q in route.previews] == [{"model": [model]}]


# ── where the token goes ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("why", ["no service", "not its port", "expired", "not connected"])
def test_the_token_goes_to_nobody_but_the_service(boot, route, monkeypatch, why):  # noqa: F811
    """MUTATION: drop the look at who listens, or the end of the 12 hours - red."""
    import vaf.core.instance as instance
    asked = []
    monkeypatch.setattr(ws_client, "service_request", lambda *a, **k: asked.append(a))
    bridge, _events = boot.run(CHAT)
    if why == "no service":
        boot.running = None
    elif why == "not its port":
        boot.serving = instance.NOT_SERVING
    elif why == "expired":
        bridge._token_ends = time.time() + 30
    else:
        bridge._closed = True
    with pytest.raises(sb.AttachedUnavailable) as caught:
        bridge.engine_state()
    assert asked == [] and "tok" not in str(caught.value).replace("token", "")


class Listener:
    """A server on a free port: it answers every connection with `answer` and keeps what it
    heard."""

    def __init__(self, answer=b"", *, slowly=False):
        self.heard, self.answer, self.slowly = [], answer, slowly
        self._socket = socket.create_server(("127.0.0.1", 0))
        self.base = "http://127.0.0.1:%d" % self._socket.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                peer, _ = self._socket.accept()
            except OSError:
                return
            with peer:
                heard = b""
                try:
                    peer.settimeout(5)
                    while b"\r\n\r\n" not in heard:
                        part = peer.recv(65536)
                        if not part:
                            break
                        heard += part
                    self.heard.append(heard)
                    for at in range(len(self.answer)) if self.slowly else ():
                        peer.sendall(self.answer[at:at + 1])
                        time.sleep(0.02)
                    if not self.slowly:
                        peer.sendall(self.answer)
                except OSError:
                    pass

    def close(self):
        self._socket.close()


@pytest.fixture
def listen():
    made = []

    def _listen(*a, **k):
        made.append(Listener(*a, **k))
        return made[-1]
    yield _listen
    for one in made:
        one.close()


def _http(status, body=b"{}", *headers):
    lines = [f"HTTP/1.1 {status} X", f"Content-Length: {len(body)}", *headers, "", ""]
    return "\r\n".join(lines).encode("latin-1") + body


@pytest.mark.parametrize("status", [200, 302, 307])
def test_the_token_is_a_cookie_and_goes_nowhere_else(listen, monkeypatch, status):
    """No proxy of the environment and no redirect target hears of it. MUTATION: ask with `urllib`
    and its defaults; put the token into the path - red."""
    proxy, elsewhere = listen(_http(200)), listen(_http(200))
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, proxy.base)
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    service = listen(_http(status, b'{"ok": 1}', f"Location: {elsewhere.base}/there"))
    if status == 200:
        assert service_request(TOKEN, "POST", "/x", {"a": 1}, base=service.base) == {"ok": 1}
    else:
        with pytest.raises(ServiceRefused, match="does not understand") as caught:
            service_request(TOKEN, "GET", "/x", base=service.base)
        assert caught.value.code == status
    [heard] = service.heard
    lines = heard.decode().split("\r\n")
    assert [line for line in lines if TOKEN in line] == [f"Cookie: vaf_token={TOKEN}"]
    assert lines[0].endswith(" /x HTTP/1.1") and not any(
        line.lower().startswith("origin") for line in lines)
    assert proxy.heard == elsewhere.heard == []


def test_nothing_goes_out_before_the_look(listen):
    """The port answers, and is another program's by then. MUTATION: look after the request, or
    before the connection only - red."""
    other = listen(_http(200))
    seen = []

    def look():
        with socket.create_connection(("127.0.0.1", int(other.base.rsplit(":", 1)[1]))):
            seen.append(1)
        raise sb.AttachRefused("another program listens there")
    with pytest.raises(sb.AttachRefused):
        service_request(TOKEN, "GET", "/x", base=other.base, look=look)
    assert _until(lambda: len(other.heard) == 2) and seen == [1]
    assert other.heard == [b"", b""]


@pytest.mark.parametrize("answer, sentence", [
    (b"", ws_client.NO_ROUTE_ANSWER), (b"nonsense\r\n\r\n", ws_client.NO_ROUTE_ANSWER),
    (_http(200, b"[1]"), ws_client.UNREADABLE_ANSWER),
    (_http(200, b"[" * 200_000), ws_client.UNREADABLE_ANSWER),
    (_http(200, json.dumps({"x": TOKEN}).encode()), ws_client.UNREADABLE_ANSWER),
    (_http(200, b'{"x": "%s"}' % (b"y" * 200_000)), ws_client.UNREADABLE_ANSWER),
    (_http(403, b'{"detail": "Only an admin can do this."}'), "Only an admin can do this."),
    (_http(409, json.dumps({"detail": TOKEN}).encode()), "(HTTP 409)"),
    (_http(422, b'{"detail": [{"msg": "x"}]}'), "(HTTP 422)"),
    (_http(500, b'{"detail": "Traceback"}'), "(HTTP 500)")])
def test_every_other_answer_is_a_sentence(listen, monkeypatch, answer, sentence):
    """MUTATION: drop the size limit, the look for the token, or show a 500's text - red."""
    monkeypatch.setattr(ws_client, "MAX_ANSWER_BYTES", 200_000)
    with pytest.raises(ServiceRefused) as caught:
        service_request(TOKEN, "GET", "/x", base=listen(answer).base)
    assert sentence in caught.value.reason and TOKEN not in caught.value.reason


def test_a_slow_answer_ends_with_the_deadline(listen):
    """Each byte comes well within the limit and the whole answer does not. MUTATION: a plain
    socket timeout, which starts anew with every byte - red."""
    server = listen(_http(200, b" " * 500), slowly=True)
    with pytest.raises(ServiceRefused, match="in time"):
        service_request(TOKEN, "GET", "/x", base=server.base, timeout=0.5)


def test_no_more_than_the_limit_is_read(monkeypatch):
    """An answer without an end is given up at the limit, and one read waits no longer than the
    deadline. MUTATION: read it to its end; leave a read its own timeout - red."""
    monkeypatch.setattr(ws_client, "MAX_ANSWER_BYTES", 5000)
    with socket.create_server(("127.0.0.1", 0)) as server:
        def serve():
            peer, _ = server.accept()
            with peer:
                peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1000000\r\n\r\n" + b" " * 6000)
                while peer.recv(65536):         # stays open until the other side has gone
                    pass
        threading.Thread(target=serve, daemon=True).start()
        with pytest.raises(ServiceRefused, match="does not understand"):
            service_request(TOKEN, "GET", "/x", timeout=5,
                            base="http://127.0.0.1:%d" % server.getsockname()[1])
        with ws_client._DeadlineSocket(socket.AF_INET, socket.SOCK_STREAM) as quiet:
            quiet.settimeout(30)
            quiet.connect(server.getsockname())
            quiet.deadline = time.monotonic() + 0.2
            with pytest.raises(TimeoutError):
                quiet.recv_into(bytearray(1))
            assert quiet.gettimeout() <= 0.2


def test_a_token_that_is_no_header_is_not_quoted(listen):
    """http.client's own error names the header it refuses. MUTATION: catch its errors only - red."""
    with pytest.raises(ServiceRefused) as caught:
        service_request("bad\r\ntoken", "GET", "/x", base=listen(_http(200)).base)
    assert "bad" not in str(caught.value) and caught.value.__suppress_context__


def _random_answer(rnd):
    """An answer that is anything between a good one and noise."""
    text = rnd.choice([b"{}", b'{"detail": "no"}', b"[]", b"null", b'{"a": NaN}', b'"x"',
                       json.dumps({"detail": TOKEN}).encode(), b'{"a": "\\ud800"}',
                       b"9" * 6000, rnd.randbytes(rnd.randrange(200)),
                       b"[" * rnd.randrange(1, 3000)])
    length = rnd.choice([len(text), len(text) + rnd.randrange(1, 50), 0, -1, "x", 10 ** 30])
    status = rnd.choice([200, 202, 204, 301, 400, 403, 409, 500, 100, 101, 999, 0, "abc"])
    headers = [f"Content-Length: {length}"] if rnd.random() < 0.7 else []
    headers += rnd.choice([[], ["Transfer-Encoding: chunked"], [f"X-A: {TOKEN}"], ["no colon"],
                           ["Location: http://127.0.0.1:1/"], ["X: " + "y" * 70000],
                           [f"H{n}: 1" for n in range(120)]])
    answer = "\r\n".join([f"HTTP/{rnd.choice(['1.1', '1.0', '9'])} {status} {TOKEN}", *headers,
                          "", ""]).encode("latin-1") + text
    return answer[:rnd.randrange(len(answer) + 1)] if rnd.random() < 0.2 else answer


def _fuzz_answers(listen, draws, seed):
    rnd, server, good = random.Random(seed), listen(), 0
    for _ in range(draws):
        server.answer = _random_answer(rnd)
        try:
            answer = service_request(TOKEN, "GET", "/x", base=server.base, timeout=20)
            assert isinstance(answer, dict) and TOKEN not in json.dumps(answer)
            good += 1
        except ServiceRefused as exc:
            assert exc.reason and TOKEN not in str(exc) + repr(exc.args)
    return good


def test_answers_fuzz(listen):
    """Whatever comes back is a dict or one sentence, and names the token in neither. MUTATION:
    catch only OSError - red."""
    assert _fuzz_answers(listen, 200, 691) > 1


# ── the screens ─────────────────────────────────────────────────────────────────────

async def _open(pilot, app, *menus):
    """Settings, and the submenus `menus` one after the other, by their rows."""
    app.action_settings()
    assert await _settle(pilot, lambda: isinstance(app.screen, SettingsScreen)
                         and app.screen._rows)
    screen = app.screen
    for menu in menus:
        screen._activate([r[1] for r in screen._rows].index(menu))
        await pilot.pause()
    return screen


def _kinds(screen):
    return [row[0] for row in screen._rows]


@pytest.mark.parametrize("menu, loaded", [("engine", "engine_pick"), ("local_model",
                                                                      "local_model")])
def test_settings_stay_usable_while_the_state_loads(attached_app, route, monkeypatch,  # noqa: F811
                                                    menu, loaded):
    """The service takes its time: the row says so, keys still work, and an answer for a menu
    that was left, or for Settings that are closed, changes nothing. MUTATION: ask on the UI
    thread; take an answer nobody waits for - red."""
    app, bridge = attached_app.app, attached_app.bridge
    go, asked = threading.Event(), []
    attached_app.service.models = ["a.gguf"]
    real = getattr(type(bridge), "engine_state" if menu == "engine" else "list_local_models")

    def slow(self):
        asked.append(threading.current_thread())
        go.wait(30)
        return real(self)
    monkeypatch.setattr(type(bridge), real.__name__, slow)

    async def drive(pilot):
        try:
            await pilot.pause()
            screen = await _open(pilot, app, menu)
            assert _kinds(screen) == ["note", "back"] and "loading" in screen._rows[0][2]
            await pilot.press("escape")
            assert screen._stack == ["main"]
            await pilot.press("down", "up")
            await _settle(pilot, lambda: len(asked) == 1)
            screen._activate([r[1] for r in screen._rows].index(menu))
            first = screen._waits["_engine_state" if menu == "engine" else "_local_models"]
            await pilot.press("escape", "escape")
            assert await _settle(pilot, lambda: not isinstance(app.screen, SettingsScreen))
            assert screen._waits == {} and first is not None
            again = await _open(pilot, app, menu)
        finally:
            go.set()
        assert await _settle(pilot, lambda: loaded in _kinds(again))
        assert await _settle(pilot, lambda: not any(t.is_alive() for t in asked))
        assert screen._engine_state is None and screen._local_models is None
        assert threading.main_thread() not in asked and len(asked) == 3
    _run(app, drive)


def test_the_rows_switch_and_the_marker_follows(attached_app, route):  # noqa: F811
    """GPU memory, the engine and the local model from Settings, by their rows, and the open list
    marks the new model once the service has it. MUTATION: relabel nothing after a switch; keep
    the old refusal - red."""
    app, service = attached_app.app, attached_app.service
    said = _toasts(app)
    service.models = ["a.gguf", "b.gguf"]
    Config.set("model", "a.gguf")

    async def drive(pilot):
        await pilot.pause()
        screen = await _open(pilot, app, "local_model")
        assert await _settle(pilot, lambda: "local_model" in _kinds(screen))
        assert screen._rows[0] == ("note", None, FOR_EVERYONE) and "▍" in screen._rows[1][2]
        screen._activate(2)
        assert await _settle(pilot, lambda: "▍" in str(screen._row_statics[2].render()))
        assert "▍" not in str(screen._row_statics[1].render())
        await pilot.press("escape")
        screen._activate([r[1] for r in screen._rows].index("engine"))
        assert await _settle(pilot, lambda: "engine_pick" in _kinds(screen))
        assert screen._rows[0] == ("note", None, FOR_EVERYONE)
        screen._activate([r[1] for r in screen._rows].index("vllm"))
        assert await _settle(pilot, lambda: route.posts and not app._bridge._switching)
        assert screen._stack == ["main"]
        route.state = _state(engine="vllm")
        screen._activate([r[1] for r in screen._rows].index("engine"))
        assert await _settle(pilot, lambda: ("submenu", "gpu_share") in
                             [r[:2] for r in screen._rows])
        screen._activate([r[1] for r in screen._rows].index("gpu_share"))
        assert screen._rows[0] == ("note", None, FOR_EVERYONE)
        screen._activate([r[1] for r in screen._rows].index(0.7))
        assert await _settle(pilot, lambda: len(route.posts) == 2)
    _run(app, drive)
    assert _saves(service) == [{"model": "b.gguf"}]
    assert route.posts == [{"engine": "vllm", "install": False},
                           {"engine": "vllm", "install": False, "gpu_share": 0.7}]
    assert said == ["reading the local engine's state ...",
                    "asking the VAF service - see the chat for progress"] * 3


def test_the_picker_asks_the_service_before_the_install(attached_app, route):  # noqa: F811
    """`local · vLLM` in the picker: the state comes from the service off the UI thread, then the
    question about the size, then the switch. MUTATION: read the state here - red."""
    app = attached_app.app
    _toasts(app)
    route.state = _state(vllm=dict(_state()["vllm"], needs_install=True,
                                   download_gb_at_least=4.0))

    async def drive(pilot):
        await pilot.pause()
        app._model_chosen(("local", "", False, "vllm"))
        assert await _settle(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        assert "Install vLLM 0.32.0" in app.screen._question and route.posts == []
        await press(pilot, "y")
        assert await _settle(pilot, lambda: route.posts)
        assert await _settle(pilot, lambda: not app._bridge._switching)
    _run(app, drive)
    assert route.posts == [{"engine": "vllm", "install": True}]


def test_menus_show_why_there_is_no_answer(attached_app, route):  # noqa: F811
    """The service's own sentence, a user account's refusal among them. MUTATION: "try again" for
    every failure - red."""
    app = attached_app.app
    said = _toasts(app)
    route.refuses = ("Only an admin can do this.", 403)

    async def drive(pilot):
        await pilot.pause()
        app._model_chosen(("local", "", False, "vllm"))
        assert await _settle(pilot, lambda: "Only an admin can do this." in said)
        screen = await _open(pilot, app, "engine")
        assert await _settle(pilot, lambda: "Only an admin" in screen._rows[0][2])
    _run(app, drive)
    assert route.posts == []


def test_a_running_switch_is_a_toast_in_settings(attached_app, route):  # noqa: F811
    """Settings covers the chat, so a refusal there is a toast and no progress is promised.
    MUTATION: hand the pick over without the look - red."""
    app = attached_app.app
    said = _toasts(app)

    async def drive(pilot):
        await pilot.pause()
        app._bridge.submit_turn("a question")
        screen = await _open(pilot, app, "engine")
        assert await _settle(pilot, lambda: "engine_pick" in _kinds(screen))
        screen._activate([r[1] for r in screen._rows].index("vllm"))
        assert screen._stack == ["main", "engine"]
    _run(app, drive)
    assert said == [sb.REPLY_PLAIN_NOTE.format(what="switch")] and route.posts == []


@pytest.mark.parametrize("state", [
    {}, _state(engine="other"), _state(support="x"), _state(vllm=None),
    _state(engine="vllm", vllm=dict(_state()["vllm"], memory={"total_mb": 10240, "steps": [7]}))])
def test_a_state_of_another_shape_is_said(attached_app, route, state):  # noqa: F811
    """In the rows and at a pick, and the app goes on. MUTATION: take any answer; build the rows
    without the look - red."""
    app = attached_app.app
    said = _toasts(app)
    route.state = dict({"job": {"started_at": None}}, **state)

    async def drive(pilot):
        await pilot.pause()
        if "memory" not in str(state):
            app._model_chosen(("local", "", False, "vllm"))
            assert await _settle(pilot, lambda: ENGINE_UNREADABLE in said)
        screen = await _open(pilot, app, "engine")
        assert await _settle(pilot, lambda: isinstance(screen._engine_state, dict)
                             or ENGINE_UNREADABLE in screen._rows[0][2])
        if ("submenu", "gpu_share") in [r[:2] for r in screen._rows]:
            screen._activate([r[1] for r in screen._rows].index("gpu_share"))
        assert screen._rows[0][2] == ENGINE_UNREADABLE and _kinds(screen) == ["note", "back"]
        await pilot.press("escape")
    _run(app, drive)
    assert route.posts == []


def _damaged(rnd, value):
    """`value` with some of its parts gone or of another kind."""
    if rnd.random() < 0.12:
        return rnd.choice([None, 7, -1.5, "x", "[/] [b", [], {}, [7], {"repo": []}, True,
                           float("nan"), 10 ** 400])
    if isinstance(value, dict):
        return {key: _damaged(rnd, part) for key, part in value.items() if rnd.random() > 0.08}
    if isinstance(value, list):
        return [_damaged(rnd, part) for part in value]
    return value


def _fuzz_states(app, pilot_drive, draws, seed):
    """Every menu and every pick over damaged states: rows or the sentence, never an error."""
    rnd, seen = random.Random(seed), {"rows": 0, "unreadable": 0}
    screen = SettingsScreen()
    memory = {"total_mb": 10240, "configured": 0.7, "auto_share": 0.8, "reserve_mb": 200,
              "steps": [{"share": 0.7, "ok": True, "max_model_len": 4096},
                        {"share": 0.5, "ok": False, "max_model_len": 0}]}
    whole = _state(engine="vllm", running_replies=2, vllm=dict(
        _state()["vllm"], memory=memory, model_downloaded=False, preview="a/b",
        needs_install=True, installed_version="0.31.0", download_gb_at_least=4.0))

    async def drive(pilot):
        await pilot.pause()
        await app.push_screen(screen)
        app.off_thread = lambda work, done: done(work(), None)
        app.push_screen = lambda *a, **k: None
        for _ in range(draws):
            state = _damaged(rnd, dict(whole, engine=rnd.choice(["llama", "vllm"])))
            app._bridge.engine_state = lambda model=None: state
            screen._engine_state = state if isinstance(state, dict) else "no answer"
            for menu in ("engine", "gpu_share", "local_model"):
                screen._local_models = []
                screen._stack = ["main", menu]
                screen._rebuild()
                for row in screen._rows:
                    str(Static(screen._row_markup(*row)).render())
                unreadable = screen._rows[0][2] == ENGINE_UNREADABLE
                seen["unreadable" if unreadable else "rows"] += 1
            app.switch_engine("vllm", model=rnd.choice([None, "auto", "a/b"]))
            app.choose_local_engine("vllm")
            choose_local_model(app, "b.gguf")
        await pilot.pause()
        screen._stack = ["main"]
        screen._rebuild()
    pilot_drive(app, drive)
    return seen


def test_states_fuzz(attached_app, route, monkeypatch):  # noqa: F811
    """MUTATION: build the rows without the look, or act on the state without it - red."""
    monkeypatch.setattr(sb.ServiceBridge, "apply_engine", lambda self, *a, **k: None)
    monkeypatch.setattr(sb.ServiceBridge, "apply_local_model", lambda self, *a, **k: None)
    _toasts(attached_app.app)
    seen = _fuzz_states(attached_app.app, _run, 60, 691)
    assert seen["rows"] > 20 and seen["unreadable"] > 20


# ── VAF's own app ───────────────────────────────────────────────────────────────────

@pytest.fixture(params=["this machine", "network and tls"])
def real(request, live_service, monkeypatch, tmp_path, no_engine):  # noqa: F811
    """The terminal's bridge on VAF's own app and its real `/ws`: the server's own port, and the
    internal one it has while the local network and TLS are on, an instance of its own as the
    service builds it, where every request passes the sign-in as well. Only the switch, this
    machine's state and who listens there are replaced."""
    import uvicorn

    import vaf.api.system_routes as sr
    import vaf.auth.crypto as crypto
    import vaf.core.instance as instance
    import vaf.core.parent_relay as parent_relay
    import vaf.core.subagent_ipc as ipc_mod
    from door_harness import serving
    from vaf.core import container_jobs
    from vaf.core.platform import Platform
    from vaf.harness.web_server import AppSettings, create_app
    base, token = live_service
    # What the routes read a token with. A token they cannot read counts as none, and a program on
    # this machine without one is the local admin.
    monkeypatch.setattr(crypto, "_get_jwt_secret", lambda: "s" * 32)
    if request.param == "network and tls":
        Config.set("local_network_enabled", True)
        Config.set("local_network_tls_enabled", True)
        assert parent_relay.internal_api_base() == "http://127.0.0.1:8005"
        server = serving(uvicorn.Config(create_app(AppSettings(
            label="internal", starts_services=False)), lifespan="off", log_level="error"))
    else:
        assert parent_relay.internal_api_base() == "http://127.0.0.1:8001"
        server = None
    # A sub-agent queue of its own: the route counts the sub-agents in it, and the one of the test
    # home can hold a file that an earlier test wrote with another key.
    with monkeypatch.context() as scratch:
        scratch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path / "queue"))
        queue = ipc_mod.SubAgentIPC()
    monkeypatch.setattr(ipc_mod, "_ipc_instance", queue)
    monkeypatch.setattr(container_jobs, "_running", None)
    monkeypatch.setattr(sr, "_engine_state", dict(sr._engine_state, running=False, result=None))
    monkeypatch.setattr(le, "state", lambda model=None: _state(running_replies="not the route's"))
    monkeypatch.setattr(le, "validate", lambda engine, model=None, gpu_share=None: engine)
    monkeypatch.setattr(sb, "JOB_POLL_S", 0.01)
    monkeypatch.setattr(instance, "find_service", lambda: SimpleNamespace(pid=4711))
    monkeypatch.setattr(instance, "wait_until_serving", lambda *a, **k: instance.SERVING)
    state = SimpleNamespace(applied=[], go=threading.Event(), jobs=[], token=token)
    state.go.set()

    def apply(engine, **kw):
        kw.pop("output")
        kw.pop("progress")({"phase": "fit_check", "step": 2, "steps": 4})
        assert state.go.wait(60)
        state.applied.append((engine, kw))
        return le.EngineSwitch("done", "switched_vllm", DONE["text"], "vllm")
    monkeypatch.setattr(le, "apply", apply)

    def start_job(target, args, name, kind, job):
        assert target is sr._run_engine_switch
        state.jobs.append(threading.Thread(target=target, args=args, daemon=True))
        state.jobs[-1].start()
    monkeypatch.setattr(sr, "_start_job", start_job)
    made = []

    def attach(token=token):
        events = Recorder()
        sock = ws_client.ServiceSocket.connect(token, base=state.base, open_timeout=10)
        bridge = sb.ServiceBridge(sock, events, token=token, token_ends=time.time() + 3600)
        made.append(bridge)
        bridge.open_chat(None)
        return _start(bridge), events
    state.attach = attach
    try:
        state.base = base if server is None else "http://127.0.0.1:%d" % server.__enter__()[0]
        monkeypatch.setattr(parent_relay, "internal_api_base", lambda: state.base)
        yield state
    finally:
        state.go.set()
        for bridge in made:
            bridge.shutdown()
        for job in state.jobs:
            job.join(30)
        if server is not None:
            server.__exit__(None, None, None)


def test_real_route_switches_the_engine(real):  # noqa: F811
    """Engine, vLLM model, install and GPU memory reach `local_engine.apply` through the sign-in
    and the origin guard. MUTATION: another field name; the token in a header of its own - red."""
    Config.set("provider", "local")
    bridge, events = real.attach()
    assert bridge.engine_state()["running_replies"] == 0, "the route's own number"
    bridge.apply_engine("vllm", model="a/b", install=True, gpu_share=0.7)
    assert _idle(bridge)
    assert real.applied == [("vllm", {"model": "a/b", "install": True, "gpu_share": 0.7})]
    assert _said(events)[-1] == DONE["text"]


def test_real_app_lists_and_saves_the_model_file(real, monkeypatch):
    """The setting the browser changes, saved by the service, whose agents then read it again.
    MUTATION: write the file here and send nothing - red."""
    import vaf.core.task_queue as tq
    from vaf.core import backend
    Config.set("provider", "local")
    queued = []
    monkeypatch.setattr(tq, "enqueue_system_command", lambda *a, **k: queued.append(a[0]))
    monkeypatch.setattr(backend, "is_selectable_model", lambda name: name == "b.gguf")
    here = Path.glob
    monkeypatch.setattr(Path, "glob", lambda self, pattern, **k: (
        [self / "mmproj.gguf", self / "b.gguf"] if pattern == "*.gguf"
        else here(self, pattern, **k)))
    monkeypatch.setattr(Path, "exists", lambda self, _real=Path.exists, **k: (
        self.name == "models" or _real(self, **k)))
    bridge, events = real.attach()
    assert bridge.list_local_models() == ["b.gguf"]
    queued.clear()
    bridge.apply_local_model("b.gguf")
    assert _idle(bridge)
    assert Config.get("model") == "b.gguf" and queued == ["RELOAD_CONFIG"]
    assert _said(events) == [sb.MODEL_SET_NOTE.format(name="b.gguf")]


def test_real_route_refuses_a_user_account(real, monkeypatch):
    """With the local network on, the role decides and not the machine the request comes from;
    without it this machine's programs are the local admin, by design. The terminal shows the
    refusal. MUTATION: drop `require_admin` from the route - red."""
    import jwt
    Config.set("local_network_enabled", True)
    claims = jwt.decode(real.token, "s" * 32, algorithms=["HS256"])
    token = jwt.encode(dict(claims, role="user", username="bob",
                            user_scope_id="ab12cd34-0000-0000-0000-000000000001"),
                       "s" * 32, algorithm="HS256")
    for method, body in (("GET", None), ("POST", {"engine": "vllm"})):
        with pytest.raises(ServiceRefused) as caught:
            service_request(token, method, sb.ENGINE_ROUTE, body, base=real.base)
        assert (caught.value.code, caught.value.reason) == (403, "Only an admin can do this.")
    bridge, events = real.attach(token)
    bridge.apply_engine("vllm")
    assert _idle(bridge) and _said(events) == ["Engine: Only an admin can do this."]
    assert real.applied == []


def test_real_origin_guard_is_in_front(real):
    """The same request of a foreign page is refused: the tests above went through the guard."""
    connection = http.client.HTTPConnection("127.0.0.1", int(real.base.rsplit(":", 1)[1]),
                                            timeout=30)
    connection.request("POST", sb.ENGINE_ROUTE, body=b'{"engine": "vllm"}', headers={
        "Content-Type": "application/json", "Origin": "http://evil.example",
        "Cookie": f"vaf_token={real.token}"})
    assert connection.getresponse().status == 403 and real.applied == []
    connection.close()


def test_real_switch_goes_on_when_the_terminal_closes(real):
    """MUTATION: run the switch in the terminal's process - red (`no_engine`)."""
    import vaf.api.system_routes as sr
    bridge, events = real.attach()
    real.go.clear()
    bridge.apply_engine("vllm", install=True)
    assert _until(lambda: _said(events) == ["Engine: 3/4 checking that the model fits"])
    bridge.shutdown()
    assert _idle(bridge) and real.applied == [] and sr._engine_state["running"]
    real.go.set()
    assert _until(lambda: not sr._engine_state["running"])
    assert sr._engine_state["result"]["status"] == "done" and len(real.applied) == 1
    assert _said(events) == ["Engine: 3/4 checking that the model fits"]
