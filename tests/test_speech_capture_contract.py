# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Capture separated from presentation: the contract that lets a full-screen
surface host voice input at all.

`SpeechManager.listen()` paints its own level meter with raw cursor codes on
stdout. Fine when the caller owns a plain terminal; fatal under an alternate
screen - which is why the terminal app advertised voice (mic chip, `L Voice`,
a finished overlay) while its action was a toast. The framework half of the
fix: `on_state` delivers every phase change and level tick as DATA, and with
it NOTHING is painted; `should_stop` is a cooperative cancel checked once per
chunk - one the painted path never had.

`listen()` itself paints nothing at all, with or without a callback. The
classic terminal paints its level meter FROM the callback
(`vaf.cli.tui.listen_meter`), with the statements the painted path used to
run inside the capture: the differential fuzz below holds them byte for byte
against a verbatim copy of the old ones. Also pinned: the painted path once
wrote Rich markup to a RAW fd, so the classic recording line showed the tags
literally ("[bold red]● SPEAKING..."); the meter writes plain text.

The rig fakes the microphone (scripted PCM chunks) and the clock (0.4s per
read), so silence-detection ends the capture deterministically instead of
this suite sleeping through real 1.5-second pauses.
"""
import io
import math
import os
import random
import struct
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import vaf.core.speech as speech_mod
from vaf.core.speech import SpeechManager

QUIET = b"\x00\x00" * 512                     # RMS 0
LOUD = struct.pack("<h", 20000) * 512          # RMS 20000


class _Clock:
    """time.time advancing 0.4s per call - four quiet reads after speech pass
    the 1.5s silence window without a single real sleep."""

    def __init__(self):
        self.now = 1000.0

    def time(self):
        self.now += 0.4
        return self.now


class _Source:
    CHUNK = 512
    SAMPLE_RATE = 16000
    SAMPLE_WIDTH = 2

    def __init__(self, chunks):
        self._chunks = list(chunks)
        self.stream = SimpleNamespace(read=self._read)

    def _read(self, n):
        return self._chunks.pop(0) if self._chunks else QUIET

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _manager(monkeypatch, chunks, recognized="hallo welt", engine="local"):
    """`engine` defaults to the legacy google path so the pre-existing chain
    stays pinned; the docker tests below pass "docker". That default used to
    be the made-up value "google", which reached the legacy chain only because
    the lane read "anything that is not docker" - speech_api.resolve_stt_engine
    now treats an unrecognised value as the default lane, so the legacy chain
    is reached by the one value that really selects it. Config is stubbed
    BECAUSE the capture now ensures its own stack via is_stt_enabled - a rig
    reading the machine's real config would flip with the machine's settings
    (it did: these tests broke the moment the docker lane landed)."""
    import vaf.core.config as config_mod

    values = {"speech_stt_enabled": True, "speech_stt_engine": engine}
    # The environment's narrowing of local models is machine state like the config: with it
    # set, every capture is sent to the provider lane and the rig's recognizer is never asked.
    # Nothing here starts a model; the recognizer and the shared client are stubs.
    monkeypatch.delenv("VAF_NO_LOCAL_INFERENCE", raising=False)
    monkeypatch.setattr(config_mod.Config, "get",
                        classmethod(lambda cls, k, d=None: values.get(k, d)))
    monkeypatch.setattr(speech_mod, "HAS_STT", True)
    monkeypatch.setattr(speech_mod, "time", _Clock())
    recognizer = SimpleNamespace(
        adjust_for_ambient_noise=lambda source, duration=1.0: None,
        energy_threshold=300,
        recognize_google=lambda audio, language="en-US": recognized,
    )
    fake_sr = SimpleNamespace(
        AudioData=lambda data, rate, width: SimpleNamespace(
            get_wav_data=lambda: b"wav"),
        Recognizer=lambda: recognizer,        # ensure_stt_capture builds one
        UnknownValueError=type("UnknownValueError", (Exception,), {}),
        RequestError=type("RequestError", (Exception,), {}),
    )
    monkeypatch.setattr(speech_mod, "_lazy_load_sr", lambda: fake_sr)
    import vaf.core.speech_api as speech_api_mod
    monkeypatch.setattr(speech_api_mod, "select_stt_backend",
                        lambda: (None, None))

    sm = SpeechManager.__new__(SpeechManager)
    sm.stt_mic = _Source(chunks)
    sm.stt_recognizer = recognizer
    sm.stop = lambda: None
    sm._play_success_sound = lambda: None
    return sm


UTTERANCE = [QUIET, LOUD, LOUD, QUIET, QUIET, QUIET, QUIET, QUIET]


# ── the callback contract ───────────────────────────────────────────────────────────

def test_with_a_callback_nothing_is_painted(monkeypatch, capsys):
    """The headline: data out, zero bytes on stdout - the alternate screen
    stays intact."""
    sm = _manager(monkeypatch, UTTERANCE)
    states = []
    text = sm.listen(lang="en-US",
                     on_state=lambda p, e, t: states.append((p, e, t)))
    assert text == "hallo welt"
    assert capsys.readouterr().out == "", "the capture painted despite a callback"
    phases = [p for p, _e, _t in states]
    assert phases[0] == "calibrating"
    assert "speaking" in phases and "processing" in phases
    speak = next(s for s in states if s[0] == "speaking")
    assert speak[1] > speak[2] > 0, "energy/threshold did not travel as data"


def test_a_broken_meter_does_not_eat_the_utterance(monkeypatch):
    """Observer polarity: the callback may die, the recording may not."""
    sm = _manager(monkeypatch, UTTERANCE)

    def boom(p, e, t):
        raise RuntimeError("meter died")

    assert sm.listen(lang="en-US", on_state=boom) == "hallo welt"


def test_should_stop_abandons_the_capture(monkeypatch):
    """The cancel the painted path never had: checked per chunk, answer None,
    and the recognizer is never consulted with a half recording."""
    sm = _manager(monkeypatch, [QUIET] * 50)
    consulted = []
    sm.stt_recognizer.recognize_google = (
        lambda audio, language="en-US": consulted.append(1) or "x")
    calls = {"n": 0}

    def stop_after_three():
        calls["n"] += 1
        return calls["n"] > 3

    assert sm.listen(lang="en-US", on_state=lambda *a: None,
                     should_stop=stop_after_three) is None
    assert consulted == [], "a cancelled capture was still transcribed"
    # The discriminator against passing FOR THE WRONG REASON: with the check
    # ignored, the capture ends via TIMEOUT (also None) and should_stop is
    # never consulted at all. Honored, it is asked once per chunk and the
    # fourth answer ends the loop.
    assert 3 < calls["n"] <= 6, (
        f"should_stop consulted {calls['n']} times - the capture did not end "
        f"through the cancel")


def test_timeout_reports_its_phase(monkeypatch):
    sm = _manager(monkeypatch, [QUIET] * 200)
    states = []
    text = sm.listen(lang="en-US", timeout=3,
                     on_state=lambda p, e, t: states.append(p))
    assert text is None
    assert states[-1] == "timeout"


# ── the capture paints nothing ─────────────────────────────────────────────────────

def _recorded_narration(monkeypatch):
    """Every `new_log` line published while the test runs, and nothing else listening: the
    terminal printer is not among the listeners, so stdout holds only what was painted."""
    from vaf.core import agent_events

    lines = []
    monkeypatch.setattr(agent_events, "_listeners", (
        lambda e: e.type == "new_log" and lines.append(
            (e.data["entry"]["source"], e.data["entry"]["message"])),))
    return lines


@pytest.mark.parametrize("chunks, expected", [
    (UTTERANCE, "hallo welt"),        # recording, speaking, processing
    ([QUIET] * 200, None),            # the timeout
])
def test_without_a_callback_nothing_is_painted(monkeypatch, capsys, chunks, expected):
    """The capture is data only: no meter, no header, no closing line on stdout and no
    `Listening (...)` narration, on success and on a timeout. The terminal that wants a
    meter passes one (`listen_meter`). MUTATION: keep one of the old painted blocks (any of
    the recording line, the meter, the timeout or the processing line) - red."""
    lines = _recorded_narration(monkeypatch)
    sm = _manager(monkeypatch, chunks)
    assert sm.listen(lang="en-US", timeout=3) == expected
    out = capsys.readouterr().out
    assert out == "", f"the capture painted without a callback: {out!r}"
    assert not any(m.startswith("Listening") for _s, m in lines), lines


def test_importing_the_speech_module_loads_no_cli():
    """The engine's speech module reaches the terminal through nothing: a fresh interpreter's
    `import vaf.core.speech` loads no `vaf.cli` module. MUTATION: import `vaf.cli.ui` in
    vaf/core/speech.py again - red."""
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(root), env.get("PYTHONPATH")) if p)
    code = ("import sys, vaf.core.speech; "
            "print(sorted(m for m in sys.modules if m == 'vaf.cli' or m.startswith('vaf.cli.')))")
    done = subprocess.run([sys.executable, "-c", code], env=env, cwd=str(root),
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip().splitlines()[-1] == "[]", done.stdout


@pytest.mark.parametrize("lang, locale", [
    ("de", "de-DE"), ("en", "en-US"), ("zh", "zh-CN"), ("xx", "en-US"), ("pt-BR", "pt-BR"),
])
def test_stt_locale_maps_a_two_letter_code_and_passes_a_locale(lang, locale):
    from vaf.core.speech import stt_locale

    assert stt_locale(lang) == locale


@pytest.mark.parametrize("configured, locale", [("de", "de-DE"), ("fr-CA", "fr-CA"),
                                                (None, "en-US")])
def test_stt_locale_reads_the_configured_language_fresh(monkeypatch, configured, locale):
    """With no language it reads `speech_language` from a fresh load, so a change in
    Settings applies to the next capture."""
    import vaf.core.config as config_mod
    from vaf.core.speech import stt_locale

    loads = []
    monkeypatch.setattr(config_mod.Config, "load", classmethod(
        lambda cls: loads.append(1) or {"speech_language": configured}))
    assert stt_locale() == locale
    assert stt_locale(None) == locale
    assert len(loads) == 2


def test_listen_names_no_painter_any_more():
    """The tray never called `listen`; the docstring said it did."""
    assert "tray" not in (SpeechManager.listen.__doc__ or "")


# ── the classic terminal's meter, painted from the callback ────────────────────────

def _free_terminal(monkeypatch):
    """The narration printer as the only listener, on a terminal it may print to."""
    from vaf.cli.tui import UI, _print_narration
    from vaf.core import agent_events

    monkeypatch.setattr(agent_events, "_listeners", (_print_narration,))
    monkeypatch.setattr(UI, "_app_mode", False)
    monkeypatch.delenv("VAF_IN_WORKFLOW_TERMINAL", raising=False)
    monkeypatch.delenv("VAF_IN_SUBAGENT_TERMINAL", raising=False)


def test_the_meter_paints_the_capture_on_the_rig(monkeypatch, capsys):
    """Header, level meter and closing line, from the capture's own callback. MUTATION:
    drop the meter's level write - red."""
    from vaf.cli.tui import listen_meter

    _free_terminal(monkeypatch)
    sm = _manager(monkeypatch, UTTERANCE)
    assert sm.listen(lang="en-US", on_state=listen_meter("en-US")) == "hallo welt"
    out = capsys.readouterr().out
    assert "Listening (en-US)..." in out
    assert "Calibrating noise..." in out
    assert "● Recording (en-US)" in out
    assert "● SPEAKING  [" in out and "(20000/300)" in out
    assert out.rstrip().endswith("Processing...")
    assert "[bold red]" not in out and "[dim]" not in out, "markup printed literally"


