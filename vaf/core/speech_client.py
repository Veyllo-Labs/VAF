# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Shared speech HTTP client - the single place that talks to the STT/TTS services.

Before this module existed, the Whisper (/asr) and Piper (/synthesize) HTTP
contracts were re-implemented at five independent call sites (telegram_bridge,
whatsapp_bridge, send_whatsapp, web_server process_audio, speech.py), which is
exactly the registry-copy drift CLAUDE.md Rule 2 warns about. All speech
transcription/synthesis now goes through here; tests/test_speech_client_sync.py
guards against new direct call sites.

Contracts (all functions log instead of raising):
- synthesize(): returns audio bytes or None. want_format='ogg' prefers OggS and
  falls back to local ffmpeg WAV->OGG conversion; if conversion is unavailable
  the RIFF bytes are returned so callers can keep their own magic-byte
  fallbacks (e.g. Telegram's send-as-document path).
- transcribe(): returns (text, language) or (None, None); never deletes input
  files (file lifecycle stays with the caller).

Every lane waits in a fair queue (vaf/core/fair_queue.py) at exactly ONE place per
resource, so nothing nests: the STT container (`stt`), the TTS container (`tts`), a
chatterbox server (`tts_chatterbox`), the Piper binary (`tts_piper`, in
SpeechManager.synthesize_audio) and the local faster-whisper model (`stt_local`,
`transcribe_local`). The cloud lanes (`stt_api`, `tts_api`) have no local capacity to protect and
are unbounded pass-throughs that only measure. With `busy_raises=True` a refusal raises
fair_queue.QueueBusy instead of returning the failure value, so a caller can tell "busy"
from "failed".
"""
from __future__ import annotations

import logging
import os
import tempfile
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Optional, Tuple, Union

import requests

from vaf.core.config import Config
from vaf.core.fair_queue import QueueBusy, ResourceQueue, resource_queue

logger = logging.getLogger(__name__)

_STT_TIMEOUT = 60
_TTS_TIMEOUT = 60

# Slots per speech resource. Measured, not guessed: neither container runs requests in
# parallel (three at once took 3.0x as long each and finished together, see the
# fair_queue module docstring), so one slot answers the first caller three times sooner
# and the last no later. Chatterbox and Piper are one model in one process too (not
# measured, no such server on the measuring machine): one slot is the conservative value.
STT_SLOTS = 1
TTS_SLOTS = 1
SPEECH_MAX_WAITING = 12
# One person's share of the waiters: a live call turn, a dictation and a read-aloud of the
# same account can wait at once, a fourth is that account's own "busy". Without it, one
# account with twelve tabs fills the queue and every other person is refused.
SPEECH_MAX_WAITING_PER_KEY = 3
# How long a caller waits for a slot. A person watching (voice call, dictation, read-aloud)
# gets 15 s, about 25 turns ahead at the measured STT p50 of 0.6 s. Channels and the CLI
# get 180 s: nobody watches a spinner there, and a voice note answered late beats one dropped.
WAIT_LIVE_S = 15.0
WAIT_BACKGROUND_S = 180.0

_QUEUE_SLOTS: "dict[str, Optional[int]]" = {
    "stt": STT_SLOTS, "stt_local": STT_SLOTS, "stt_api": None,
    "tts": TTS_SLOTS, "tts_chatterbox": TTS_SLOTS, "tts_piper": TTS_SLOTS, "tts_api": None,
}


def speech_queue(name: str) -> ResourceQueue:
    """The process-wide queue of one speech resource (names in _QUEUE_SLOTS)."""
    return resource_queue(name, slots=_QUEUE_SLOTS[name], max_waiting=SPEECH_MAX_WAITING,
                          max_waiting_per_key=SPEECH_MAX_WAITING_PER_KEY)

# ── Per-speaker language cache for the cloud STT hint ─────────────────────────
# Passing a known language to a cloud STT (Veyllo/OpenAI/ElevenLabs) yields a more
# precise, cheaper call than auto-detect - but the spoken language is a trait of the
# SPEAKER, not global state, so the cache is keyed on the CALLER's cache_key (the
# web mic passes the user's scope, messaging the channel session). That keeps it
# user-isolated. Providers like Veyllo/Deepgram treat `language` as a hard
# selection, so a stale hint after a mid-conversation language switch would hurt;
# we therefore send hint-free (re-detect) every _LANG_HINT_MAX_STREAK turns and
# always refresh the cache from the ACTUALLY detected language the provider returns,
# so a switch is caught within the window. No local model, no dependency, no
# pre-call overhead - the language comes from the transcription VAF already runs.
_LANG_CACHE: "OrderedDict[str, tuple]" = OrderedDict()  # cache_key -> (iso_lang, hint_streak)
_LANG_CACHE_LOCK = threading.Lock()
_LANG_CACHE_MAX = 512          # LRU cap
_LANG_HINT_MAX_STREAK = 3      # after 3 hinted turns, force one hint-free re-detect


def _lang_hint_for(cache_key: Optional[str]) -> Optional[str]:
    """The cached language to hint this turn, or None to auto-detect / re-detect."""
    if not cache_key:
        return None
    with _LANG_CACHE_LOCK:
        entry = _LANG_CACHE.get(cache_key)
        if not entry:
            return None
        lang, streak = entry
        return None if streak >= _LANG_HINT_MAX_STREAK else lang


def _lang_cache_update(cache_key: Optional[str], detected: Optional[str], used_hint: bool) -> None:
    """Record the detected language; grow the hint streak only when a hint was used
    AND matched, else reset it (a hint-free re-detect or a detected switch), so a
    language change is caught within _LANG_HINT_MAX_STREAK + 1 turns."""
    if not cache_key or not detected:
        return
    lang = str(detected).strip().lower()[:2]
    if not lang:
        return
    with _LANG_CACHE_LOCK:
        prev = _LANG_CACHE.get(cache_key)
        streak = (prev[1] + 1) if (used_hint and prev and prev[0] == lang) else 0
        _LANG_CACHE[cache_key] = (lang, streak)
        _LANG_CACHE.move_to_end(cache_key)
        while len(_LANG_CACHE) > _LANG_CACHE_MAX:
            _LANG_CACHE.popitem(last=False)


def _lang_cache_forget(cache_key: Optional[str]) -> None:
    """Drop a speaker's cached hint so the next turn auto-detects. Called when a
    HINTED cloud call failed, so a rejected/stale hint can never get stuck being
    re-sent every turn (a turn that would have succeeded hint-free must not become
    a persistent failure)."""
    if not cache_key:
        return
    with _LANG_CACHE_LOCK:
        _LANG_CACHE.pop(cache_key, None)


def _has_cached_lang(cache_key: Optional[str]) -> bool:
    """True if this speaker already has a cached detected language. Lets a caller's
    `default_language` seed fill ONLY the cold-cache gap (the first turn) without
    overriding the periodic hint-free re-detect, which also returns None from
    `_lang_hint_for` but keeps a cache entry."""
    if not cache_key:
        return False
    with _LANG_CACHE_LOCK:
        return cache_key in _LANG_CACHE


def _stt_base_url() -> str:
    return (Config.get("speech_stt_docker_url") or "http://localhost:5003").strip().rstrip("/")


def _tts_base_url() -> str:
    return (Config.get("speech_tts_docker_url") or "http://localhost:5002").strip().rstrip("/")


def chatterbox_base_url() -> str:
    """The TTS server of the ``chatterbox`` engine, one the admin runs elsewhere."""
    return (Config.get("speech_tts_chatterbox_url") or "http://localhost:4123").strip().rstrip("/")


# ---------------------------------------------------------------------------
# STT
# ---------------------------------------------------------------------------

def transcribe(
    audio: Union[str, Path, bytes],
    *,
    mime: str = "audio/ogg",
    filename: str = "voice.ogg",
    cache_key: Optional[str] = None,
    language: Optional[str] = None,
    default_language: Optional[str] = None,
    user_key: Optional[str] = None,
    deadline_s: Optional[float] = WAIT_BACKGROUND_S,
    cancelled=None,
    on_wait=None,
    busy_raises: bool = False,
) -> Tuple[Optional[str], Optional[str]]:
    """Transcribe an audio file or raw bytes via the cloud lane or Docker Whisper.

    Returns (text, detected_language); (None, None) on any failure. The
    /asr endpoint is tried first, with a /transcribe fallback on 404 (older
    whisper-asr-webservice images).

    `cache_key` (e.g. the speaker's user scope) enables the per-speaker language
    hint: the cloud provider is told the language detected on a previous turn for a
    more precise call, and the cache is refreshed from each result (with a periodic
    hint-free re-detect so a language switch is caught). `language` forces an
    explicit hint for this call, overriding the cache. `default_language` is a soft
    seed used ONLY when the cache is cold (the first turn for this speaker) - e.g.
    the caller's user-profile language - so the very first clip is not left to a wild
    auto-detect while still letting the re-detect catch a genuine later switch. All
    optional and only affect the cloud lane; the Docker lane always auto-detects.

    `user_key` is the person the request waits for in the `stt` queue (default:
    `cache_key`); `deadline_s`, `cancelled` and `on_wait` go to the queue
    (fair_queue.ResourceQueue.slot). A refusal returns (None, None), or raises QueueBusy
    with `busy_raises=True`.
    """
    key = user_key if user_key is not None else cache_key
    try:
        if isinstance(audio, (str, Path)):
            payload = Path(audio).read_bytes()
        else:
            payload = audio
        if not payload:
            logger.warning("STT: empty audio input")
            return None, None

        # Explicit `language` (incl. "multi") passes through untruncated; otherwise the
        # per-speaker cached language is used. speech_api normalizes/validates it.
        hint = (language or "").strip().lower() or _lang_hint_for(cache_key)
        if not hint and default_language and not _has_cached_lang(cache_key):
            # Cold cache: seed with the KNOWN language (the caller's user-profile /
            # call language) so the cloud STT is not left to auto-detect a short first
            # clip - Veyllo/Deepgram mis-detects a brief German clip as French. Once a
            # turn caches a detected language the periodic re-detect takes over, so a
            # genuine mid-call switch is still caught; the seed only fills the first-turn gap.
            hint = (default_language or "").strip().lower()
        used_hint = bool(hint) and hint != "multi"  # "multi" is auto-detect, not a pin

        # Cloud provider lane first (speech_stt_provider); returns (None, None)
        # when unconfigured or on any API error -> Docker lane below.
        from vaf.core import speech_api
        if speech_api.select_stt_backend()[0]:
            with speech_queue("stt_api").slot(key):
                text, lang = speech_api.transcribe(payload, mime=mime, filename=filename,
                                                   language=hint)
            if text:
                _lang_cache_update(cache_key, lang, used_hint)
                return text, lang
            if used_hint:
                # The hinted cloud call failed - forget the hint so the next turn
                # auto-detects instead of re-sending a possibly-rejected code.
                _lang_cache_forget(cache_key)

        # Without local models (inference_profile = api) there is no container to fall
        # back to: the provider's answer, or nothing.
        from vaf.core import inference_profile
        if not inference_profile.local_inference_allowed():
            logger.warning("STT: %s", inference_profile.refusal("the speech-to-text container"))
            return None, None

        base_url = _stt_base_url()
        # ONE slot for both posts: the fallback is the same request to the same container.
        with speech_queue("stt").slot(key, deadline_s=deadline_s, cancelled=cancelled,
                                      on_wait=on_wait):
            resp = _post_stt(f"{base_url}/asr", payload, mime, filename)
            if resp is not None and resp.status_code == 404:
                resp = _post_stt(f"{base_url}/transcribe", payload, mime, filename)
        if resp is None or not resp.ok:
            status = getattr(resp, "status_code", "n/a")
            body = (getattr(resp, "text", "") or "")[:200]
            logger.warning("STT request failed: %s - %s", status, body)
            return None, None

        try:
            data = resp.json()
        except Exception:
            data = {"text": (resp.text or "").strip()}

        text = (data.get("text") or data.get("transcript") or "").strip()
        if not text and isinstance(data.get("results"), list) and data["results"]:
            text = (data["results"][0].get("transcript") or "").strip()
        language = data.get("language") or None

        # Docker Whisper always auto-detects (the hint is a cloud-only feature), so
        # refresh the cache as a hint-free detection.
        _lang_cache_update(cache_key, language, used_hint=False)
        logger.info("STT transcribed: lang=%s, text=%s...", language, (text or "")[:50])
        return (text or None), language
    except QueueBusy as busy:
        if busy_raises:
            raise
        logger.warning("STT: %s", busy)
        return None, None
    except Exception as e:
        logger.warning("STT transcription error: %s", e)
        return None, None


# ── The local faster-whisper model ─────────────────────────────────────────────
# One model per process, loaded on first use and kept: loading it per request leaked memory.
# The web server's dictation and live call use it through `transcribe_local`; the memory
# profiler's emergency cleanup frees it (`unload_whisper_model`).
_whisper_model = None
_whisper_model_lock = threading.Lock()


def _rss_mb() -> float:
    """Resident memory in MB for the load log, 0.0 when psutil is unavailable.

    Diagnostics must never decide whether transcription works.
    """
    try:
        import psutil
        return psutil.Process().memory_info().rss / (1024 * 1024)
    except Exception:
        return 0.0


def _trace(message: str) -> None:
    """One line of the model's life where its readers look: the startup trace (and the
    console with Debug Logs on), as when the web server held the model, and this module's
    logger."""
    logger.info(message)
    try:
        from vaf.startup_logger import log
        log("Speech", message)
    except Exception:
        pass


def get_whisper_model():
    """Get or lazily load the Whisper STT model (singleton).

    Returns the reference it read or loaded, never a second read of the global: an emergency
    cleanup (``unload_whisper_model``) may clear the global at any moment, and the caller's
    transcription keeps the model it was handed."""
    global _whisper_model
    model = _whisper_model
    if model is None:
        with _whisper_model_lock:
            model = _whisper_model
            if model is None:  # Double-check
                model_size = Config.get("speech_stt_whisper_model", "base")
                # ONLY the faster-whisper import may raise ImportError out of
                # here: the caller turns that into "local STT is not usable",
                # and the memory bookkeeping below used to sit in the same try,
                # so a missing psutil was reported as a missing faster-whisper.
                # The original message travels with it - an installed package
                # whose native dependency fails to load (arch mismatch, a
                # frequent macOS case) says something different from an absent
                # one, and the user needs to see which.
                try:
                    import importlib

                    whisper_module = importlib.import_module("faster_whisper")
                    WhisperModel = getattr(whisper_module, "WhisperModel")
                except ImportError as exc:
                    raise ImportError(
                        f"faster-whisper is not usable ({exc}). "
                        'Install it with: pip install "vaf[speech]"'
                    ) from exc

                mem_before = _rss_mb()
                _trace(f"Loading WhisperModel ({model_size}, CPU, int8) - "
                       f"Memory before: {mem_before:.0f}MB")
                model = WhisperModel(model_size, device="cpu", compute_type="int8")
                _whisper_model = model
                mem_after = _rss_mb()
                _trace(f"WhisperModel ({model_size}) loaded - Memory after: {mem_after:.0f}MB "
                       f"(delta: {mem_after - mem_before:.0f}MB)")

                # Log to file (consolidated in memory.log)
                from vaf.core.log_helper import append_domain_log
                append_domain_log("memory", f"[WHISPER] WhisperModel({model_size}): {mem_before:.0f}MB -> {mem_after:.0f}MB (delta: {mem_after-mem_before:.0f}MB)")
    return model


def unload_whisper_model() -> bool:
    """Unload the Whisper model to free memory. True when a model was loaded and is gone
    now, False when none was loaded."""
    global _whisper_model
    with _whisper_model_lock:
        if _whisper_model is None:
            return False
        _whisper_model = None
    import gc
    gc.collect()
    _trace("WhisperModel unloaded")
    return True


def transcribe_local(path: str, key: Optional[str] = None, *,
                     deadline_s: Optional[float] = None, cancelled=None, on_wait=None) -> str:
    """Local faster-whisper, as ONE blocking call for an executor thread: the model load,
    the transcription and the segment join (the generator transcribes lazily, so joining
    it IS the work). It ran on the event loop before and froze every connection for as
    long as it ran. One in-process model, so one slot (`stt_local`). ImportError from the
    load propagates: the caller words that message."""
    with speech_queue("stt_local").slot(
            key, deadline_s=deadline_s, cancelled=cancelled, on_wait=on_wait):
        model = get_whisper_model()
        segments, _info = model.transcribe(path, beam_size=5)
        return " ".join(segment.text for segment in segments)


def _post_stt(endpoint: str, payload: bytes, mime: str, filename: str):
    try:
        return requests.post(
            endpoint,
            files={"audio_file": (filename, payload, mime)},
            params={"encode": "true", "output": "json"},
            timeout=_STT_TIMEOUT,
        )
    except Exception as e:
        logger.warning("STT POST %s failed: %s", endpoint, e)
        return None


# ---------------------------------------------------------------------------
# TTS
# ---------------------------------------------------------------------------

def synthesize(
    text: str,
    lang: str = "en",
    *,
    want_format: str = "wav",
    docker_url: Optional[str] = None,
    user_key: Optional[str] = None,
    deadline_s: Optional[float] = WAIT_BACKGROUND_S,
    cancelled=None,
    on_wait=None,
    busy_raises: bool = False,
) -> Optional[bytes]:
    """Synthesize text to audio bytes.

    want_format='wav' returns RIFF bytes; want_format='ogg' prefers OggS
    (container-side or local ffmpeg conversion) but may return RIFF bytes when
    no converter is available - callers keep their magic-byte handling.

    A configured cloud provider (speech_tts_provider) takes precedence; on any
    API error the Docker lane below is used automatically. The queue arguments are
    synthesize_docker's.
    """
    queue_args = dict(user_key=user_key, deadline_s=deadline_s, cancelled=cancelled,
                      on_wait=on_wait, busy_raises=busy_raises)
    try:
        from vaf.core import speech_api
        if speech_api.select_tts_backend()[0]:
            audio = synthesize_api(text, lang, want_format=want_format, user_key=user_key)
            if audio:
                return audio
    except Exception as e:
        logger.warning("TTS provider lane error: %s", e)
    # Without local models (inference_profile = api) the container this falls back to does
    # not run. A TTS server the admin runs elsewhere (speech_tts_engine = chatterbox)
    # downloads nothing here and is the lane left, as in SpeechManager.synthesize_audio;
    # otherwise the provider's audio, or nothing.
    from vaf.core import inference_profile
    if not inference_profile.local_inference_allowed():
        engine = str(Config.get("speech_tts_engine", "docker") or "docker").strip().lower()
        if engine == "chatterbox":
            return synthesize_docker(text, lang, want_format=want_format,
                                     base_url=chatterbox_base_url(), **queue_args)
        logger.warning("TTS: %s", inference_profile.refusal("the text-to-speech container"))
        return None
    return synthesize_docker(text, lang, want_format=want_format, base_url=docker_url,
                             **queue_args)


def synthesize_api(text: str, lang: str, *, want_format: str = "wav",
                   user_key: Optional[str] = None) -> Optional[bytes]:
    """The cloud TTS provider (speech_api.synthesize), measured in the unbounded `tts_api`
    queue. Shared by synthesize() and SpeechManager.synthesize_audio."""
    from vaf.core import speech_api
    with speech_queue("tts_api").slot(user_key):
        return speech_api.synthesize(text, lang, want_format=want_format)


def _tts_queue_name(url: str) -> str:
    """`tts_chatterbox` for the chatterbox server, `tts` for every other HTTP TTS URL."""
    return "tts_chatterbox" if url == chatterbox_base_url() else "tts"


def synthesize_docker(
    text: str,
    lang: str = "en",
    *,
    want_format: str = "wav",
    base_url: Optional[str] = None,
    user_key: Optional[str] = None,
    deadline_s: Optional[float] = WAIT_BACKGROUND_S,
    cancelled=None,
    on_wait=None,
    busy_raises: bool = False,
) -> Optional[bytes]:
    """Docker/HTTP TTS lane only (Piper container or chatterbox-style server).

    Used directly by SpeechManager.synthesize_audio, which resolves the engine
    URL itself (docker vs chatterbox). The request waits in the `tts` queue, or in
    `tts_chatterbox` when the URL is the chatterbox server's; a refusal returns None,
    or raises QueueBusy with `busy_raises=True`.
    """
    try:
        url = (base_url or _tts_base_url()).strip().rstrip("/")
        if not url or not (text or "").strip():
            return None
        lang_short = (lang or "en")[:2].lower()

        body: dict = {"text": text, "language": lang_short}
        if want_format == "ogg":
            # The multi-lang container has ffmpeg and converts internally.
            body["format"] = "ogg"

        resp = None
        audio: Optional[bytes] = None
        # One slot for the request and its legacy fallback; the ffmpeg conversion below
        # runs on this machine and stays outside.
        with speech_queue(_tts_queue_name(url)).slot(
                user_key, deadline_s=deadline_s, cancelled=cancelled, on_wait=on_wait):
            try:
                resp = requests.post(f"{url}/synthesize", json=body, timeout=_TTS_TIMEOUT)
            except Exception as e:
                logger.warning("TTS POST %s/synthesize failed: %s", url, e)

            if resp is not None and resp.ok and resp.content:
                audio = resp.content
            else:
                # Legacy fallback: old-style direct POST to the base URL with
                # {"text","lang"}; may answer with raw WAV or JSON base64 audio.
                audio = _legacy_tts_fallback(url, text, lang_short)

        if not audio:
            status = getattr(resp, "status_code", "n/a")
            logger.warning("TTS returned no audio (status=%s)", status)
            return None

        magic = audio[:4]
        if magic not in (b"RIFF", b"OggS"):
            logger.warning("TTS returned unknown format (magic: %s)", magic.hex() if magic else "empty")
            return None

        if want_format == "ogg" and magic == b"RIFF":
            logger.info("TTS returned WAV, attempting local ffmpeg conversion")
            ogg = wav_to_ogg(audio)
            if ogg:
                return ogg
            # No converter available: hand back the WAV so callers can use
            # their own fallbacks (Telegram sends it as a document).
        return audio
    except QueueBusy as busy:
        if busy_raises:
            raise
        logger.warning("TTS: %s", busy)
        return None
    except Exception as e:
        logger.warning("TTS synthesis error: %s", e)
        return None


def _legacy_tts_fallback(url: str, text: str, lang_short: str) -> Optional[bytes]:
    try:
        resp = requests.post(url, json={"text": text, "lang": lang_short}, timeout=_TTS_TIMEOUT)
        if not resp.ok or not resp.content:
            return None
        if resp.content[:4] == b"RIFF":
            return resp.content
        try:
            out = resp.json()
            audio_b64 = out.get("audio_base64") or out.get("audio")
            if isinstance(audio_b64, str):
                import base64
                return base64.b64decode(audio_b64)
        except (ValueError, KeyError, TypeError):
            pass
        return None
    except Exception:
        return None


def wav_to_ogg(wav_bytes: bytes) -> Optional[bytes]:
    """Convert WAV to OGG/Opus using local ffmpeg (if available)."""
    import subprocess

    try:
        with tempfile.NamedTemporaryFile(prefix="vaf_", suffix=".wav", delete=False) as wav_file:
            wav_file.write(wav_bytes)
            wav_path = wav_file.name
        ogg_path = wav_path.replace(".wav", ".ogg")
        try:
            result = subprocess.run(
                ["ffmpeg", "-y", "-i", wav_path, "-c:a", "libopus", "-b:a", "64k", ogg_path],
                capture_output=True,
                timeout=30,
            )
            if result.returncode != 0:
                logger.warning("Local ffmpeg conversion failed: %s", result.stderr.decode()[:200])
                return None
            with open(ogg_path, "rb") as f:
                return f.read()
        finally:
            for path in (wav_path, ogg_path):
                try:
                    if os.path.exists(path):
                        os.unlink(path)
                except Exception:
                    pass
    except FileNotFoundError:
        logger.warning("ffmpeg not found locally")
        return None
    except Exception as e:
        logger.warning("Local WAV to OGG conversion failed: %s", e)
        return None
