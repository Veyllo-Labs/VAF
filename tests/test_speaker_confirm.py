# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Speaker-confirmation flow contracts (vaf/core/speaker_confirm.py) plus the
named-profile voice DB (speaker_id named profiles + match_embedding).

Pins the hard rules: the OWNER profile is never modified by any answer; a
named profile is only written from an explicit "no, that's NAME"; one pending
question per scope with cooldown; unparseable messages are NOT consumed (they
must reach the normal agent turn). No sherpa-onnx, no network - embeddings
are synthetic vectors, delivery is mocked.
"""
import json
import time

import numpy as np
import pytest

import vaf.core.speaker_confirm as sc
import vaf.core.speaker_id as sid
from _value_types import assert_conforms


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(sid, "_profiles_root", lambda: tmp_path / "profiles")
    monkeypatch.setattr(sc, "_store_dir", lambda: tmp_path / "pending")
    (tmp_path / "pending").mkdir(parents=True, exist_ok=True)
    from vaf.core.config import Config
    cfg = {"speaker_id_enabled": True, "speaker_id_threshold": 0.60,
           "speaker_id_band": 0.05, "speaker_id_confirmation_enabled": True,
           "default_language": "de"}
    monkeypatch.setattr(Config, "get", classmethod(lambda cls, k, d=None: cfg.get(k, d)))
    # Never touch the real ~/.vaf user identities from tests
    import vaf.auth.user_workspace as uw

    class _NoIdentity:
        def get_user_identity(self):
            return {}
    monkeypatch.setattr(uw, "get_user_workspace", lambda username: _NoIdentity())
    import vaf.core.session as session_mod
    monkeypatch.setattr(session_mod, "get_user_projects_root",
                        lambda scope: tmp_path / "projects" / str(scope)[:8])
    yield


def _unit(dim=8, hot=0):
    v = np.zeros(dim, dtype=np.float32)
    v[hot] = 1.0
    return v


# ---------------------------------------------------------------------------
# Reply parsing
# ---------------------------------------------------------------------------

def test_parse_reply_matrix():
    assert sc.parse_reply("Ja") == ("yes", None)
    assert sc.parse_reply("ja klar, das war ich") == ("yes", None)
    assert sc.parse_reply("Yes") == ("yes", None)
    assert sc.parse_reply("Nein") == ("no", None)
    assert sc.parse_reply("nein, das ist Peter") == ("no", "Peter")
    assert sc.parse_reply("Nein das war Anna") == ("no", "Anna")
    assert sc.parse_reply("no, that's Peter") == ("no", "Peter")
    assert sc.parse_reply("[Voice message, transcribed]: ja") == ("yes", None)
    # NOT confirmation answers - must flow into the normal agent turn
    assert sc.parse_reply("Wie wird das Wetter morgen?") is None
    assert sc.parse_reply("") is None
    assert sc.parse_reply("x" * 200) is None
    assert sc.parse_reply("Jahrelang habe ich gewartet") is None  # 'Ja' word boundary


def test_parse_reply_word_boundary():
    """'Jasmin ist da' must not count as 'ja'."""
    assert sc.parse_reply("Jasmin ist da") is None
    assert sc.parse_reply("Neinhorn") is None


# ---------------------------------------------------------------------------
# Named-profile voice DB (speaker_id)
# ---------------------------------------------------------------------------

def test_named_profile_save_merge_and_match():
    scope = "scope-a"
    peter = _unit(hot=1)
    meta = sid.save_named_profile(scope, "Peter", peter, 2.0)
    assert meta["display_name"] == "Peter" and meta["samples"] == 1
    # Merge a second sample: still unit-normalized, samples counted
    meta2 = sid.save_named_profile(scope, "Peter", _unit(hot=1), 3.0)
    assert meta2["samples"] == 2
    assert meta2["net_speech_seconds"] == pytest.approx(5.0)
    profiles = sid.load_named_profiles(scope)
    assert len(profiles) == 1
    assert np.linalg.norm(profiles[0]["centroid"]) == pytest.approx(1.0, abs=1e-5)

    owner = _unit(hot=0)
    # A voice matching Peter: owner-cosine 0 -> "other" -> named match
    res = sid.match_embedding(peter, owner, profiles)
    assert res["label"] == "named" and res["name"] == "Peter"
    assert sid.label_prefix(res) == "[Peter]: "
    # The owner still wins as "self"
    assert sid.match_embedding(owner, owner, profiles)["label"] == "self"
    # An unknown third voice stays "other"
    res3 = sid.match_embedding(_unit(hot=2), owner, profiles)
    assert res3["label"] == "other" and "name" not in res3


def test_unsure_is_never_upgraded_to_named():
    """The unsure band must stay the confirmation trigger, even if a named
    profile would match - identity claims need the owner's confirmation."""
    owner = _unit(hot=0)
    v = (0.58 * owner + np.sqrt(1 - 0.58 ** 2) * _unit(hot=1)).astype(np.float32)
    profiles = [{"key": "peter", "meta": {"display_name": "Peter"}, "centroid": _unit(hot=1)}]
    res = sid.match_embedding(v, owner, profiles)
    assert res["label"] == "unsure"