def test_the_meter_says_the_timeout(monkeypatch, capsys):
    from vaf.cli.tui import listen_meter

    _free_terminal(monkeypatch)
    sm = _manager(monkeypatch, [QUIET] * 200)
    assert sm.listen(lang="de-DE", timeout=3, on_state=listen_meter("de-DE")) is None
    out = capsys.readouterr().out
    assert "● Recording (de-DE)" in out
    assert out.rstrip().endswith("Timeout: No speech detected.")
    assert "Processing" not in out


def test_one_meter_serves_a_second_capture(monkeypatch, capsys):
    """A meter kept across two captures shows each capture's header: the calibration starts
    a capture. MUTATION: drop the header reset at `calibrating` - red."""
    from vaf.cli.tui import listen_meter

    _free_terminal(monkeypatch)
    meter = listen_meter("en-US")
    for _capture in range(2):
        meter("calibrating")
        meter("recording", 0, 300)
        meter("speaking", 20000, 300)
        meter("processing")
    assert capsys.readouterr().out.count("● Recording (en-US)") == 2


def _old_painted_path(locale, stream):
    """THE ORACLE: the painted statements `SpeechManager.listen` ran before the meter moved
    into the terminal, copied verbatim, each where the capture called `_tell` beside it. The
    narration line came first (before the microphone opened), the header was the `recording`
    tell right after the calibration, and the status of a tick was "speaking" exactly when
    the tick was voiced. Nothing here may be "fixed": it is the reference."""
    from vaf.cli.tui import UI

    UI.event("Speech", f"Listening ({locale})...", style="dim")
    for index, (phase, energy, threshold) in enumerate(stream):
        if phase == "calibrating":
            UI.print(f"[dim]Calibrating noise...[/dim]", end="\r")
        elif phase == "recording" and index == 1:
            sys.stdout.write(f"\r\033[K● Recording ({locale})   ")
            sys.stdout.flush()
        elif phase in ("recording", "speaking"):
            bar_len = int(math.log(energy + 1) * 2)
            bar = "█" * min(bar_len, 20)
            status = "● Recording"
            if phase == "speaking":
                status = "● SPEAKING "
            sys.stdout.write(f"\r\033[K{status} [{bar:<20}] ({int(energy)}/{int(threshold)}) ")
            sys.stdout.flush()
        elif phase == "timeout":
            sys.stdout.write("\r\033[K\n") # Clear line
            UI.print("[yellow]Timeout: No speech detected.[/yellow]")
        elif phase == "processing":
            sys.stdout.write("\r\033[K") # Clear recording line
            UI.print("[dim]Processing...[/dim]")


