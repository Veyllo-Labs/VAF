# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`provider_switch.switch_provider`: the one provider switch of the terminal routes.

The terminal app (through `AgentBridge.apply_provider_change`), `vaf settings` and `vaf
models config provider` each wrote `provider` by hand, with three different key checks
and three ideas of applying it. These pin the shared order: name, profile, key, write
under one lock hold, one forced reload. Lane models are reset by `Config.save`, never by
the switch itself.

MUTATIONS, each turns the named test red:
- drop `force=True` -> test_writes_two_keys_then_one_forced_reload;
- write outside `Config._locked()` -> test_written_under_one_lock_hold;
- add a `Config.set("subagent_model", "")` -> test_no_lane_key_is_written_by_the_switch;
- remove each refusal guard -> test_refusals_write_nothing[...];
- call `verify` without a typed key -> test_no_verify_without_typed_key;
- refuse (or stay silent) for a verdict that says nothing against the key ->
  test_a_check_that_settles_nothing_switches_and_says_so;
- write before `before_write` was asked, or do not ask it -> test_before_write_has_the_last_word;
- store the typed key before the check, or a rejected one -> test_a_rejected_key_changes_nothing,
  test_a_check_that_never_ends_leaves_the_stored_key;
- store only a key that verified -> test_every_other_verdict_stores_the_key;
- put the stored key back after a rejection -> test_two_switches_at_once_keep_the_good_key;
- hand `verify` no key -> test_the_check_is_given_the_typed_key;
- put the key into the `key_unverified` text -> test_key_never_in_text;
- a direct `Config.set("provider", ...)` in vaf/cli -> test_cli_writes_provider_only_through_the_switch;
- the settings menu writing by hand -> test_settings_menu_switches_through_core.
"""
import ast
import contextlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import vaf.core.agent as agent_mod
from vaf.core import provider_switch
from vaf.core.config import Config

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def stored(tmp_path, monkeypatch):
    """A synthetic config file Config reads and writes; records the reloads."""
    from vaf.core import migrations

    path = tmp_path / "config.json"
    monkeypatch.setattr(Config, "CONFIG_FILE", path)
    monkeypatch.setattr(Config, "APP_DIR", tmp_path)
    monkeypatch.setattr(Config, "_filelock", None)
    reloads = []
    monkeypatch.setattr(agent_mod, "reload_all_api_backends",
                        lambda **kw: reloads.append(kw) or 1)

    def write(cfg: dict):
        path.write_text(json.dumps({"config_format_version": migrations.CONFIG_FORMAT_VERSION,
                                    **cfg}), encoding="utf-8")

    def raw() -> dict:
        return json.loads(path.read_text(encoding="utf-8"))

    write({"provider": "local"})
    return SimpleNamespace(write=write, raw=raw, reloads=reloads)


@pytest.fixture
def keys(monkeypatch):
    """The key store as a dict: nothing reaches the encrypted store of this machine."""
    store = {}
    monkeypatch.setattr(Config, "get_api_key", classmethod(lambda cls, p: store.get(p, "")))
    monkeypatch.setattr(Config, "set_api_key",
                        classmethod(lambda cls, p, k: store.__setitem__(p, k)))
    return store


def _recording_set(monkeypatch):
    written = []
    real = Config.set.__func__

    def _set(cls, key, value):
        written.append(key)
        return real(cls, key, value)
    monkeypatch.setattr(Config, "set", classmethod(_set))
    return written


# ── AC3: the write and the reload ─────────────────────────────────────────────────

def test_writes_two_keys_then_one_forced_reload(stored, keys, monkeypatch):
    keys["anthropic"] = "sk-stored-key-value"
    written = _recording_set(monkeypatch)
    result = provider_switch.switch_provider("anthropic", "claude-sonnet-4-6")
    assert (result.status, result.code, result.changed) == ("done", "switched", 1)
    assert written == ["provider", "api_model_anthropic"]
    assert stored.raw()["provider"] == "anthropic"
    assert stored.raw()["api_model_anthropic"] == "claude-sonnet-4-6"
    assert stored.reloads == [{"force": True}], "force=True catches a moved key or model"


def test_no_live_agent_moved_is_stored(stored, keys, monkeypatch):
    keys["anthropic"] = "sk-stored-key-value"
    monkeypatch.setattr(agent_mod, "reload_all_api_backends", lambda **kw: 0)
    result = provider_switch.switch_provider("anthropic")
    assert (result.status, result.code, result.changed) == ("done", "stored", 0)


def test_written_under_one_lock_hold(stored, keys, monkeypatch):
    """Another process must not move the config between the reset read and the writes."""
    keys["anthropic"] = "sk-stored-key-value"
    state = {"depth": 0, "holds": 0, "in": []}

    @contextlib.contextmanager
    def _fake_lock():
        if state["depth"] == 0:
            state["holds"] += 1
        state["depth"] += 1
        try:
            yield
        finally:
            state["depth"] -= 1

    real_write = Config._write_config_file.__func__

    def _write(cls, data):
        state["in"].append(state["holds"] if state["depth"] else 0)
        return real_write(cls, data)

    monkeypatch.setattr(Config, "_locked", classmethod(lambda cls: _fake_lock()))
    monkeypatch.setattr(Config, "_write_config_file", classmethod(_write))
    start = state["holds"]
    provider_switch.switch_provider("anthropic", "claude-sonnet-4-6")
    assert len(state["in"]) == 2, state
    assert state["in"][0] and state["in"][0] == state["in"][1] == start + 1, \
        "the two writes were not made under one hold of the lock"


def test_no_lane_key_is_written_by_the_switch(stored, keys, monkeypatch):
    """The reset is Config.save's; the switch only reports it."""
    keys["deepseek"] = "sk-stored-key-value"
    # Fitting the old provider, so the load does not repair them first.
    stored.write({"provider": "veyllo", "subagent_model": "veyllo-chat",
                  "browser_agent_model": "veyllo-chat"})
    written = _recording_set(monkeypatch)
    result = provider_switch.switch_provider("deepseek", "deepseek-v4-pro")
    assert written == ["provider", "api_model_deepseek"]
    assert set(result.resets) == {"subagent_model", "browser_agent_model"}
    assert result.resets["subagent_model"] == ("veyllo-chat", "deepseek")
    raw = stored.raw()
    assert raw["subagent_model"] == "" and raw["browser_agent_model"] == "", \
        "Config.save resets them on the switch's write"