def test_named_profiles_are_scope_isolated():
    sid.save_named_profile("scope-a", "Peter", _unit(hot=1), 2.0)
    assert sid.load_named_profiles("scope-b") == []
    assert sid.list_named_profiles("scope-a")[0]["display_name"] == "Peter"
    assert sid.delete_named_profile("scope-a", "Peter") is True
    assert sid.load_named_profiles("scope-a") == []


# ---------------------------------------------------------------------------
# Pending lifecycle
# ---------------------------------------------------------------------------

def _request(monkeypatch, scope="scope-a", messenger_ok=False):
    sent = {}
    def fake_send(scope_id, username, text, file_path=None, record=True):
        sent["text"], sent["file"] = text, file_path
        return (messenger_ok, "telegram" if messenger_ok else None)
    import vaf.core.messaging_connections as mc
    monkeypatch.setattr(mc, "send_to_main_messenger", fake_send)
    emitted = {}
    monkeypatch.setattr(sc, "_emit_web_card", lambda rec, q: emitted.update(rec=rec, q=q))
    rec = sc.maybe_request_confirmation(
        scope, "admin", b"\x00" * 400,
        {"label": "unsure", "score": 0.57}, session_id="s1")
    return rec, sent, emitted


def test_the_web_card_keeps_its_value_types(monkeypatch):
    """The card the web UI gets (`speaker_confirm_pending`), built from a real pending record,
    keeps the value types its fields declare (tests/_value_types.py), and so does a record
    without a score: `score` is a number or null. MUTATION: `"score": str(rec.get("score"))` in
    `_emit_web_card` - red."""
    import vaf.core.agent_events as agent_events
    import vaf.core.messaging_connections as mc
    monkeypatch.setattr(mc, "send_to_main_messenger", lambda *a, **k: (False, None))
    cards = []
    monkeypatch.setattr(agent_events, "announce_to_account",
                        lambda scope, kind, data=None: cards.append((kind, data)))
    rec = sc.maybe_request_confirmation("scope-a", "admin", b"\x00" * 400,
                                        {"label": "unsure", "score": 0.57}, session_id="s1")
    assert rec is not None and [kind for kind, _ in cards] == ["speaker_confirm_pending"]
    sc._emit_web_card({**rec, "score": None}, "Was that you?")
    assert len(cards) == 2 and cards[1][1]["score"] is None
    for kind, data in cards:
        assert_conforms(data, kind)


