# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Switching the provider and changing settings from the attached terminal
(vaf/cli/tui_app/service_bridge.py, WHAT THE SERVICE'S AGENTS TAKE OVER): the terminal writes a
switch with the one switch of every terminal and then tells the service, which writes the few
settings its agents hold as a copy itself. `attach_harness.FakeService` plays the service, one
test asks the real server. No key check leaves the machine (`key_check`), nothing is downloaded
and no model starts. Each test names the mutation it catches.
"""
import json
import logging
import threading
from types import SimpleNamespace

import pytest

from attach_harness import Recorder, press
from test_tui_service_bridge import (  # noqa: F401 (the fixtures)
    CHAT, _notes, _run, _settle, _start, _until, attached_app, boot, live_service)
from vaf.cli.tui_app import service_bridge as sb
from vaf.cli.tui_app.screens import (
    ApiKeyScreen, ConfirmScreen, ModelScreen, SERVICE_HELD_KEYS, SettingsScreen)
from vaf.core.config import Config

KEY = "sk-synthetic-0123456789"
MODEL = "claude-x"
GGUF = "Qwen3.5-4B-Q4_K_M.gguf"
OTHER = "web_chat-other-0002"


@pytest.fixture(autouse=True)
def config_file(tmp_path, monkeypatch):
    """A configuration file and a key store of this test's own, on an API provider."""
    from vaf.core import inference_profile, migrations
    path = tmp_path / "config.json"
    monkeypatch.setattr(Config, "CONFIG_FILE", path)
    monkeypatch.setattr(Config, "APP_DIR", tmp_path)
    monkeypatch.setattr(Config, "_filelock", None)
    monkeypatch.delenv(inference_profile.NO_LOCAL_ENV, raising=False)
    path.write_text(json.dumps({
        "config_format_version": migrations.CONFIG_FORMAT_VERSION, "provider": "openai",
        "persist_server": False, "n_ctx": 32768, "speech_language": "en-US"}), encoding="utf-8")
    Config.set_api_key("openai", "sk-synthetic-openai-1")
    Config.set_api_key("anthropic", "sk-synthetic-anthropic-1")
    return path


@pytest.fixture(autouse=True)
def key_check(monkeypatch):
    """The request that checks a typed key: recorded and answered here, never sent."""
    from vaf.core import provider_switch
    state = SimpleNamespace(asked=[], models=[], typed=[], answer="ok", during=lambda: None)

    def check(provider, model, key):
        state.asked.append(provider)
        state.models.append(model)
        state.typed.append(key == KEY)
        state.during()
        return state.answer
    monkeypatch.setattr(provider_switch, "check_key", check)
    return state


@pytest.fixture(autouse=True)
def missing(monkeypatch):
    """What the next local start would download, as the test says."""
    from vaf.core import backend
    state = SimpleNamespace(name="")
    monkeypatch.setattr(backend, "missing_local_model", lambda: state.name)
    return state


def _saves(service):
    return [f["config"] for f in service.sent if f["type"] == "save_config"]


def _switched(bridge):
    return _until(lambda: not bridge._switching)


def _said(events, text):
    return [n for (n,) in events.of("system_note") if text in n]


# ── the switch ──────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("opened", ["model", "provider", "api_model"])
def test_an_api_pick_switches_and_tells_the_service(attached_app, opened):  # noqa: F811
    """`/model` and both Settings rows open the picker; a pick writes provider and model here,
    sends those keys alone, and is said once the service answered. MUTATION: send the whole
    configuration; say it before the answer - red."""
    from vaf.cli.tui_app.widgets import TopBar
    app, service = attached_app.app, attached_app.service
    picked = ModelScreen._models_for("openai")[1]
    service.hold = True

    async def drive(pilot):
        await pilot.pause()
        app._submitted(SimpleNamespace(text="/model" if opened == "model" else "s"))
        if opened != "model":
            assert await _settle(pilot, lambda: isinstance(app.screen, SettingsScreen))
            await pilot.pause()
            app.screen._activate([r[0] for r in app.screen._rows].index(opened))
        assert await _settle(pilot, lambda: isinstance(app.screen, ModelScreen))
        await pilot.pause()
        app.screen.query_one("#model-list").index = app.screen._rows.index(("model", picked))
        await pilot.press("enter")
        assert await _settle(pilot, lambda: _saves(service))
        assert _saves(service) == [{"provider": "openai", "api_model_openai": picked}]
        assert Config.get("api_model_openai") == picked
        assert not any(picked in n for n in _notes(app))
        while service.serve():
            pass
        assert await _settle(pilot, lambda: any(picked in n for n in _notes(app)))
        assert any(n.endswith(f"({picked}). The VAF service uses it from the next message on.")
                   for n in _notes(app))
        assert picked in app.query_one("#topbar", TopBar).model_chip
        assert len(_saves(service)) == 1
    _run(app, drive)


def test_the_bar_names_the_model_before_the_sentence_does(boot):  # noqa: F811
    """The two reach the screen one after the other, from a thread of their own, and between
    them the bar would still name the model that was left. MUTATION: refresh the bar after the
    sentence - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    before = len(events.names())
    bridge.apply_provider_change("anthropic", MODEL)
    assert _switched(bridge)
    assert events.names()[before:] == ["chrome_changed", "system_note"]


def test_the_switch_over_the_real_server(live_service, monkeypatch):  # noqa: F811
    """The real `/ws` handler queues one reload for the switch, and no observer of the service
    hears a provider change: that one would move the agents while a reply still runs. MUTATION:
    leave the write to the frame; drop the frame - red."""
    import vaf.core.task_queue as tq
    from vaf.harness.ws_client import ServiceSocket
    base, token = live_service
    queued, heard = [], []
    monkeypatch.setattr(tq, "enqueue_system_command",
                        lambda command, **k: queued.append((command, k.get("priority"))))
    monkeypatch.setattr(Config, "_observers", [
        lambda key, *_: heard.append((key, threading.current_thread().name))])
    events = Recorder()
    bridge = sb.ServiceBridge(ServiceSocket.connect(token, base=base, open_timeout=10), events)
    try:
        bridge.open_chat(None)
        bridge.start()
        del queued[:]
        bridge.apply_provider_change("anthropic", MODEL)
        assert _until(lambda: _said(events, "from the next message on"), 10), events.calls
    finally:
        bridge.shutdown()
    assert queued == [("RELOAD_CONFIG", 1)]
    assert Config.get("provider") == "anthropic"
    assert Config.get("api_model_anthropic") == MODEL
    assert {thread for key, thread in heard if key in ("provider", "api_model_anthropic")} == {
        "vaf-attach-provider"}


def test_the_key_reaches_no_frame_note_or_log(attached_app, config_file, key_check,  # noqa: F811
                                              caplog):
    """Typed into the key field, checked before the provider moves, stored encrypted, and in
    nothing else. MUTATION: put `api_key_<p>` into the frame; name it in a note; check another key
    than the typed one - red."""
    app, service = attached_app.app, attached_app.service
    caplog.set_level(logging.DEBUG)
    before = []
    key_check.during = lambda: before.append(Config.get("provider"))
    said = []

    async def drive(pilot):
        await pilot.pause()
        app.action_model()
        assert await _settle(pilot, lambda: isinstance(app.screen, ModelScreen))
        await pilot.pause()
        app.screen.query_one("#model-list").index = app.screen._rows.index(
            ("provider", "anthropic"))
        await pilot.press("k")
        assert await _settle(pilot, lambda: isinstance(app.screen, ApiKeyScreen))
        await pilot.pause()
        app.screen.query_one("#apikey-input").value = KEY
        await pilot.press("enter")
        assert await _settle(pilot, lambda: any("from the next message" in n
                                                for n in _notes(app)))
        said.extend(_notes(app))
    _run(app, drive)
    assert Config.get_api_key("anthropic") == KEY
    assert key_check.asked == ["anthropic"] and before == ["openai"] and key_check.typed == [True]
    assert _saves(service) == [{"provider": "anthropic"}]
    # Asked without the values, so a failure of this test does not print the key either.
    chats = json.dumps([service.chats, attached_app.bridge.session.messages])
    leaks = [name for name, text in {
        "frames": json.dumps(service.sent), "notes": "\n".join(said), "log": caplog.text,
        "chat": chats, "config": config_file.read_text(encoding="utf-8")}.items() if KEY in text]
    assert leaks == []


def test_a_failed_key_check_sends_nothing(boot, key_check):  # noqa: F811
    """The service reads the key from the store, so the one it runs on stays there too. MUTATION:
    send after a refusal; store the key before the check - red."""
    key_check.answer = "rejected"
    stored = Config.get_api_key("anthropic")
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.apply_provider_change("anthropic", new_key=KEY)
    assert _switched(bridge)
    assert Config.get_api_key("anthropic") == stored != KEY
    (note,) = events.of("event_note")
    assert note[0] == "Provider" and "did not accept this API key" in note[1] and note[2] == "warning"
    assert Config.get("provider") == "openai" and _saves(boot.service) == []
    assert not any(KEY in str(call) for call in events.calls)
    assert events.of("system_note") == [("Checking the API key ...",)]


def test_a_check_that_settles_nothing_is_said(boot, key_check):  # noqa: F811
    """No network, no credit: the switch goes on, with the reason. MUTATION: drop the note; do
    not hand on the picked model - red."""
    key_check.answer = "unreachable"
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.apply_provider_change("openai", "gpt-picked", new_key=KEY)
    assert _until(lambda: _said(events, "from the next message on"))
    assert key_check.models == ["gpt-picked"]
    assert events.of("event_note") == [
        ("Provider", "The API key could not be checked: OpenAI could not be reached.", "warning")]


def test_a_reply_that_starts_during_the_key_check_stops_the_switch(  # noqa: F811
        boot, key_check):
    """Nothing is written then, and the typed key stays stored. MUTATION: ask no `before_write` -
    red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    key_check.during = lambda: bridge.submit_turn("one more question")
    bridge.apply_provider_change("anthropic", new_key=KEY)
    assert _until(lambda: events.of("event_note"))
    assert events.of("event_note") == [("Provider", (
        "A reply is being written; switch once it has ended (esc stops it). The API key is "
        "saved."), "warning")]
    assert Config.get("provider") == "openai" and _saves(boot.service) == []
    assert Config.get_api_key("anthropic") == KEY


@pytest.mark.parametrize("what", ["switch", "setting"])
def test_no_thread_left_is_said_and_frees_the_switch(boot, monkeypatch, what):  # noqa: F811
    """`Thread.start` raises on the UI thread, whose crash report would print the typed key.
    MUTATION: start without the guard; leave `_switching` set - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)

    class NoThread(threading.Thread):
        def start(self):
            raise RuntimeError("can't start new thread")
    fake = SimpleNamespace(**{name: getattr(threading, name) for name in (
        "Event", "Lock", "RLock", "Timer")}, Thread=NoThread)
    monkeypatch.setattr(sb, "threading", fake)
    if what == "switch":
        bridge.apply_provider_change("anthropic", new_key=KEY)
        assert events.of("event_note") == [
            ("Provider", "the provider switch failed on an internal error; try again", "error")]
        assert bridge.command_refusal("model") == ""
    else:
        bridge.save_service_setting("persist_server", True)
        assert events.of("setting_saved") == [
            ("persist_server", True, "it could not be sent; try again.")]
    assert _saves(boot.service) == []


@pytest.mark.parametrize("where", ["picker", "sub-agents"])
def test_an_unreadable_key_store_is_said(attached_app, monkeypatch, where):  # noqa: F811
    """Asked on the UI thread, where the exception ends the app. MUTATION: do not catch it -
    red."""
    from vaf.core.api_keys import ApiKeyUnavailable
    app, service = attached_app.app, attached_app.service
    said = _toasts(app)

    def unreadable(cls, provider):
        raise ApiKeyUnavailable("The stored API key could not be read.")
    monkeypatch.setattr(Config, "get_api_key", classmethod(unreadable))

    async def drive(pilot):
        from vaf.cli.tui_app.widgets import EventNote
        await pilot.pause()
        if where == "picker":
            app._model_chosen(("anthropic", "", False, None))
            assert await _settle(pilot, lambda: len(app.query(EventNote)) == 1)
            return
        app.push_screen(SettingsScreen())
        assert await _settle(pilot, lambda: isinstance(app.screen, SettingsScreen)
                             and app.screen._rows)
        app.screen._stack.append("subagent_provider")
        app.screen._rebuild()
        app.screen._activate([r[1] for r in app.screen._rows].index("anthropic"))
        assert said == ["The stored API key could not be read."]
    _run(app, drive)
    assert Config.get("provider") == "openai" and _saves(service) == []


def test_a_replaced_key_reloads(boot):  # noqa: F811
    """A new key of the provider in use changes no value, and its agents still have to read it.
    MUTATION: skip the frame when the provider is unchanged - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.apply_provider_change("openai", new_key=KEY)
    assert _until(lambda: _said(events, "from the next message on"))
    assert _saves(boot.service) == [{"provider": "openai"}]


@pytest.mark.parametrize("place", ["on screen", "left by clear"])
def test_no_switch_while_a_reply_runs(attached_app, place):  # noqa: F811
    """Refused at the command and again when a pick is applied, for a reply in the chat on
    screen and for one in a chat that was left. MUTATION: check only at the command; look only
    at the chat on screen - red."""
    app, bridge, service = attached_app.app, attached_app.bridge, attached_app.service
    toasts = []
    app.notify = lambda message, **k: toasts.append(message)

    async def drive(pilot):
        await pilot.pause()
        app.action_model()                                  # open while nothing runs
        assert await _settle(pilot, lambda: isinstance(app.screen, ModelScreen))
        assert bridge.submit_turn("a long question")
        if place != "on screen":
            bridge.new_session(cleared=True)
            assert await _settle(pilot, lambda: bridge.session.id != CHAT)
            where = "A reply is being written in "
        else:
            where = "A reply is being written; "
        await pilot.pause()
        app.screen.query_one("#model-list").index = app.screen._rows.index(
            ("provider", "anthropic"))
        await pilot.press("enter")
        assert await _settle(pilot, lambda: sum(where in n for n in _notes(app)) == 1)
        app.action_model()
        assert await _settle(pilot, lambda: sum(where in n for n in _notes(app)) == 2)
        assert not isinstance(app.screen, ModelScreen)
        assert all("; switch once it has ended (esc " in n for n in _notes(app) if where in n)
        bridge.save_service_setting("n_ctx", 65536)
        assert await _settle(pilot, lambda: toasts)
        assert toasts[0].startswith("Context Limit: " + where)
        assert "change it once it has ended" in toasts[0]
    _run(app, drive)
    assert Config.get("provider") == "openai" and Config.get("n_ctx") == 32768
    assert _saves(service) == []


def test_one_switch_at_a_time(boot, key_check):  # noqa: F811
    """MUTATION: drop the flag - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    go_on = threading.Event()
    key_check.during = lambda: go_on.wait(5)
    bridge.apply_provider_change("anthropic", new_key=KEY)
    try:
        assert _until(lambda: key_check.asked)      # said before it asks, from its own thread
        bridge.apply_provider_change("openai", "gpt-x")
        assert events.of("system_note") == [("Checking the API key ...",),
                                            ("A provider switch is still running.",)]
        assert bridge.command_refusal("model") == "A provider switch is still running."
    finally:
        go_on.set()
    assert _until(lambda: _said(events, "from the next message on"))
    assert _saves(boot.service) == [{"provider": "anthropic"}]
    assert _until(lambda: bridge.command_refusal("model") == "")


def test_a_switch_that_breaks_says_so_and_ends(boot, monkeypatch):  # noqa: F811
    """MUTATION: clear the flag only on success - red."""
    from vaf.core import provider_switch
    monkeypatch.setattr(provider_switch, "switch_provider",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("inside")))
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.apply_provider_change("anthropic")
    assert _until(lambda: events.of("event_note"))
    assert events.of("event_note") == [
        ("Provider", "the provider switch failed on an internal error; try again", "error")]
    assert _switched(bridge) and bridge.command_refusal("model") == ""


# ── the local model ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("model, answer", [("", None), (GGUF, "y"), (GGUF, "n")])
def test_local_asks_before_a_download(attached_app, missing, model, answer):  # noqa: F811
    """The picker's local row with the engine in use. MUTATION: write before the question; ask
    although nothing is missing - red."""
    app, service = attached_app.app, attached_app.service
    missing.name = model

    async def drive(pilot):
        await pilot.pause()
        app._model_chosen(("local", "", False, "llama"))
        if answer:
            assert await _settle(pilot, lambda: isinstance(app.screen, ConfirmScreen))
            assert app.screen._question == (
                f"{GGUF} is not on this machine. The VAF service downloads it now, several GB. "
                "Switch to the local model?")
            assert Config.get("provider") == "openai" and _saves(service) == []
            await press(pilot, answer)
        if answer == "n":
            assert await _settle(pilot, lambda: not isinstance(app.screen, ConfirmScreen))
            await pilot.pause(0.2)
            return
        assert await _settle(pilot, lambda: any(n.endswith(
            "The provider is set to local · llama.cpp. The VAF service uses it from the next "
            "message on. The local model may have to load first; that can take a few minutes.")
            for n in _notes(app)))
        assert not isinstance(app.screen, ConfirmScreen)
    _run(app, drive)
    switched = answer != "n"
    assert Config.get("provider") == ("local" if switched else "openai")
    assert _saves(service) == ([{"provider": "local"}] if switched else [])


def test_the_enter_of_the_pick_does_not_start_the_download(attached_app, missing):  # noqa: F811
    """The question opens a moment after the pick, which was made with Enter: a second one, or the
    held key, is not its answer. MUTATION: take the first key - red."""
    app, service = attached_app.app, attached_app.service
    missing.name = GGUF

    async def drive(pilot):
        await pilot.pause()
        app.action_model()
        assert await _settle(pilot, lambda: isinstance(app.screen, ModelScreen))
        await pilot.pause()
        app.screen.query_one("#model-list").index = app.screen._rows.index(("local", "llama"))
        await pilot.press("enter")
        assert await _settle(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        await pilot.press("enter", "enter")
        assert await _settle(pilot, lambda: app.screen._armed_at is not None)
        assert isinstance(app.screen, ConfirmScreen)
        assert Config.get("provider") == "openai" and _saves(service) == []
        await press(pilot, "n")
        assert await _settle(pilot, lambda: not isinstance(app.screen, ConfirmScreen))
    _run(app, drive)
    assert Config.get("provider") == "openai" and _saves(service) == []


def test_another_engine_stays_refused(attached_app, monkeypatch):  # noqa: F811
    """One sentence, and no toast or question of the engine switch. MUTATION: move the refusal
    below the engine switch - red."""
    app, bridge = attached_app.app, attached_app.bridge
    asked, toasts = [], _toasts(app)
    monkeypatch.setattr(type(bridge), "apply_provider_change", lambda self, *a, **k: asked.append(a))

    async def drive(pilot):
        await pilot.pause()
        app._model_chosen(("local", "", False, "vllm"))
        assert await _settle(pilot, lambda: any(sb.ENGINE_NOTE in n for n in _notes(app)))
        assert sum(sb.ENGINE_NOTE in n for n in _notes(app)) == 1
        assert not isinstance(app.screen, ConfirmScreen)
    _run(app, drive)
    assert asked == [] and toasts == [] and Config.get("provider") == "openai"
    assert Config.get("local_engine", "llama") != "vllm"


@pytest.mark.parametrize("after", [False, True])
def test_the_local_engine_from_settings_ends_as_in_process(attached_app, after):  # noqa: F811
    """From Settings, which covers the chat, a toast names the switch and the menu goes back;
    from the picker the chat says everything. MUTATION: return without the toast and `after` -
    red."""
    from vaf.cli.tui_app.screens import choose_local_engine
    app = attached_app.app
    said, back = _toasts(app), []

    async def drive(pilot):
        await pilot.pause()
        choose_local_engine(app, "llama", from_settings=after,
                            after=(lambda: back.append(1)) if after else None)
        assert await _settle(pilot, lambda: Config.get("provider") == "local")
    _run(app, drive)
    assert back == ([1] if after else [])
    assert said == (["local · llama.cpp - see the chat for progress"] if after else [])


def _progress(repo, pct=0.0):
    return {"type": "model_download_progress", "repo_id": repo, "progress_pct": pct,
            "bytes_done": 0, "bytes_total": 0, "speed_str": ""}


def _download_notes(bridge, events, frames):
    """The notes these frames draw, read to the last one."""
    for frame in [*frames, {"type": "gate_expired", "sessionId": bridge.session.id}]:
        bridge._socket.push(frame)
    assert _until(lambda: _said(events, sb.GATE_GONE_NOTE))
    return [n for (n,) in events.of("system_note") if "download" in n]


def test_a_download_is_named_twice(boot, missing):  # noqa: F811
    """One line at its start and one at its end, however many progress frames; one that did not
    finish stays awaited, since the service goes on with another model. MUTATION: draw every
    progress frame; forget the download when it failed - red."""
    missing.name = GGUF
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.apply_provider_change("local", ask=False)
    assert _until(lambda: _said(events, "from the next message on"))
    assert _download_notes(bridge, events, [
        _progress("owner/one"), _progress("owner/one", 40.0),
        {"type": "model_download_done", "success": False, "error": "no space left."},
        _progress("owner/two"), _progress("owner/two", 9.0),
        {"type": "model_download_done", "success": True, "models": [GGUF]},
        _progress("owner/three"), {"type": "model_download_done", "success": True}]) == [
        "The VAF service downloads owner/one. The browser shows the progress and can cancel it.",
        "The download of owner/one did not finish (no space left). A message tries it again; "
        "`model` switches back to an API.",
        "The VAF service downloads owner/two. The browser shows the progress and can cancel it.",
        "The local model is downloaded."]


@pytest.mark.parametrize("target", [None, "local", "anthropic"])
def test_foreign_downloads_stay_silent(boot, target):  # noqa: F811
    """No switch from here waits for this download: none was made, its model is there, or it
    went to an API. MUTATION: ignore the flag - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    if target:
        bridge.apply_provider_change(target)
        assert _until(lambda: _said(events, "from the next message on"))
    assert _download_notes(bridge, events, [
        _progress("owner/one"), {"type": "model_download_done", "success": True}]) == []


@pytest.mark.parametrize("answer", ["error", "none"])
def test_a_download_after_a_switch_the_service_did_not_confirm(  # noqa: F811
        boot, missing, monkeypatch, answer):
    """Refused, no download follows from it; unanswered, the service may still read `local` from
    the file and download the model, which is named. MUTATIONS: keep the awaited model after an
    error; drop it after no answer - red."""
    missing.name = GGUF
    if answer == "error":
        boot.service.save_error = "disk full"
    else:
        monkeypatch.setattr(sb, "SAVE_TIMEOUT_S", 0.05)
        boot.service.silent.add("save_config")
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.apply_provider_change("local", ask=False)
    assert _until(lambda: events.of("event_note")) and _switched(bridge)
    assert len(_download_notes(bridge, events, [_progress("owner/one")])) == (
        0 if answer == "error" else 1)


# ── the service's answer ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("what", ["error", "silence", "lost", "closed"])
def test_error_silence_and_lost_connection(boot, monkeypatch, what):  # noqa: F811
    """The choice is written; what the service made of it is said. MUTATION: take a missing
    answer for a success; leave the waiting request alone when the connection ends - red."""
    service = boot.service
    if what == "silence":
        monkeypatch.setattr(sb, "SAVE_TIMEOUT_S", 0.05)
    if what == "error":
        service.save_error = "Settings not saved: the file is read-only."
    else:
        service.silent.add("save_config")
    bridge, events = boot.run(CHAT)
    _start(bridge)
    if what == "closed":
        service.close()
        assert _until(lambda: bridge._closed)
        bridge.apply_provider_change("anthropic")
        assert events.of("system_note")[-1] == (sb.CLOSED_NOTE,)
        assert Config.get("provider") == "openai"
        return
    bridge.apply_provider_change("anthropic")
    if what == "lost":
        assert _until(lambda: _saves(service))
        service.close()
    assert _until(lambda: events.of("event_note"), 3)
    why = {"error": "did not take it over: Settings not saved: the file is read-only"}.get(
        what, "did not confirm it")
    assert events.of("event_note") == [("Provider", (
        f"The choice is saved, but the running VAF service {why}. `vaf restart` applies it."),
        "warning")]
    assert Config.get("provider") == "anthropic" and events.of("chrome_changed")


def test_a_late_answer_is_not_the_next_ones(boot, monkeypatch):  # noqa: F811
    """The first request's answer comes after its wait ran out and is an error; the second
    one's is a success. MUTATION: take an expired request off the list - red."""
    service = boot.service
    service.silent.add("save_config")
    bridge, events = boot.run(CHAT)
    _start(bridge)
    monkeypatch.setattr(sb, "SAVE_TIMEOUT_S", 0.05)
    bridge.apply_provider_change("anthropic")
    assert _until(lambda: len(events.of("event_note")) == 1) and _switched(bridge)
    monkeypatch.setattr(sb, "SAVE_TIMEOUT_S", 5)
    bridge.apply_provider_change("openai")
    assert _until(lambda: len(_saves(service)) == 2)
    service.push({"type": "config_saved", "status": "error", "error": "late"})
    service.push({"type": "config_saved", "status": "success"})
    assert _until(lambda: _said(events, "from the next message on"))
    assert len(events.of("event_note")) == 1


# ── the settings ────────────────────────────────────────────────────────────────────

# Key -> (new value, its toast, its row before and after).
_HELD = {
    "persist_server": (True, "Server Persistence: on", "off", "on"),
    "n_ctx": (65536, "Context Limit: 65536 (for the local engine)", "32768 (minimum / balanced)",
              "65536 (large)"),
    "speech_language": ("de-DE", "Input Language: de-DE", "▍English (US)", "▍German (DE)"),
}


def _row(app, key):
    """What the open Settings screen shows of this key."""
    screen = app.screen
    if key == "speech_language":
        return next(t for t in (str(s.render()) for s in screen._row_statics) if "▍" in t)
    at = next(i for i, r in enumerate(screen._rows) if r[1] == key)
    return str(screen._row_statics[at].render())


async def _change(pilot, app, key, value):
    """Change one row of Settings the way a key press does."""
    app.push_screen(SettingsScreen())
    assert await _settle(pilot, lambda: isinstance(app.screen, SettingsScreen)
                         and app.screen._rows)
    if key in SettingsScreen.TOGGLES:
        if ("toggle", key, "") not in app.screen._rows:
            app.screen._stack.append("voice")
            app.screen._rebuild()
        app.screen._activate(app.screen._rows.index(("toggle", key, "")))
    else:
        app.screen._stack.append(f"choice:{key}")
        app.screen._rebuild()
        app.screen._activate([r[1] for r in app.screen._rows].index((key, value)))
    await pilot.pause()


def _toasts(app):
    said = []
    app.notify = lambda message, **k: said.append(message)
    return said


def test_every_held_key_is_covered():
    assert set(_HELD) == set(SERVICE_HELD_KEYS)


@pytest.mark.parametrize("key", sorted(_HELD))
def test_held_settings_are_written_by_the_service(attached_app, key):  # noqa: F811
    """Nothing is stored or said before the service answered; then the toast and the open row
    show it. MUTATION: call `Config.set` first; drop a key from the tuple - red."""
    app, service = attached_app.app, attached_app.service
    value, toast, old, new = _HELD[key]
    before = Config.get(key)
    said = _toasts(app)
    service.hold = True

    async def drive(pilot):
        await pilot.pause()
        await _change(pilot, app, key, value)
        assert await _settle(pilot, lambda: _saves(service))
        assert _saves(service) == [{key: value}]
        assert Config.get(key) == before and said == []
        if key == "speech_language":
            app.screen._stack.append(f"choice:{key}")
            app.screen._rebuild()
        assert _row(app, key).endswith(old)
        while service.serve():
            pass
        assert await _settle(pilot, lambda: _row(app, key).endswith(new))
        assert Config.get(key) == value and said == [toast]
    _run(app, drive)


def test_the_context_limit_restarts_the_local_engine(attached_app):  # noqa: F811
    app = attached_app.app
    Config.set("provider", "local")
    said = _toasts(app)

    async def drive(pilot):
        await pilot.pause()
        await _change(pilot, app, "n_ctx", 65536)
        assert await _settle(pilot, lambda: said)
    _run(app, drive)
    assert said == ["Context Limit: 65536 (the VAF service restarts the local engine with it)"]


@pytest.mark.parametrize("key, value", [("ux_auto_open_links", None), ("ux_voice_review", None),
                                        ("speech_tts_engine", "docker"),
                                        ("ux_auto_open_max_tabs", 8)])
def test_other_rows_write_directly(attached_app, key, value):  # noqa: F811
    """MUTATION: hand every row to the service - red."""
    app, service = attached_app.app, attached_app.service
    before = bool(Config.get(key))
    said = _toasts(app)

    async def drive(pilot):
        await pilot.pause()
        await _change(pilot, app, key, value)
        assert Config.get(key) == ((not before) if value is None else value)
        assert len(said) == 1
    _run(app, drive)
    assert _saves(service) == []


@pytest.mark.parametrize("key", sorted(_HELD))
def test_in_process_the_terminal_writes_every_setting(monkeypatch, key):
    """Nothing changes without a service: the value is written at the key press, and the agent
    of this process takes a new server persistence. MUTATION: ask no `attached` in
    `_service_writes` - red."""
    value, toast, *_ = _HELD[key]
    said = []
    bridge = SimpleNamespace(agent=SimpleNamespace(config={}))
    screen = SettingsScreen()
    monkeypatch.setattr(SettingsScreen, "app", SimpleNamespace(
        _bridge=bridge, notify=lambda message, **k: said.append(message),
        post_message=lambda _m: None))
    monkeypatch.setattr(SettingsScreen, "_rebuild", lambda self: None)
    monkeypatch.setattr(SettingsScreen, "_refresh_labels", lambda self: None)
    if key == "persist_server":
        screen._rows = [("toggle", key, "")]
        screen._activate(0)
        assert bridge.agent.config == {key: value}
    else:
        screen._stack = ["main", f"choice:{key}"]
        screen._write_choice(key, value)
        assert bridge.agent.config == {}
    assert Config.get(key) == value
    assert said == ["Context Limit: 65536 (applies at the next start)" if key == "n_ctx" else toast]


@pytest.mark.parametrize("what, sentence", [
    ("drop", "the VAF service did not take it over."),
    ("error", "the VAF service did not take it over: disk full."),
    ("silence", "the VAF service did not confirm it."),
    ("closed", sb.CLOSED_NOTE)])
def test_a_silent_drop_is_said(attached_app, monkeypatch, what, sentence):  # noqa: F811
    """`success` is what an account hears whose key was dropped, so the file decides; and every
    other failure is a toast too, over an unchanged row. MUTATION: trust `success` - red."""
    app, bridge, service = attached_app.app, attached_app.bridge, attached_app.service
    said = _toasts(app)
    service.save_drops = what == "drop"
    service.save_error = "disk full" if what == "error" else ""
    if what == "silence":
        monkeypatch.setattr(sb, "SAVE_TIMEOUT_S", 0.05)
        service.silent.add("save_config")

    async def drive(pilot):
        await pilot.pause()
        if what == "closed":
            service.close()
            assert await _settle(pilot, lambda: bridge._closed)
        await _change(pilot, app, "persist_server", True)
        assert await _settle(pilot, lambda: said)
    _run(app, drive)
    assert said == ["Server Persistence: " + sentence]
    assert Config.get("persist_server") is False