def test_local_ignores_a_model(stored, keys, monkeypatch):
    stored.write({"provider": "anthropic"})
    written = _recording_set(monkeypatch)
    result = provider_switch.switch_provider("LOCAL ", "some-model")
    assert (result.status, result.provider, result.model) == ("done", "local", "")
    assert written == ["provider"]


# ── AC4: the refusals ─────────────────────────────────────────────────────────────

def _unreadable(cls, provider):
    from vaf.core.api_keys import ApiKeyUnavailable
    raise ApiKeyUnavailable(f"The stored API key for '{provider}' could not be read (test).")


@pytest.mark.parametrize("cause, provider, code", [
    ("unknown", "acme", "unknown_provider"),
    ("profile", "local", "profile_api"),
    ("no_key", "anthropic", "no_key"),
    ("unreadable", "anthropic", "key_unavailable"),
])
def test_refusals_write_nothing(stored, keys, monkeypatch, cause, provider, code):
    stored.write({"provider": "openai"})
    if cause == "profile":
        stored.write({"provider": "openai", "inference_profile": "api"})
    if cause == "unreadable":
        monkeypatch.setattr(Config, "get_api_key", classmethod(_unreadable))
    before = stored.raw()
    result = provider_switch.switch_provider(provider, "m")
    assert (result.status, result.code) == ("refused", code)
    assert stored.raw() == before, "a refused switch wrote the config"
    assert stored.reloads == []
    if cause == "profile":
        assert 'profile "api"' in result.text
    if cause == "unknown":
        assert "acme" in result.text and "anthropic" in result.text


@pytest.mark.parametrize("current", ["anthropic", "local"])
@pytest.mark.parametrize("verdict", [False, "rejected"])
@pytest.mark.parametrize("before", [{"anthropic": "sk-stored-key-value"}, {}],
                         ids=["a key was stored", "none was"])
def test_a_rejected_key_changes_nothing(stored, monkeypatch, before, verdict, current):
    """Neither the key stored before nor the provider, nor a write that is taken back: the
    running agents read the store at any time."""
    stored.write({"provider": current})
    writes = []
    monkeypatch.setattr(Config, "get_api_key", classmethod(lambda cls, p: before.get(p, "")))
    monkeypatch.setattr(Config, "set_api_key", classmethod(lambda cls, p, k: writes.append(p)))
    result = provider_switch.switch_provider("anthropic", new_key="sk-typed-key-value",
                                             verify=lambda p, m, k: verdict)
    assert (result.status, result.code) == ("refused", "key_unverified")
    assert writes == [], "a rejected key reached the store"
    assert stored.raw()["provider"] == current and stored.reloads == []
    assert result.text.replace("Anthropic (Claude)", "Anthropic") == (
        "Anthropic did not accept this API key, so it was not saved. "
        + ("The key you had before is still in use. " if before else "")
        + "The provider was not changed. Check the key and try again.")