def test_request_and_resolve_yes_never_touches_owner_profile(monkeypatch, tmp_path):
    # Enrolled owner profile on disk
    sid._save_profile("scope-a", "Alice", _unit(hot=0), 25.0, 5)
    before = (sid._profile_dir("scope-a") / "centroid.npy").read_bytes()

    rec, sent, emitted = _request(monkeypatch)
    assert rec is not None and rec["channel"] == "web"
    assert emitted["rec"]["id"] == rec["id"]     # web card, messenger not reachable
    assert sc.get_pending("scope-a") is not None

    res = sc.resolve("scope-a", "yes", confirm_id=rec["id"])
    assert res["ok"] and res["outcome"] == "self"
    assert sc.get_pending("scope-a") is None
    # HARD RULE: owner profile byte-identical after a "yes"
    assert (sid._profile_dir("scope-a") / "centroid.npy").read_bytes() == before
    # Segment audio cleaned up
    assert not any((tmp_path / "projects").rglob("*.wav"))


def test_resolve_no_with_name_creates_named_profile(monkeypatch):
    rec, _, _ = _request(monkeypatch)
    monkeypatch.setattr(sid, "embed_wav",
                        lambda wav: {"embedding": _unit(hot=3), "net_seconds": 2.5})
    res = sc.resolve("scope-a", "no", "Peter", confirm_id=rec["id"])
    assert res["ok"] and res["outcome"] == "named"
    profs = sid.load_named_profiles("scope-a")
    assert len(profs) == 1 and profs[0]["meta"]["display_name"] == "Peter"


def test_one_pending_and_cooldown(monkeypatch):
    rec1, _, _ = _request(monkeypatch)
    assert rec1 is not None
    # Second unsure while pending -> no new question
    assert _request(monkeypatch)[0] is None
    sc.resolve("scope-a", "no", confirm_id=rec1["id"])
    # Cooldown active right after -> still no new question
    assert _request(monkeypatch)[0] is None


def test_messenger_channel_preferred(monkeypatch):
    rec, sent, emitted = _request(monkeypatch, messenger_ok=True)
    assert rec["channel"] == "telegram"
    assert "Score" in sent["text"] or "score" in sent["text"]
    assert sent["file"] and sent["file"].endswith(".wav")
    assert not emitted  # no web card when the messenger delivered


# ---------------------------------------------------------------------------
# Variante B: identity-claim (spoofing) path + restrained unsure path
# ---------------------------------------------------------------------------

def _ask(monkeypatch, score_result, transcript="", owner_name="", scope="scope-a"):
    """Drive maybe_request_confirmation with an explicit label/transcript/owner_name
    (web-card lane). Returns (rec, emitted_question)."""
    import vaf.core.messaging_connections as mc
    monkeypatch.setattr(mc, "send_to_main_messenger",
                        lambda *a, **k: (False, None))       # force web card
    cap = {}
    monkeypatch.setattr(sc, "_emit_web_card", lambda rec, q: cap.update(q=q))
    rec = sc.maybe_request_confirmation(scope, "admin", b"\x00" * 400, score_result,
                                        session_id="s1", transcript=transcript,
                                        owner_name=owner_name)
    return rec, cap.get("q", "")


def test_claims_to_be_owner_detector():
    assert sc.claims_to_be_owner("ich bin Alice", "Alice") is True
    assert sc.claims_to_be_owner("[anderer_Sprecher]: das ist Alice", "Alice") is True
    assert sc.claims_to_be_owner("this is Alice speaking", "Alice") is True
    assert sc.claims_to_be_owner("ich bin nicht Alice", "Alice") is False   # negation, no match
    assert sc.claims_to_be_owner("wie ist das wetter", "Alice") is False
    assert sc.claims_to_be_owner("ich bin Alice", "Ich") is False          # placeholder name


def test_claim_by_non_owner_fires_spoofing_question(monkeypatch):
    """A non-owner voice (label 'other', NOT unsure) that CLAIMS to be the owner
    triggers a confirmation with the spoofing question - so the real owner decides."""
    rec, q = _ask(monkeypatch, {"label": "other", "score": 0.12},
                  transcript="ja hallo, ich bin Alice", owner_name="Alice")
    assert rec is not None and rec["kind"] == "claim"
    assert "als du ausgegeben" in q.lower()        # the claim-specific question


