# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Speaker-confirmation flow: ask the user when a voice lands in the unsure band.

When speaker verification scores an utterance as "unsure", this manager asks
the OWNER to confirm - via their main messenger (question text + the audio
segment attached, through the channel-agnostic ``send_to_main_messenger``)
when one is configured, else via a card in the web chat (audio player +
yes/no buttons + optional name field). Answers:

- "yes"                 -> the segment was the owner. The enrolled profile is
                           NEVER updated from a confirmation (anti-spoofing).
- "no"                  -> another speaker; nothing is stored.
- "no, that's Peter"    -> the segment embedding is stored as (or merged
                           into) the NAMED third-party profile "Peter" in the
                           per-user voice DB (speaker_id.save_named_profile).

Rules: at most ONE pending confirmation per user scope, a cooldown between
questions, pending state persisted per scope (survives restarts), segment
audio stored under the user's own VAF_Projects tree (served by /api/file
with ownership enforcement). Authorization comes from the transport: replies
are only consumed from the owner's authenticated channel or web session.
"""
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from pathlib import Path
from typing import Dict, Optional, Tuple

_log = logging.getLogger(__name__)

# Two trigger paths (see maybe_request_confirmation), each with its own cooldown:
# a non-owner CLAIM to be the owner is a spoofing check (fire promptly, only a brief
# anti-spam gap); a borderline OWN voice with no claim is just an occasional adaptive
# reclaim (restrained, so it does not ask on every unsure turn - the old annoyance).
_CLAIM_COOLDOWN_SECONDS = 5 * 60      # non-owner claim: brief anti-spam only
_UNSURE_COOLDOWN_SECONDS = 45 * 60    # borderline own voice: restrained
_PENDING_TTL_SECONDS = 60 * 60        # unanswered questions expire after an hour

# Question and acknowledgment texts live in the vocabulary book
# (vaf/core/vocab, keys speaker_confirm_*) - new languages are added THERE.

# CORE regex only: elongations and clipped forms a word list carries badly
# (ja+, nein+, jep/jup/jo, nope). The WORD lists live in the vocabulary book
# (keys confirm_yes / confirm_no, generated like addressee_check) and are
# matched leading-only in parse_reply - born from a live drop (2026-08-12):
# "Natuerlich, meinte ich dich." answered the agent's own "did you mean me?"
# twice and parsed as nothing, because the affirmation lexicon here stopped at
# ja/yes. Hardcoding more words was the wrong fix - every language the voice
# stack speaks needs its confirmations, and the vocab book is where matched
# lexicons live (VOICE_AGENT.md, Spoken strings).
_YES_RE = re.compile(r"^\s*(ja+|jo|jep|jup|yes|yep|yeah|si)\b", re.I)
_NO_RE = re.compile(r"^\s*(nein+|ne+|noe|nö|no+|nope)\b", re.I)

# Per language-set cache: {("de", "en"): (yes_words, no_words)}.
_confirm_words: Optional[Dict[Tuple[str, ...], Tuple[tuple, tuple]]] = None


def _confirm_lexicon(langs: Tuple[str, ...]) -> Tuple[tuple, tuple]:
    """(yes_words, no_words) for the GIVEN languages, lowercased, longest first
    (so "auf keinen fall" wins over a shorter prefix). Cached per language set;
    fail-open to empty - the regex core above keeps today's behavior when the
    book cannot load.

    Deliberately not the union of all ~14 languages: short affirmations collide
    across languages, and a collision here is not a missed match but a FALSE
    confirmation that relabels a voice segment and feeds the owner's profile.
    Measured: "da" is yes in Romanian and Serbian, so a German "Da kommt der
    Bus." answered a pending "was that you?" with yes.
    """
    global _confirm_words
    key_langs = tuple(langs)
    if _confirm_words is None:
        _confirm_words = {}
    hit = _confirm_words.get(key_langs)
    if hit is not None:
        return hit
    yes, no = [], []
    try:
        from vaf.core import vocab
        for key, out in (("confirm_yes", yes), ("confirm_no", no)):
            have = set(vocab.available_languages(key))
            for lang in key_langs:
                if lang not in have:
                    continue
                for ph in vocab.phrasings(key, lang):
                    ph = str(ph or "").strip().lower()
                    if ph:
                        out.append(ph)
                        # the same word as a messenger would type it
                        out.append(_fold(ph))
    except Exception:
        yes, no = [], []
    hit = (tuple(sorted(set(yes), key=len, reverse=True)),
           tuple(sorted(set(no), key=len, reverse=True)))
    _confirm_words[key_langs] = hit
    return hit


_UMLAUT_FOLD = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def _fold(s: str) -> str:
    """Lowercase with German umlauts spelled out. A confirmation may be TYPED
    on a messenger without umlauts ("natuerlich"), and the word list carries
    only the correct spelling - measured: that answer matched nothing, while
    the docstring below claimed it did."""
    return (s or "").lower().translate(_UMLAUT_FOLD)


def _leading_word_match(t: str, words: tuple) -> bool:
    """Leading match only, word-boundary honest: 'natuerlich, ...' yes,
    'Das ist natuerlich Unsinn' no. The boundary check keeps 'no' from
    matching inside 'notiere'."""
    low = _fold(t)
    for w in words:
        if low.startswith(w):
            rest = low[len(w):]
            if not rest or not (rest[0].isalnum() or rest[0] == "_"):
                return True
    return False
# "nein, das ist Peter" / "no that's Peter" / "nein das war Peter" ...
_NAME_RE = re.compile(
    r"\b(?:(?:das|es|that|it)\s+(?:ist|war|is|was)|that'?s|it'?s)\s+(?:der|die|the\s+)?"
    r"([A-Za-zÄÖÜäöüß][\wÄÖÜäöüß-]{1,31})",
    re.I,
)
_VOICE_PREFIX_RE = re.compile(r"^\s*\[[^\]]*transcribed[^\]]*\]:\s*", re.I)


def _lang(username: Optional[str] = None) -> str:
    """The USER's language code, via the vocabulary book's shared resolver
    (identity preferred_language -> config default_language -> en). Returned
    RAW - vocab.pick resolves it and falls back per phrase."""
    from vaf.core.vocab import resolve_user_language
    return resolve_user_language(username=username)


def is_enabled() -> bool:
    try:
        from vaf.core.config import Config
        from vaf.core import speaker_id
        v = Config.get_bool("speaker_id_confirmation_enabled", True)
        return v and speaker_id.is_enabled()
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Pending store: one JSON per scope under ~/.vaf/speaker_confirm/
# ---------------------------------------------------------------------------

def _store_dir() -> Path:
    from vaf.core.platform import Platform
    d = Platform.vaf_dir() / "speaker_confirm"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _pending_path(scope_id: str) -> Path:
    safe = "".join(c for c in str(scope_id) if c.isalnum() or c in "-_") or "default"
    return _store_dir() / f"{safe}.json"


def get_pending(scope_id: str) -> Optional[Dict]:
    """The live pending confirmation for this scope, or None (expired = None)."""
    try:
        p = _pending_path(scope_id)
        if not p.exists():
            return None
        rec = json.loads(p.read_text(encoding="utf-8"))
        if time.time() - float(rec.get("created_at", 0)) > _PENDING_TTL_SECONDS:
            _cleanup_record(rec)
            p.unlink(missing_ok=True)
            return None
        return rec
    except Exception:
        return None


def _write_pending(scope_id: str, rec: Dict) -> None:
    p = _pending_path(scope_id)
    p.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    try:
        import os
        os.chmod(p, 0o600)
    except Exception:
        pass


def _pop_pending(scope_id: str, confirm_id: Optional[str] = None) -> Optional[Dict]:
    rec = get_pending(scope_id)
    if rec is None:
        return None
    if confirm_id and rec.get("id") != confirm_id:
        return None
    _pending_path(scope_id).unlink(missing_ok=True)
    return rec


def _cleanup_record(rec: Dict) -> None:
    try:
        audio = rec.get("audio_path")
        if audio:
            Path(audio).unlink(missing_ok=True)
    except Exception:
        pass


def _last_asked_path(scope_id: str) -> Path:
    return _pending_path(scope_id).with_suffix(".last")


def _cooldown_active(scope_id: str, window_seconds: float) -> bool:
    """True if the last question went out less than `window_seconds` ago. The window
    is per trigger kind (short for a spoofing claim, long for a plain unsure)."""
    try:
        p = _last_asked_path(scope_id)
        return p.exists() and (time.time() - p.stat().st_mtime) < window_seconds
    except Exception:
        return False


_LABEL_PREFIX_RE = re.compile(r"^\s*\[[^\]]{1,40}\]:\s*")


def claims_to_be_owner(transcript: str, owner_name: str) -> bool:
    """True if the utterance is a first-person claim to BE the owner (e.g.
    'ich bin <name>', 'this is <name>'), matched against the `owner_claim` vocab
    templates across all languages with the owner's name substituted. This is an
    anti-spoofing SIGNAL only - it never authorizes anything; it just makes the agent
    ask the REAL owner to confirm over an authenticated channel. Fail-open to False so
    a vocab hiccup never forces a question."""
    try:
        core = _LABEL_PREFIX_RE.sub("", str(transcript or "")).strip().lower()
        name = str(owner_name or "").strip().lower()
        # A placeholder display name ("Ich"/"I"/"Me") is not a real identity to claim.
        if not core or name in ("", "ich", "i", "me"):
            return False
        from vaf.core import vocab
        for lang in vocab.available_languages("owner_claim"):
            for tmpl in vocab.phrasings("owner_claim", lang):
                # A claim template must carry a CLAIM cue AROUND the name ("ich bin
                # NAME", "this is NAME"), not be the bare name: generated data
                # occasionally yields "{name}" alone, which would match ANY mention of
                # the owner - including "ich bin NICHT <name>". Require real context.
                if not str(tmpl).replace("{name}", "").strip():
                    continue
                try:
                    phrase = tmpl.format(name=name).strip().lower()
                except Exception:
                    continue
                if phrase and phrase in core:
                    return True
    except Exception:
        pass
    return False


# ---------------------------------------------------------------------------
# Trigger: called from the scoring sites after an "unsure" result
# ---------------------------------------------------------------------------

def maybe_request_confirmation(
    scope_id: str,
    username: str,
    wav_bytes: bytes,
    score_result: Dict,
    session_id: str = "",
    transcript: str = "",
    owner_name: str = "",
) -> Optional[Dict]:
    """Ask the owner to confirm a non-owner segment. Never raises.

    Two trigger paths (Variante B):
    - CLAIM: any non-owner voice (unsure/other/named) whose transcript claims to BE the
      owner (`claims_to_be_owner`) - a spoofing check that asks the real owner promptly.
    - UNSURE: a borderline own voice with no such claim - an occasional adaptive reclaim,
      kept restrained (long cooldown) so it does not ask on every unsure turn.

    Returns the pending record if a question went out, else None (feature off, verified
    owner, no claim and not unsure, already pending, cooldown, storage/delivery failure).
    Delivery: main messenger first (text + audio attachment), else a user-scoped web
    card event - never a global broadcast.
    """
    try:
        if not is_enabled() or not scope_id:
            return None
        label = (score_result or {}).get("label")
        if label == "self":            # the verified owner is never asked to confirm
            return None
        is_claim = claims_to_be_owner(transcript, owner_name)
        is_unsure = label == "unsure"
        if not (is_claim or is_unsure):
            return None
        kind = "claim" if is_claim else "unsure"
        cooldown = _CLAIM_COOLDOWN_SECONDS if is_claim else _UNSURE_COOLDOWN_SECONDS
        if get_pending(scope_id) is not None or _cooldown_active(scope_id, cooldown):
            return None

        from vaf.core.path_jail import open_for_write
        from vaf.core.session import chat_folder_for_write, get_user_projects_root
        root = get_user_projects_root(scope_id)
        if root is None:
            return None
        seg_dir = root / "voice_confirm"
        confirm_id = uuid.uuid4().hex[:12]
        audio_path = seg_dir / f"segment_{confirm_id}.wav"
        with open_for_write(audio_path, "wb", exclusive=True,
                            expect_folder=chat_folder_for_write(seg_dir)) as f:
            f.write(wav_bytes)
        try:
            import os
            os.chmod(audio_path, 0o600)
        except Exception:
            pass

        from vaf.core import vocab
        from vaf.core.config import resolve_caller_username
        q_key = "speaker_confirm_claim" if kind == "claim" else "speaker_confirm_question"
        question = vocab.pick(q_key, _lang(username),
                              score=score_result.get("score", "?"))
        rec = {
            "id": confirm_id,
            "scope_id": str(scope_id),
            # The scope's own name when none was given: the delivery picks the messenger
            # and the WhatsApp process by it, and the local admin's would be another account's.
            "username": resolve_caller_username(username, str(scope_id), allow_lookup=True),
            "audio_path": str(audio_path),
            "score": score_result.get("score"),
            "session_id": session_id or "",
            "created_at": time.time(),
            "channel": "web",
            "kind": kind,
        }

        # Channel routing: main messenger first (resolved at send time by
        # send_to_main_messenger), web card as the documented fallback lane.
        sent, channel = False, None
        try:
            from vaf.core.messaging_connections import send_to_main_messenger
            sent, channel = send_to_main_messenger(
                str(scope_id), rec["username"], question,
                file_path=str(audio_path), record=False,
            )
        except Exception as e:
            _log.warning("speaker_confirm: messenger delivery failed: %s", e)
        if sent and channel:
            rec["channel"] = channel
        else:
            _emit_web_card(rec, question)

        _write_pending(str(scope_id), rec)
        _last_asked_path(str(scope_id)).touch()
        _log.info("speaker_confirm: question sent (scope=%s channel=%s id=%s)",
                  str(scope_id)[:8], rec["channel"], confirm_id)
        return rec
    except Exception as e:
        _log.warning("speaker_confirm: maybe_request_confirmation failed: %s", e)
        return None


def _emit_web_card(rec: Dict, question: str) -> None:
    """User-scoped web card event (emit-site scoped, fail-closed)."""
    try:
        from vaf.core.agent_events import announce_to_account
        if not rec.get("scope_id"):
            return
        announce_to_account(rec["scope_id"], "speaker_confirm_pending", {
            "confirmId": rec["id"],
            "question": question,
            "audioPath": rec["audio_path"],
            "score": rec.get("score"),
        })
    except Exception as e:
        _log.warning("speaker_confirm: web card emit failed: %s", e)


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------

def parse_reply(text: str, lang: Optional[str] = None) -> Optional[Tuple[str, Optional[str]]]:
    """Parse a free-text answer into ('yes'|'no', name|None), or None.

    Only clearly confirmation-shaped messages are consumed - anything else
    stays a normal chat turn. A name is only honored on a 'no'.

    `lang` is the language this answer is expected in (the pending record's
    user language, or the voice turn's language); it decides WHICH vocabulary
    is matched. Omitting it falls back to the user's configured language, never
    to all languages at once: a short affirmation in one language is an ordinary
    sentence opener in another, and consuming it as yes relabels a voice segment
    and feeds the owner's profile. English is always matched alongside, because
    the built-in pattern already accepts it and mixed-language households answer
    "yes"/"no" regardless of their interface language.
    """
    t = _VOICE_PREFIX_RE.sub("", (text or "").strip())
    if not t or len(t) > 120:
        return None
    _l = (str(lang or "").strip().lower() or _lang())[:2]
    yes_words, no_words = _confirm_lexicon((_l, "en") if _l != "en" else ("en",))
    # NO before YES: several languages' negations embed an affirmation word.
    if _NO_RE.match(t) or _leading_word_match(t, no_words):
        m = _NAME_RE.search(t)
        return ("no", m.group(1).strip() if m else None)
    if _YES_RE.match(t) or _leading_word_match(t, yes_words):
        return ("yes", None)
    return None


def resolve(scope_id: str, answer: str, name: Optional[str] = None,
            confirm_id: Optional[str] = None) -> Dict:
    """Apply an owner's answer. Returns {'ok', 'outcome', 'ack'[, 'name']}.

    'yes' relabels the segment AND (user decision 2026-07-15,
    speaker_id_adaptive_enabled, default on) feeds it into the owner profile
    as an adaptive sample via speaker_id.add_owner_sample - the answer
    arrives over an AUTHENTICATED owner channel (web session / main
    messenger), so this is owner-approved learning, not voice-approved:
    the voice itself still cannot modify anything, and quality gates plus
    the enrollment-weighted blend bound the drift. 'no' + name stores/merges
    the segment as a named third-party profile via speaker_id.
    """
    from vaf.core import vocab
    rec = _pop_pending(scope_id, confirm_id)
    if rec is None:
        return {"ok": False, "outcome": "expired",
                "ack": vocab.pick("speaker_confirm_expired", _lang())}
    lang = _lang(rec.get("username"))
    try:
        if answer == "yes":
            outcome, ack = "self", vocab.pick("speaker_confirm_yes", lang)
            try:
                from vaf.core.config import Config
                if Config.get("speaker_id_adaptive_enabled", True):
                    from vaf.core import speaker_id
                    wav = Path(rec["audio_path"]).read_bytes()
                    speaker_id.add_owner_sample(scope_id, wav)
            except Exception as _ae:
                _log.warning("speaker_confirm: adaptive learn failed: %s", _ae)
        elif name:
            from vaf.core import speaker_id
            meta = None
            try:
                wav = Path(rec["audio_path"]).read_bytes()
                got = speaker_id.embed_wav(wav)
                if got is not None:
                    meta = speaker_id.save_named_profile(
                        scope_id, name, got["embedding"], got["net_seconds"])
            except Exception as e:
                _log.warning("speaker_confirm: named save failed: %s", e)
            if meta is not None:
                outcome, ack = "named", vocab.pick("speaker_confirm_named", lang,
                                                   name=meta["display_name"])
            else:
                outcome, ack = "other", vocab.pick("speaker_confirm_named_failed", lang)
        else:
            outcome, ack = "other", vocab.pick("speaker_confirm_no", lang)
        result = {"ok": True, "outcome": outcome, "ack": ack}
        if outcome == "named":
            result["name"] = name
        _log.info("speaker_confirm: resolved (scope=%s outcome=%s)",
                  str(scope_id)[:8], outcome)
        return result
    finally:
        _cleanup_record(rec)


def try_consume_channel_reply(scope_id: str, text: str) -> Optional[str]:
    """Messenger-side consumption: if a confirmation is pending for this scope
    and the text parses as an answer, resolve it and return the ack text to
    send back on the channel. Returns None when the message is NOT an answer
    (it must then flow into the normal agent turn). Never raises.
    """
    try:
        _rec = get_pending(scope_id)
        if not scope_id or _rec is None:
            return None
        # The answer is expected in the language the QUESTION was asked in.
        parsed = parse_reply(text, lang=_lang(_rec.get("username")))
        if parsed is None:
            return None
        answer, name = parsed
        return resolve(scope_id, answer, name).get("ack")
    except Exception as e:
        _log.warning("speaker_confirm: channel reply consumption failed: %s", e)
        return None