def _draw_capture(rng):
    """One phase stream by the capture's grammar: calibrating, the header, 0-200 level ticks
    (energy in [0, 40000] plus the edges 0, 1 and 1e12, threshold in [0, 5000]), then the
    timeout or the processing line."""
    threshold = rng.choice([0, 1, rng.uniform(0, 5000), float(rng.randint(0, 5000))])
    stream = [("calibrating", 0.0, 0.0), ("recording", 0, threshold)]
    for _ in range(rng.randint(0, 200)):
        energy = rng.choice([0, 1, 1e12, rng.randint(0, 40000), rng.uniform(0, 40000)])
        stream.append(("speaking" if energy > threshold else "recording", energy, threshold))
    stream.append((rng.choice(["timeout", "processing"]), 0.0, 0.0))
    locale = rng.choice(["de-DE", "en-US", "zh-CN",
                         "".join(rng.choice("abcdefghijklmnopqrstuvwxyz-ABCZ") for _ in range(5))])
    return locale, stream


def _painted(monkeypatch, paint) -> str:
    buffer = io.StringIO()
    with monkeypatch.context() as m:
        m.setattr(sys, "stdout", buffer)
        paint()
    return buffer.getvalue()


def test_the_meter_paints_what_the_capture_painted_fuzz(monkeypatch):
    """Differential fuzz: for any phase stream the capture can produce, `listen_meter` writes
    the same bytes as the old painted statements (`_old_painted_path`). 300 seeded draws here;
    `VAF_FUZZ_DRAWS` runs more outside the suite. MUTATION: drop the meter write, change the
    bar's scale or cap, or key the header on any `recording` - red."""
    from vaf.cli.tui import listen_meter

    _free_terminal(monkeypatch)
    rng = random.Random(631)
    draws = int(os.environ.get("VAF_FUZZ_DRAWS", "300"))
    for draw in range(draws):
        locale, stream = _draw_capture(rng)
        expected = _painted(monkeypatch, lambda: _old_painted_path(locale, stream))

        def new():
            meter = listen_meter(locale)
            for phase, energy, threshold in stream:
                meter(phase, energy, threshold)

        got = _painted(monkeypatch, new)
        assert got == expected, (draw, locale, stream[:6])
        assert expected.count("\r\033[K") >= 1