def test_non_owner_without_claim_does_not_fire(monkeypatch):
    """A non-owner voice with no identity claim and not 'unsure' -> no question. This
    is what removes the every-unsure nagging: plain other-speaker talk is left alone."""
    rec, _ = _ask(monkeypatch, {"label": "other", "score": 0.12},
                  transcript="schoenes wetter heute", owner_name="Alice")
    assert rec is None


def test_verified_owner_is_never_asked_even_with_claim(monkeypatch):
    rec, _ = _ask(monkeypatch, {"label": "self", "score": 0.9},
                  transcript="ich bin Alice", owner_name="Alice")
    assert rec is None


def test_unsure_without_claim_still_fires_plain_question(monkeypatch):
    """The restrained unsure path survives (adaptive reclaim): a borderline own voice
    with no claim still asks, but with the plain 'was that you?' question."""
    rec, q = _ask(monkeypatch, {"label": "unsure", "score": 0.57},
                  transcript="mach mal das licht an", owner_name="Alice")
    assert rec is not None and rec["kind"] == "unsure"
    assert "als du ausgegeben" not in q.lower()    # NOT the spoofing question


def test_channel_reply_consumption(monkeypatch):
    rec, _, _ = _request(monkeypatch)
    # Unrelated message: NOT consumed
    assert sc.try_consume_channel_reply("scope-a", "Wie ist das Wetter?") is None
    assert sc.get_pending("scope-a") is not None
    # Wrong scope: NOT consumed
    assert sc.try_consume_channel_reply("scope-b", "Ja") is None
    # Owner answers on the channel
    ack = sc.try_consume_channel_reply("scope-a", "Ja")
    assert ack and "unveraendert" in ack
    assert sc.get_pending("scope-a") is None


def test_question_language_from_user_identity(monkeypatch):
    """Live bug: the Telegram question was always English although the user's
    identity says preferred_language 'de' (the global config key is unset)."""
    import vaf.auth.user_workspace as uw

    class _WS:
        def __init__(self, pref):
            self._pref = pref
        def get_user_identity(self):
            return {"preferred_language": self._pref}

    monkeypatch.setattr(uw, "get_user_workspace", lambda username: _WS("de"))
    # Config 'language' unset (the _isolated fixture cfg has 'de', so drop it)
    from vaf.core.config import Config
    monkeypatch.setattr(Config, "get", classmethod(
        lambda cls, k, d=None: {"speaker_id_enabled": True,
                                "speaker_id_confirmation_enabled": True}.get(k, d)))
    assert sc._lang("Alice") == "de"
    monkeypatch.setattr(uw, "get_user_workspace", lambda username: _WS("tr"))
    assert sc._lang("Alice") == "tr"  # raw code - the VOCAB BOOK resolves it
    assert sc._lang(None) == "en"    # no identity, config unset -> en
    # Vocab gap: languages without an entry fall back to the English phrasing
    from vaf.core import vocab
    assert vocab.pick("speaker_confirm_yes", "tr") == vocab.pick("speaker_confirm_yes", "en")
    assert vocab.pick("speaker_confirm_yes", "de") != vocab.pick("speaker_confirm_yes", "en")


def test_expired_pending_resolves_gracefully(monkeypatch):
    rec, _, _ = _request(monkeypatch)
    p = sc._pending_path("scope-a")
    old = json.loads(p.read_text())
    old["created_at"] = time.time() - 2 * sc._PENDING_TTL_SECONDS
    p.write_text(json.dumps(old))
    res = sc.resolve("scope-a", "yes")
    assert res["ok"] is False and res["outcome"] == "expired"


def test_a_natural_german_affirmation_is_a_yes():
    """Live drop 2026-08-12: the agent asked "did you mean me?", the answer was
    "Natuerlich, meinte ich dich." - twice - and parse_reply returned None, so the
    recovery branch had no verdict and the answer to the agent's own question fell
    through as side-talk silence. Leading affirmations must parse; a sentence merely
    CONTAINING the word must not be consumed as a confirmation."""
    from vaf.core.speaker_confirm import parse_reply

    assert parse_reply("Natürlich, meinte ich dich.") == ("yes", None)
    assert parse_reply("Klar!") == ("yes", None)
    assert parse_reply("Of course I meant you") == ("yes", None)
    assert parse_reply("Das ist natürlich Unsinn") is None
    assert parse_reply("Ich bin sicher, dass es regnet") is None


