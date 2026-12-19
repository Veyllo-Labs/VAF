# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Drive a voice turn yourself - the pipeline VAF's own live call runs on.

This is the embedder shape for a car assistant or a home speaker: YOU own the
microphone, the transport and the TTS; the engine owns the decision - noise
gate, STT, speaker verification, the reflex policy, the first-layer reply and
the delegate decision - and hands you ONE TurnOutcome per utterance.

Three seams make this example self-contained:
- `transcribe` is injected (a scripted STT here; plug in your recognizer),
  so the example needs neither the speech extra nor a microphone, and no
  audio goes to a speech provider.
- TTS is simply `print()` - the outcome carries text + language; speaking
  it is the embedder's half.
- `backend` decides the reply layer. Without --offline it is None and the
  reply runs on your configured provider (like every engine call), so a
  provider key (or the local model) must be set up - see EMBEDDING.md.

    venv/bin/python examples/09_voice_turn.py             # your configured model
    venv/bin/python examples/09_voice_turn.py --offline   # no model, no key

--offline answers the reply layer from a script (vaf.ScriptedBackend passed as
backend=): one reply is one step of the script, and the reply needs no key,
reaches no network and books nothing as spend. Only the reply layer is
scripted: speech-to-text keeps its configured lane unless you inject
`transcribe` (done here), and speaker ID scores locally whenever a voice
profile is enrolled for the call's scope (none is, for this example's scope).
Like the other examples, it runs in your VAF home: the reply's clock line reads
the time zone of `username`, which creates that user's default profile under
~/.vaf/users/alice/ (identity.json, user_identity.json, soul.md) when there is
none, and nothing removes it. The rolling call transcript is kept in memory
only and cleared by engine.end().
"""
import io
import os
import struct
import sys
import wave

import vaf
from vaf import VoiceTurnEngine


def tiny_wav(seconds: float = 1.2) -> bytes:
    """A synthetic 16 kHz mono WAV loud enough to pass the noise gate."""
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


def my_stt(wav_bytes: bytes, **kwargs) -> tuple:
    """Your recognizer goes here. The contract: (text, detected_lang)."""
    return ("Hallo! Kannst du mir kurz sagen, was du alles kannst?", "de")


def main() -> None:
    # Only --offline is a flag here: a mistyped one must not quietly run on your model.
    usage = f"usage: python {os.path.basename(sys.argv[0])} [--offline]"
    if sys.argv[1:] in (["-h"], ["--help"]):
        print(usage)
        return
    if sys.argv[1:] not in ([], ["--offline"]):
        sys.exit(usage)
    # Offline: the one reply is this script's one step - the spoken part, then the
    # marker the engine turns into outcome.delegate (it is never spoken).
    backend = vaf.ScriptedBackend(
        ["Ich kann mit dir sprechen und echte Aufgaben an deinen Hauptagenten "
         "weitergeben. Ich lasse dir die ganze Liste zusammenstellen.\n"
         "<delegate>Stelle eine kurze Liste zusammen, was du alles kannst</delegate>"]
    ) if "--offline" in sys.argv else None

    # One engine per call. The state dict is yours to hold; a NEW call gets a
    # fresh dict and a fresh engine - never merge an old one.
    state = {"history": [], "lang": "de", "scope": "example-scope",
             "session": "call-1", "chime_recent": []}
    engine = VoiceTurnEngine(
        state,
        transcribe=my_stt,
        lane_speaks=lambda lang: True,   # which languages YOUR tts can speak
        backend=backend,                 # None: the provider your config selects
    )

    outcome = engine.turn(tiny_wav(), session_id="call-1",
                          main_busy=False, pending_task="", username="alice")

    if outcome.error:
        # busy_local | no_speech | llm_failed - the call stays open, you just
        # keep listening (VAF's own frontend does exactly that).
        print(f"[no reply: {outcome.error}]")
        return

    if outcome.flags.get("silent"):
        # The utterance was not addressed at the agent (side talk on an open
        # mic). It is kept as room context; nothing is spoken.
        print("[agent chose to stay silent]")
        return

    # TTS is YOURS: outcome.reply in outcome.tts_lang. VAF's handler uses
    # per-variant timeouts here (30 s short lines, 60 s chime, 130 s reply).
    print(vaf.terminal_text(f"AGENT ({outcome.tts_lang}): {outcome.reply}"))

    if outcome.delegate:
        # The engine DECIDED real work is needed; enqueueing it is the
        # caller's job (VAF's handler feeds its TaskQueue at this point).
        print(vaf.terminal_text(f"[delegate to your worker: {outcome.delegate!r}]"))

    engine.end()   # call over: clears the rolling transcript


if __name__ == "__main__":
    main()