def test_the_classic_overlay_hands_the_capture_its_meter(monkeypatch):
    """`TUI.listen_overlay` (the classic lane's `l`) passes the locale and the meter, so the
    terminal still shows the capture. MUTATION: call `listen` without `on_state` - red."""
    import vaf.core.speech as speech
    from vaf.cli.tui import TUI

    calls = []

    class _Manager:
        def is_stt_enabled(self):
            return True

        def stop(self):
            pass

        def listen(self, **kwargs):
            calls.append(kwargs)
            return "hallo"

    monkeypatch.setattr(speech, "get_speech_manager", lambda: _Manager())
    monkeypatch.setattr(speech, "stt_locale", lambda lang=None: "de-DE")
    tui = TUI.__new__(TUI)
    tui.console = SimpleNamespace(print=lambda *a, **k: None, rule=lambda *a, **k: None)
    assert tui.listen_overlay() == "hallo"
    (kwargs,) = calls
    assert kwargs["lang"] == "de-DE"
    assert callable(kwargs.get("on_state"))


# ── the docker engine (the live 0.5s incident) ─────────────────────────────────────

def test_the_docker_engine_no_longer_blocks_capture(monkeypatch):
    """THE LIVE INCIDENT: with the DEFAULT engine ("docker") the constructor
    never builds the mic, so `l` answered "no speech" within half a second on
    every machine running the docker STT stack - terminal app and classic
    lane alike. listen() now ensures its own capture stack."""
    import vaf.core.speech_client as client_mod

    sent = []
    monkeypatch.setattr(client_mod, "transcribe",
                        lambda payload, **kw: (sent.append((payload, kw))
                                               or ("hallo welt", "de")))
    sm = _manager(monkeypatch, UTTERANCE, engine="docker")
    mic = sm.stt_mic
    sm.stt_mic = None                       # what the docker-engine ctor leaves
    sm.stt_recognizer = None
    monkeypatch.setattr(sm, "_init_mic",
                        lambda: setattr(sm, "stt_mic", mic), raising=False)
    states = []
    assert sm.listen(lang="en-US",
                     on_state=lambda p, e, t: states.append(p)) == "hallo welt"
    assert "speaking" in states, "the capture never ran"


