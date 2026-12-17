# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What the user is told when the LOCAL STT engine cannot run.

faster-whisper ships with no installer, so this branch is reached by people
who picked it in Settings - and the message they got named the package as
"not installed" for every ImportError, including an installed package whose
native dependency fails to load. These tests pin the honest diagnosis:
the real reason travels, and unrelated imports cannot fake it.
"""
import re
import sys
from pathlib import Path

import pytest

import vaf.core.speech_client as speech_client
import vaf.harness.web_server as web_server

_REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _no_cached_model(monkeypatch):
    """The loader is a singleton; a model cached by another test would skip
    the import entirely and make every assertion below vacuous."""
    monkeypatch.setattr(speech_client, "_whisper_model", None)


def test_the_real_import_failure_is_reported_not_a_guess(monkeypatch):
    """An arch mismatch in a native dependency (the frequent macOS case) says
    something different from an absent package, and the user needs to see it."""
    import importlib

    real = importlib.import_module

    def _fail(name, *a, **kw):
        if name == "faster_whisper":
            raise ImportError("dlopen(libctranslate2.dylib): incompatible architecture")
        return real(name, *a, **kw)

    monkeypatch.setattr(importlib, "import_module", _fail)
    with pytest.raises(ImportError) as excinfo:
        speech_client.get_whisper_model()
    assert "incompatible architecture" in str(excinfo.value)
    assert 'pip install "vaf[speech]"' in str(excinfo.value), \
        "the message must name an install command that actually exists"


def test_a_missing_psutil_is_not_blamed_on_faster_whisper(monkeypatch):
    """The memory bookkeeping used to sit in the same try as the import, so a
    missing psutil was reported as a missing faster-whisper. Diagnostics must
    never decide whether transcription works."""
    import builtins

    real_import = builtins.__import__

    def _no_psutil(name, *a, **kw):
        if name == "psutil":
            raise ImportError("No module named 'psutil'")
        return real_import(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", _no_psutil)
    assert speech_client._rss_mb() == 0.0


def test_the_websocket_error_names_the_setting_and_the_reason():
    """Wiring pin: the loader can only be honest if the handler passes the
    reason on instead of printing its own verdict."""
    import inspect

    src = inspect.getsource(web_server.websocket_endpoint)
    assert "{import_error}" in src, "the real import failure is swallowed again"
    assert "Settings > Voice" in src, "the message no longer names the setting"
    assert "faster-whisper not installed." not in src, \
        "the blanket 'not installed' verdict is back"


def test_unloading_says_whether_a_model_was_there(monkeypatch):
    """`unload_whisper_model` is True only when a model was loaded and is gone now: the
    emergency cleanup words its log line from that answer.
    MUTATION: make unload_whisper_model return None, or True without a model - red."""
    assert speech_client.unload_whisper_model() is False
    monkeypatch.setattr(speech_client, "_whisper_model", object())
    assert speech_client.unload_whisper_model() is True
    assert speech_client._whisper_model is None
    assert speech_client.unload_whisper_model() is False


def _fake_faster_whisper(monkeypatch, model):
    """faster_whisper as a module whose WhisperModel builds ``model``, nothing downloaded."""
    import importlib
    from types import SimpleNamespace

    real = importlib.import_module
    fake = SimpleNamespace(WhisperModel=lambda *a, **kw: model)
    monkeypatch.setattr(importlib, "import_module",
                        lambda name, *a, **kw: fake if name == "faster_whisper"
                        else real(name, *a, **kw))


def test_the_model_lines_reach_the_startup_trace(monkeypatch):
    """The load, its memory figures and the unload are written to the startup trace, where
    they were read when the web server held the model, not to a logger nobody prints.
    MUTATION: log the three lines through the module logger only - red."""
    import vaf.startup_logger as startup_logger
    traced = []
    monkeypatch.setattr(startup_logger, "log", lambda component, msg: traced.append(msg))
    _fake_faster_whisper(monkeypatch, object())
    speech_client.get_whisper_model()
    assert speech_client.unload_whisper_model() is True
    assert [m.split(" - ")[0].split(" (")[0] for m in traced] == [
        "Loading WhisperModel", "WhisperModel", "WhisperModel unloaded"], traced
    assert "Memory before:" in traced[0] and "Memory after:" in traced[1]


def test_a_cleanup_after_the_load_does_not_take_the_callers_model(monkeypatch):
    """An emergency cleanup that clears the model the moment the loading call lets go of
    the lock leaves that call holding the model it loaded, never None: its transcription
    would raise AttributeError on None.
    MUTATION: return the global (a second read) instead of the held reference - red."""
    loaded = object()
    _fake_faster_whisper(monkeypatch, loaded)

    class _CleanupOnRelease:
        """The model lock, with an emergency cleanup that runs right after its release."""

        def __init__(self):
            import threading
            self._lock = threading.Lock()

        def __enter__(self):
            self._lock.acquire()

        def __exit__(self, *exc):
            self._lock.release()
            monkeypatch.setattr(speech_client, "_whisper_model", None)
            return False

    monkeypatch.setattr(speech_client, "_whisper_model_lock", _CleanupOnRelease())
    assert speech_client.get_whisper_model() is loaded


@pytest.mark.parametrize("unloaded, line", [(True, "  - Unloaded Whisper model"),
                                            (False, "  - Whisper model not loaded (skipped)")])
def test_the_emergency_cleanup_frees_the_model_through_the_speech_client(monkeypatch, unloaded,
                                                                          line):
    """The memory profiler's emergency cleanup asks the speech client, which holds the model,
    and logs what that answered. MUTATION: import the unload from web_server again, or log
    "Unloaded" without asking - red."""
    from types import SimpleNamespace

    from vaf.core import memory_profiler
    from vaf.core import speech as speech_mod
    calls, logged = [], []
    monkeypatch.setattr(speech_client, "unload_whisper_model",
                        lambda: calls.append("unload") or unloaded)
    monkeypatch.setattr(speech_mod, "get_speech_manager", lambda: None)
    # The embedding cache is the cleanup's first step; its service is not this test's.
    monkeypatch.setitem(sys.modules, "vaf.memory.embeddings",
                        SimpleNamespace(get_embedding_service=lambda: None))
    profiler = memory_profiler.MemoryProfiler.__new__(memory_profiler.MemoryProfiler)
    monkeypatch.setattr(profiler, "_log", logged.append, raising=False)
    monkeypatch.setattr(profiler, "_get_memory_mb", lambda: 0.0, raising=False)
    profiler._emergency_cleanup()
    assert calls == ["unload"]
    assert line in logged, logged


def test_the_web_server_keeps_no_copy_of_the_model():
    """The model lives in the speech client alone: no second singleton, no re-export.
    MUTATION: re-export get_whisper_model from web_server - red."""
    for name in ("get_whisper_model", "unload_whisper_model", "_whisper_model",
                 "_transcribe_local", "_rss_mb"):
        assert not hasattr(web_server, name), name


def test_choosing_a_cloud_provider_leaves_no_local_engine_behind():
    """Registry copy: the engine key is written in the browser, so the guard
    lives here. A cloud pick on top of an earlier local pick used to keep
    speech_stt_engine='local', which decided the lane again the day the key
    stopped resolving."""
    src = (_REPO / "web" / "components" / "SettingsModal.tsx").read_text(encoding="utf-8")
    block = re.search(
        r"handleChange\('speech_stt_provider', v\);(.{0,2000}?)handleChange\('speech_stt_api_model'",
        src, re.S)
    assert block, "the cloud STT provider branch moved - re-point this guard"
    assert "handleChange('speech_stt_engine', 'docker')" in block.group(1), \
        "picking a cloud STT provider leaves a contradictory engine behind"


def test_the_local_option_says_it_needs_a_separate_install():
    """No installer ships faster-whisper. An option labelled just "Local" reads
    like something that is already there."""
    for locale in ("en", "de"):
        data = (_REPO / "web" / "messages" / f"{locale}.json").read_text(encoding="utf-8")
        label = re.search(r'"localStt":\s*"([^"]*)"', data)
        assert label, f"localStt label missing from {locale}.json"
        assert "faster-whisper" in label.group(1), \
            f"{locale}: the local STT option hides that it is a separate install"


def test_the_speech_extra_actually_ships_the_local_engine():
    """The Settings option pointed at a package no install command delivered.
    The message now names `pip install "vaf[speech]"`, so the extra has to
    contain it - and the license table has to know about it."""
    # pyproject.toml is the packaging SSOT; text check as the Python 3.10
    # fallback sans tomllib (same shape as tests/test_installer_python_gate.py).
    pyproject = (_REPO / "pyproject.toml").read_text(encoding="utf-8")
    speech_block = re.search(r"^speech = \[(.*?)\]", pyproject, re.S | re.M)
    assert speech_block, "the speech extra moved - re-point this guard"
    assert "faster-whisper" in speech_block.group(1), \
        'pip install "vaf[speech]" no longer delivers the local STT engine'
    if sys.version_info >= (3, 11):
        import tomllib

        speech = tomllib.loads(pyproject)["project"]["optional-dependencies"]["speech"]
        assert any(d.startswith("faster-whisper") for d in speech)

    third_party = (_REPO / "docs" / "legal" / "THIRD_PARTY.md").read_text(encoding="utf-8")
    assert "faster-whisper" in third_party, "AGPL notice: undeclared bundled dependency"