@pytest.mark.parametrize("verdict", ["ok", True, "unreachable", "rate_limited", "failed",
                                     "no_credit", "unknown_model", "forbidden", "no_backend"])
def test_every_other_verdict_stores_the_key(stored, keys, verdict):
    """It says nothing against the key, so nobody types it twice."""
    keys["anthropic"] = "sk-stored-key-value"
    during = []
    provider_switch.switch_provider("anthropic", new_key="sk-typed-key-value",
                                    verify=lambda p, m, k: during.append(dict(keys)) or verdict)
    assert during == [{"anthropic": "sk-stored-key-value"}], "stored before the check answered"
    assert keys == {"anthropic": "sk-typed-key-value"}


def test_the_check_is_given_the_typed_key(stored, keys):
    keys["anthropic"] = "sk-stored-key-value"
    seen = []
    provider_switch.switch_provider("anthropic", new_key=" sk-typed-key-value ",
                                    verify=lambda p, m, k: seen.append((p, k)) or "ok")
    assert seen == [("anthropic", "sk-typed-key-value")]


@pytest.mark.parametrize("end", [KeyboardInterrupt, SystemExit, RuntimeError])
def test_a_check_that_never_ends_leaves_the_stored_key(stored, keys, end):
    """The terminal is closed, or something breaks, while the provider is asked."""
    stored.write({"provider": "anthropic"})
    keys["anthropic"] = "sk-stored-key-value"

    def verify(provider, model, key):
        raise end()
    with pytest.raises(end):
        provider_switch.switch_provider("anthropic", new_key="sk-typed-key-value", verify=verify)
    assert keys == {"anthropic": "sk-stored-key-value"}
    assert stored.raw()["provider"] == "anthropic" and stored.reloads == []


def test_two_switches_at_once_keep_the_good_key(stored, keys):
    """A second terminal stores a good key while the first one's check still runs, and the first
    one's key is then rejected."""
    keys["anthropic"] = "sk-stored-key-value"

    def slow(provider, model, key):
        other = provider_switch.switch_provider("anthropic", new_key="sk-good-key-value",
                                                verify=lambda p, m, k: "ok")
        assert other.status == "done"
        return "rejected"
    result = provider_switch.switch_provider("anthropic", new_key="sk-typed-key-value",
                                             verify=slow)
    assert result.code == "key_unverified"
    assert keys == {"anthropic": "sk-good-key-value"}
    assert stored.raw()["provider"] == "anthropic"


@pytest.mark.parametrize("verdict, note", [
    ("ok", ""), (True, ""),
    ("unreachable", "The API key could not be checked: Anthropic could not be reached."),
    ("rate_limited", "The API key could not be checked: Anthropic takes no more requests right "
                     "now."),
    ("failed", "The API key could not be checked: the test request to Anthropic ended in an "
               "error."),
    ("no_credit", "Anthropic says that the account has no credit left. Messages fail until you "
                  "add some."),
    ("unknown_model", "Anthropic does not offer the model old-model for this key. Choose another "
                      "model."),
])
def test_a_check_that_settles_nothing_switches_and_says_so(stored, keys, verdict, note):
    stored.write({"provider": "local", "api_model_anthropic": "old-model"})
    result = provider_switch.switch_provider("anthropic", new_key="sk-typed-key-value",
                                             verify=lambda p, m, k: verdict)
    assert result.status == "done" and stored.raw()["provider"] == "anthropic"
    assert result.note.replace("Anthropic (Claude)", "Anthropic") == note


@pytest.mark.parametrize("picked, configured, asked", [
    ("new-model", "old-model", "new-model"), ("", "old-model", "old-model"),
    ("", "", Config.get_default_model("anthropic"))])
def test_the_check_and_the_note_are_about_the_model_the_switch_leads_to(
        stored, keys, picked, configured, asked):
    """Also when somebody else saves another model during the check. MUTATIONS: check the
    configured model although another was picked; read the model for the note again - red."""
    stored.write({"provider": "local", "api_model_anthropic": configured})
    seen = []

    def verify(provider, model, key):
        seen.append(model)
        Config.set("api_model_anthropic", "saved-meanwhile")
        return "unknown_model"
    result = provider_switch.switch_provider("anthropic", picked, new_key="sk-typed-key-value",
                                             verify=verify)
    assert seen == [asked] and f"the model {asked} for" in result.note