def test_the_docker_engine_transcribes_through_the_shared_client(monkeypatch):
    """The engine the user CHOSE decides where the audio goes: the shared
    client (cloud lane, else the Whisper container - the Telegram/WhatsApp
    path). Google's free web API is never consulted."""
    import vaf.core.speech_client as client_mod

    sent = []
    monkeypatch.setattr(client_mod, "transcribe",
                        lambda payload, **kw: (sent.append(kw) or ("hallo", None)))
    sm = _manager(monkeypatch, UTTERANCE, engine="docker")
    googled = []
    sm.stt_recognizer.recognize_google = (
        lambda audio, language="en-US": googled.append(1) or "x")
    assert sm.listen(lang="en-US", on_state=lambda *a: None) == "hallo"
    assert sent and sent[0]["mime"] == "audio/wav"
    assert googled == [], "docker-engine audio was rerouted to Google"


def test_a_dead_speech_stack_is_named_not_reworded(monkeypatch):
    """The container down (or no cloud STT) must not read as "no speech
    detected" - the user spoke; the transcription failed. Read from the narration
    itself, so the test does not depend on another test having registered the
    terminal printer."""
    import vaf.core.speech_client as client_mod

    lines = _recorded_narration(monkeypatch)
    monkeypatch.setattr(client_mod, "transcribe", lambda payload, **kw: (None, None))
    sm = _manager(monkeypatch, UTTERANCE, engine="docker")
    assert sm.listen(lang="en-US", on_state=lambda *a: None) is None
    said = " ".join(message for _source, message in lines)
    assert "speech stack" in said or "Whisper" in said, lines
