# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The voice turn on a scripted model: `VoiceTurnEngine(backend=vaf.ScriptedBackend(...))`.

The contract side (facade only: the signature, the TypeError, one owner, one turn) lives
in tests/contract/test_contract_voice_turn.py. This file pins what the contract cannot
see from outside: with a backend, the turn touches NO lane resolved from the
configuration, also when the configuration names the local server for both the main and
the voice lane. Every lane function is replaced by one that records the call and raises,
and every socket connect is recorded and refused; the engine's other seams (STT, the
lane's languages, sub-agents) are injected as an embedder would.

Each test names the mutation that turns it red.
"""
from __future__ import annotations

import io
import socket
import struct
import wave

import pytest

import vaf

SB = vaf.ScriptedBackend
SCOPE = "scripted-voice-scope"     # not a UUID: the memory lookup is skipped, as in 09
HEARD = "hallo, wie spaet ist es gerade?"


def _wav(seconds: float = 1.2) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        n = int(16000 * seconds)
        w.writeframes(b"".join(
            struct.pack("<h", 12000 if (i // 40) % 2 == 0 else -12000)
            for i in range(n)))
    return buf.getvalue()


@pytest.fixture
def no_lane(monkeypatch):
    """Every configured lane the voice reply could reach records its call and raises,
    and the configuration names the local server for the main and the voice lane (the
    case in which `is_exclusive()` would be True and step 0a would hold turns)."""
    import vaf.core.api_backend as ab
    import vaf.core.model_roles as roles
    import vaf.core.voice_agent as va
    import vaf.core.voice_model as vm
    from vaf.core.config import Config

    touched: list = []

    def refuse(name):
        def lane(*a, **kw):
            touched.append(name)
            raise AssertionError(f"the scripted voice turn reached {name}")
        return lane

    monkeypatch.setattr(va, "_resolve_backend", refuse("_resolve_backend"))
    monkeypatch.setattr(va, "is_exclusive", refuse("is_exclusive"))
    monkeypatch.setattr(va, "_local_chat", refuse("_local_chat"))
    monkeypatch.setattr(roles, "resolve_role", refuse("resolve_role"))
    monkeypatch.setattr(vm, "ensure_voice_model", refuse("ensure_voice_model"))
    # A tripwire, not a fake model: building the configured manager fails the test, so
    # this is outside tests/test_scripted_backend_hand_copies.py's class-patch ceiling.
    configured_manager = ab.APIBackendManager
    monkeypatch.setattr(configured_manager, "__init__", refuse("the configured manager"))

    connects: list = []

    def no_connect(self, address, *a, **kw):
        connects.append(address)
        raise OSError("no network in a scripted voice turn")

    monkeypatch.setattr(socket.socket, "connect", no_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", no_connect)

    real_get = Config.get
    cfg = {"provider": "local", "voice_agent_provider": "local",
           "voice_awareness_topics": ["Wetter"], "voice_awareness_activity": 1.0}
    monkeypatch.setattr(Config, "get", staticmethod(
        lambda key, default=None: cfg[key] if key in cfg else real_get(key, default)))
    return {"touched": touched, "connects": connects}


def _engine(backend, *heard, busy=False):
    """An engine whose STT hears `heard`, one line per turn (HEARD when none given)."""
    lines = list(heard or (HEARD,))
    state = {"history": [], "lang": "de", "scope": SCOPE, "session": "call-1",
             "chime_recent": []}
    return vaf.VoiceTurnEngine(
        state,
        transcribe=lambda wav, **kw: (lines.pop(0) if len(lines) > 1 else lines[0], "de"),
        lane_speaks=lambda lang: True,
        subagents_busy=lambda: busy,
        backend=backend,
    )


def _turn(engine, **kw):
    kw.setdefault("session_id", "call-1")
    kw.setdefault("username", "alice")
    return engine.turn(_wav(), **kw)


def test_a_scripted_turn_touches_no_configured_lane(no_lane):
    """MUTATION: drop the `self._backend is None` guard at step 0a (is_exclusive runs);
    let voice_reply resolve the lane first; let _call_model build the configured
    manager or post to the local server - red."""
    backend = SB(["Es ist kurz nach drei."])
    engine = _engine(backend)
    out = _turn(engine, main_busy=True)     # the belt would answer busy_local here

    assert (out.kind, out.error, out.reply) == ("reply", None, "Es ist kurz nach drei.")
    assert no_lane["touched"] == []
    assert no_lane["connects"] == []
    engine.end()


def test_reply_and_chime_take_one_step_each(no_lane, monkeypatch):
    """A first-layer reply is one streamed round, and so is a chime-in. MUTATION: pass
    the backend to voice_reply only (the chime resolves the configured lane); stream the
    request with stream=False (it becomes an aside, the step is never taken) - red."""
    import vaf.core.voice_agent as va
    import vaf.core.voice_policy as vp

    overheard = "das wetter morgen wird bestimmt schoen"
    backend = SB(["Gerne, ich bin da.", "Morgen soll es sonnig werden."])
    engine = _engine(backend, HEARD, overheard)
    out = _turn(engine)
    assert (out.kind, out.reply) == ("reply", "Gerne, ich bin da.")

    # Side talk the reflex policy finds worth a remark: the chime-in path.
    monkeypatch.setattr(va, "should_engage", lambda *a, **kw: (False, "side_talk"))
    monkeypatch.setattr(vp, "chime_decision",
                        lambda *a, **kw: {"speak": True, "mode": "active", "score": 0.9})
    monkeypatch.setattr(vp, "similar_to_any", lambda *a, **kw: False)
    out = _turn(engine)
    assert (out.kind, out.reply) == ("chime_in", "Morgen soll es sonnig werden.")
    assert out.flags == {"chime_in": True}

    reply, chime = backend.requests
    assert reply.streamed and chime.streamed
    assert reply.messages[-1] == {"role": "user", "content": HEARD}
    assert chime.messages[-1] == {"role": "user",
                                  "content": "Latest: " + overheard}
    assert no_lane["touched"] == [] and no_lane["connects"] == []
    engine.end()


def test_a_scripted_delegate_is_decided(no_lane):
    """`<delegate>` in the step becomes outcome.delegate under the existing gates: kept
    for the owner, dropped while the main agent is busy. MUTATION: drop backend= from
    the voice_reply call (the configured lane is resolved, the turn fails) - red."""
    step = "Ich frage kurz nach.\n<delegate>Wie wird das Wetter morgen?</delegate>"
    engine = _engine(SB([step, step]))
    out = _turn(engine)
    assert (out.kind, out.reply, out.delegate) == (
        "reply", "Ich frage kurz nach.", "Wie wird das Wetter morgen?")
    busy = _turn(engine, main_busy=True)
    assert busy.kind == "reply" and busy.delegate is None
    assert no_lane["touched"] == []
    engine.end()


@pytest.mark.parametrize("script", [[], [SB.failure("the scripted model is down")]],
                         ids=["exhausted", "failure"])
def test_an_exhausted_script_fails_the_turn_not_the_call(no_lane, monkeypatch, script):
    """A reply with no step left (or a failure step) is `llm_failed`; a chime-in with no
    step left is silence. Neither raises. MUTATION: let _call_model return the text of
    the failure sentinel instead of None (it would be spoken) - red."""
    import vaf.core.voice_agent as va
    import vaf.core.voice_policy as vp

    out = _turn(_engine(SB(list(script))))
    assert (out.kind, out.error, out.reply) == ("llm_failed", "llm_failed", "")

    monkeypatch.setattr(va, "should_engage", lambda *a, **kw: (False, "side_talk"))
    monkeypatch.setattr(vp, "chime_decision",
                        lambda *a, **kw: {"speak": True, "mode": "active", "score": 0.9})
    monkeypatch.setattr(vp, "similar_to_any", lambda *a, **kw: False)
    backend = SB(list(script))
    chime = _turn(_engine(backend))
    assert (chime.kind, chime.reply, chime.flags) == ("silent", "", {"silent": True})
    assert [r.streamed for r in backend.requests] == [True]
    assert no_lane["touched"] == []


def test_a_scripted_voice_turn_books_nothing(no_lane, tmp_path, monkeypatch):
    """No usage line and no spend file. MUTATION: delete ScriptedBackend's
    `_record_call_usage` override (the real manager books an estimate for every voice
    call) - red."""
    from vaf.core import cost
    from vaf.core.platform import Platform

    logs, data = tmp_path / "logs", tmp_path / "data"
    monkeypatch.setenv("VAF_LOG_DIR", str(logs))
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: data))
    booked = []
    real = cost.record_call
    monkeypatch.setattr(cost, "record_call",
                        lambda *a, **kw: (booked.append(a), real(*a, **kw))[1])

    engine = _engine(SB(["Eine ziemlich lange Antwort mit vielen Woertern darin. " * 8]))
    assert _turn(engine).kind == "reply"
    assert booked == []
    assert list(logs.glob("usage_*.log")) == []
    assert not (data / "spend").exists() or list((data / "spend").iterdir()) == []
    engine.end()


def test_without_a_backend_the_belt_still_holds(monkeypatch):
    """The default path is unchanged: no backend, an exclusive local lane and a busy main
    agent answer busy_local before anything else. MUTATION: skip the belt whenever a
    backend attribute exists, or always - red."""
    import vaf.core.voice_agent as va

    monkeypatch.setattr(va, "is_exclusive", lambda: True)
    engine = vaf.VoiceTurnEngine(
        {"history": [], "lang": "de", "scope": SCOPE, "session": "call-1",
         "chime_recent": []},
        transcribe=lambda wav, **kw: (_ for _ in ()).throw(AssertionError("no STT")),
        lane_speaks=lambda lang: True, subagents_busy=lambda: False)
    out = _turn(engine, main_busy=True)
    assert (out.kind, out.error) == ("busy_local", "busy_local")