def test_a_refusal_that_is_not_about_the_key_does_not_blame_it(stored, keys):
    """MUTATION: one sentence for both - red."""
    result = provider_switch.switch_provider("openai", new_key="sk-typed-key-value",
                                             verify=lambda p, m, k: "forbidden")
    assert (result.code, stored.raw()["provider"]) == ("key_unverified", "local")
    assert result.text == (
        "The API key for OpenAI was saved, but OpenAI refused the request with it, so the "
        "provider was not changed. The reason it gave stands above.")


def test_a_key_that_could_not_be_checked_is_not_blamed(stored, keys):
    """No client could be made, so nobody was asked. MUTATION: count it as a rejection; switch all
    the same - red."""
    result = provider_switch.switch_provider("openai", new_key="sk-typed-key-value",
                                             verify=lambda p, m, k: "no_backend")
    assert (result.code, stored.raw()["provider"]) == ("key_unverified", "local")
    assert keys == {"openai": "sk-typed-key-value"} and stored.reloads == []
    assert result.text == (
        "The API key for OpenAI was saved but not checked: VAF could not make a request, for "
        "example because of a proxy address it cannot use. The provider was not changed.")


@pytest.mark.parametrize("verdict", ["ok", "rejected"])
def test_a_key_store_that_cannot_be_read_takes_a_typed_key(stored, monkeypatch, verdict):
    """Typing the key again is what the refusal of an unreadable store asks for. MUTATION: refuse
    before the typed key was looked at; say that the old key is in use - red."""
    writes = []
    monkeypatch.setattr(Config, "get_api_key", classmethod(_unreadable))
    monkeypatch.setattr(Config, "set_api_key", classmethod(lambda cls, p, k: writes.append(p)))
    result = provider_switch.switch_provider("anthropic", new_key="sk-typed-key-value",
                                             verify=lambda p, m, k: verdict)
    assert (result.status, writes) == (("done", ["anthropic"]) if verdict == "ok"
                                       else ("refused", []))
    assert "still in use" not in result.text


@pytest.mark.parametrize("typed", ["", "sk-typed-key-value"])
def test_before_write_has_the_last_word(stored, keys, typed):
    """Asked after the key check, with nothing written yet."""
    keys["anthropic"] = "sk-stored-key-value"
    order = []
    result = provider_switch.switch_provider(
        "anthropic", new_key=typed, verify=lambda p, m, k: order.append("check") or "ok",
        before_write=lambda: order.append(stored.raw()["provider"]) or "Not now.")
    assert (result.status, result.code) == ("refused", "busy")
    assert order == (["check"] if typed else []) + ["local"]
    assert result.text == "Not now." + (" The API key is saved." if typed else "")
    assert stored.raw()["provider"] == "local" and stored.reloads == []


def test_no_verify_without_typed_key(stored, keys):
    keys["anthropic"] = "sk-stored-key-value"
    asked = []
    result = provider_switch.switch_provider("anthropic", verify=asked.append)
    assert result.status == "done" and asked == [], "a stored key was re-tested"


def test_verify_none_skips(stored, keys):
    result = provider_switch.switch_provider("anthropic", new_key="sk-typed-key-value",
                                             verify=None)
    assert result.status == "done" and stored.raw()["provider"] == "anthropic"


def test_key_never_in_text(stored, keys):
    secret = "sk-typed-key-value-1234"
    for verifies in (False, True):
        result = provider_switch.switch_provider("anthropic", new_key=secret,
                                                 verify=lambda p, m, k, v=verifies: v)
        assert secret not in result.text and secret not in repr(result)


# ── AC11: no other provider writer under vaf/cli ──────────────────────────────────

# Deliberate: `vaf setup` writes the key, provider and vision_provider exactly as the web
# wizard does, before any agent exists (named in vaf/core/provider_switch.py).
_ALLOWED = {"vaf/cli/cmd/setup.py"}


def _provider_writes(tree: ast.AST) -> list:
    """Lines of `Config.set("provider", ...)` / `Config.set("api_model_...")` /
    `Config.set(f"api_model_...")`."""
    found = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "set" and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "Config" and node.args):
            continue
        first = node.args[0]
        text = ""
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            text = first.value
        elif isinstance(first, ast.JoinedStr) and first.values and isinstance(
                first.values[0], ast.Constant):
            text = str(first.values[0].value)
        if text == "provider" or text.startswith("api_model_"):
            found.append(node.lineno)
    return found