def test_confirmations_come_from_the_vocab_book_in_many_languages():
    """The lexicon lives in the vocabulary book (confirm_yes/confirm_no, generated like
    addressee_check), not in a hardcoded regex: a French or Turkish owner answering the
    agent's own question must parse, exactly like the German one whose drop started
    this. Mutation: stop loading the vocab in _confirm_lexicon - these turn None.

    Deliberate contract change (recorded, not loosened): the answer is now parsed in
    the language the QUESTION was asked in, so each case names its language. The
    union of all languages was withdrawn because short affirmations collide across
    them - see test_a_foreign_yes_word_never_confirms_in_another_language."""
    import vaf.core.speaker_confirm as sc

    sc._confirm_words = None
    assert sc.parse_reply("Bien sûr", lang="fr") == ("yes", None)
    assert sc.parse_reply("Tabii ki", lang="tr") == ("yes", None)
    assert sc.parse_reply("Auf keinen Fall", lang="de") == ("no", None)


def test_a_foreign_yes_word_never_confirms_in_another_language(monkeypatch):
    """The lexicon is scoped to the language the question was asked in, plus
    English. Measured before this existed: "da" is yes in Romanian and Serbian,
    so the German sentence "Da kommt der Bus." answered a pending "was that
    you?" with YES - and a yes relabels the voice segment AND feeds the owner's
    profile as an adaptive sample. Mutation: build the lexicon from all
    languages again - red."""
    assert sc.parse_reply("Da kommt der Bus.", lang="de") is None
    assert sc.parse_reply("Da drueben steht er", lang="de") is None
    # ... while the languages that own the word keep it
    assert sc.parse_reply("Da, to sam bio ja", lang="sr") == ("yes", None)
    # the language's own words still work, and English rides along everywhere
    assert sc.parse_reply("Ja, das war ich", lang="de") == ("yes", None)
    assert sc.parse_reply("yes", lang="de") == ("yes", None)
    assert sc.parse_reply("no, that was Alice", lang="de") == ("no", "Alice")


def test_an_answer_typed_without_umlauts_still_counts():
    """A confirmation is often TYPED on a messenger, where umlauts are dropped.
    The word list carries only the correct spelling, so "natuerlich" matched
    nothing while _leading_word_match's own docstring claimed it did.
    Mutation: remove the fold - red."""
    assert sc.parse_reply("Natuerlich, meinte ich dich", lang="de") == ("yes", None)
    assert sc.parse_reply("Natürlich, meinte ich dich", lang="de") == ("yes", None)
    assert sc.parse_reply("Selbstverstaendlich", lang="de") == ("yes", None)
    # the leading-only contract is unchanged by the fold
    assert sc.parse_reply("Das ist natuerlich Unsinn", lang="de") is None


def test_the_umlaut_fold_works_in_both_directions():
    """Two mechanisms, one per direction, and each needs its own case or a
    mutation stays green (measured: removing the input fold left the test above
    passing, because the lexicon also carries the folded spelling).
    - word list has the umlaut, user typed none: the LIST's folded variant.
    - word list has none, user typed the umlaut: the INPUT fold.
    Mutation: drop either one - the matching half turns red."""
    assert sc._leading_word_match("natuerlich, meinte ich dich", ("natürlich",)) is False, \
        "raw comparison: this is what the folded list entry exists for"
    assert sc._leading_word_match("natürlich, meinte ich dich", ("natuerlich",)) is True, \
        "input fold missing: an umlaut answer cannot reach an ASCII word list"
    # and the fold never widens a match past the word boundary
    assert sc._leading_word_match("natuerlicherweise schon", ("natürlich",)) is False