def test_cli_writes_provider_only_through_the_switch():
    offenders = []
    for path in sorted((ROOT / "vaf" / "cli").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel in _ALLOWED:
            continue
        lines = _provider_writes(ast.parse(path.read_text(encoding="utf-8")))
        offenders += [f"{rel}:{n}" for n in lines]
    assert offenders == [], f"write the provider through provider_switch: {offenders}"
    # The scan finds what it looks for: the allowed file still holds one.
    assert _provider_writes(ast.parse((ROOT / "vaf/cli/cmd/setup.py").read_text(
        encoding="utf-8")))


def test_settings_menu_switches_through_core(monkeypatch):
    """`vaf settings` > AI Provider, every branch that moves the provider or its model."""
    from vaf.cli.cmd import settings

    calls = []
    monkeypatch.setattr(provider_switch, "switch_provider",
                        lambda p, m="", *, new_key="", verify=None: calls.append(
                            (p, m, new_key)) or provider_switch.ProviderSwitch(
                                "done", "stored", "ok", p, m))
    monkeypatch.setattr(settings.UI, "clear", lambda: None)
    monkeypatch.setattr(settings.UI, "panel", lambda *a, **k: None)
    monkeypatch.setattr(settings.UI.console, "input", lambda *a, **k: "")
    monkeypatch.setattr(Config, "get", classmethod(lambda cls, k, d=None: {
        "provider": "anthropic", "auto_start_local_server": True}.get(k, d)))
    monkeypatch.setattr(Config, "set", classmethod(lambda cls, k, v: None))
    monkeypatch.setattr(Config, "get_api_key", classmethod(lambda cls, p: ""))
    monkeypatch.setattr(settings, "_select_api_model", lambda p: None)
    answers = []
    monkeypatch.setattr(settings.inquirer, "prompt", lambda q: answers.pop(0))
    import getpass
    monkeypatch.setattr(getpass, "getpass", lambda *a: "sk-typed-key-value")

    answers[:] = [{"provider": "local"}, None]
    settings.api_provider_menu()
    answers[:] = [{"provider": "openai"}]
    settings.api_provider_menu()
    assert calls == [("local", "", ""), ("openai", "", "sk-typed-key-value")]

    from vaf.core.api_backend import APIBackendManager
    monkeypatch.setattr(APIBackendManager, "get_available_models",
                        staticmethod(lambda p: ["claude-a", "claude-b"]))
    answers[:] = [{"model": "claude-b"}]
    settings.select_api_model_menu()
    assert calls[-1] == ("anthropic", "claude-b", "")


@pytest.mark.parametrize("note", ["", "The key could not be checked."])
def test_settings_menu_says_verified_only_when_it_was(monkeypatch, note):
    """MUTATION: print "API key verified!" for every switch; drop the note - red."""
    from vaf.cli.cmd import settings
    said = []
    monkeypatch.setattr(provider_switch, "switch_provider",
                        lambda p, m="", *, new_key="": provider_switch.ProviderSwitch(
                            "done", "stored", "ok", p, m, note=note))
    for name in ("clear", "panel", "event", "print"):
        monkeypatch.setattr(settings.UI, name, lambda *a, **k: None)
    monkeypatch.setattr(settings.UI, "success", lambda text: said.append(text))
    monkeypatch.setattr(settings.UI, "warning", lambda text: said.append(text))
    monkeypatch.setattr(settings.UI.console, "input", lambda *a, **k: "")
    monkeypatch.setattr(Config, "get_api_key", classmethod(lambda cls, p: ""))
    monkeypatch.setattr(settings, "_select_api_model", lambda p: None)
    monkeypatch.setattr(settings.inquirer, "prompt", lambda q: {"provider": "openai"})
    import getpass
    monkeypatch.setattr(getpass, "getpass", lambda *a: "sk-typed-key-value")
    settings.api_provider_menu()
    assert said == ([note, "✓ Provider set to: OPENAI"] if note else
                    ["✓ API key verified! Provider set to: OPENAI"])


def test_refusal_texts_say_what_to_do(stored, keys):
    """MUTATION: drop the next step from either text - red."""
    assert "vaf settings" in provider_switch.switch_provider("anthropic").text
    text = provider_switch.switch_provider("anthropic", new_key="sk-typed-key-value",
                                           verify=lambda p, m, k: False).text
    assert text.endswith("Check the key and try again.")
