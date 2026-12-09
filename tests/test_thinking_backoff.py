# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The background run stops asking after a "no", and asks a get-to-know question at most once a day.

Before: the ladder ended every run with a question (the forced get-to-know rung plus the
keep-alive), an unanswered question was re-sent up to three times, and a decline changed nothing
about how often the run asked. Measured on a real store: eight declined requests in one account,
four inside three days, and in a second account all twelve newest questions unanswered after
four touches each.

Now (`thinking_mode.ask_backoff`, derived from the request store per account):

- a declined ask, or an unanswered one whose chase is over, starts a back-off of
  `thinking_ask_backoff_hours`, doubled for every further one within seven days, capped at a week;
  an accepted ask resets it;
- while it is active, or while the open question rests, no rung that ASKS runs; the notice and
  offer rungs still do, and a run with nothing left to send ends without another model call;
- the get-to-know question carries its own kind, is never followed up, and goes out at most once
  per `thinking_getto_cooldown_hours`;
- only a proposal (a question with a `proposed_action`) is followed up, by default once.

Every test names the mutation that turns it red."""
from datetime import datetime, timedelta

import pytest

import vaf.core.thinking_mode as tm
import vaf.core.thinking_requests as tr
from vaf.core.platform import Platform

NOW = datetime(2026, 11, 20, 12, 0, 0)
NOW_TS = NOW.timestamp()
H = 3600.0


def _req(kind="", status="asked", age_h=1.0, updated_age_h=None, action=None, followups=0,
         reply=None, run_seq=10, **extra):
    created = (NOW - timedelta(hours=age_h)).isoformat()
    updated = (NOW - timedelta(hours=age_h if updated_age_h is None else updated_age_h)).isoformat()
    r = {"id": f"r{age_h}{kind}{status}", "question": "Q?", "kind": kind or None, "status": status,
         "proposed_action": action, "followups": followups, "user_reply": reply, "run_seq": run_seq,
         "source_note_id": None, "source_todo_id": None, "created_at": created, "updated_at": updated}
    r.update(extra)
    return r


def _bo(reqs, base=24.0, followup_max=1, wait_skip=40.0, seq=10, recent=6):
    return tm._backoff_from(reqs, NOW_TS, base, followup_max, wait_skip,
                            current_run_seq_val=seq, recent_runs=recent)


# ── 1. the window (pure) ──────────────────────────────────────────────────────────────────

def test_one_decline_backs_off_for_the_base_window():
    """MUTATION: drop the back-off entirely (always inactive) -> red."""
    active, reason, until = _bo([_req(status="declined", age_h=1)])
    assert active is True and reason == "declined"
    assert until == pytest.approx(NOW_TS - 1 * H + 24 * H)


def test_three_declines_double_twice():
    """MUTATION: drop the `2 ** (n - 1)` -> the window stays at 24 h and this goes red."""
    reqs = [_req(status="declined", age_h=a) for a in (1, 30, 50)]
    active, _, until = _bo(reqs)
    assert active is True
    assert until == pytest.approx(NOW_TS - 1 * H + 96 * H)


def test_seven_declines_are_capped_at_a_week():
    reqs = [_req(status="declined", age_h=a) for a in (1, 10, 20, 30, 40, 50, 60)]
    _, _, until = _bo(reqs)
    assert until == pytest.approx(NOW_TS - 1 * H + 168 * H)


def test_an_accepted_ask_resets_the_streak():
    """MUTATION: drop the reset on `done` -> the decline from before the yes still counts."""
    reqs = [_req(status="declined", age_h=5), _req(status="done", age_h=6, updated_age_h=2)]
    assert _bo(reqs)[0] is False


def test_a_yes_from_before_the_no_does_not_reset_it():
    reqs = [_req(status="declined", age_h=1), _req(status="done", age_h=9, updated_age_h=8)]
    assert _bo(reqs)[0] is True


def test_negatives_older_than_seven_days_do_not_count():
    reqs = [_req(status="declined", age_h=24 * 8)]
    assert _bo(reqs, base=24 * 30)[0] is False


def test_an_unanswered_ask_counts_only_once_its_chase_is_over():
    fresh = _req(kind="getto", age_h=0.3)                 # 18 minutes: still within wait_skip (40)
    assert _bo([fresh])[0] is False
    stale = _req(kind="getto", age_h=1)
    active, reason, until = _bo([stale])
    assert active is True and reason == "unanswered"
    assert until == pytest.approx(NOW_TS - 1 * H + 24 * H)


def test_a_proposal_is_not_a_negative_before_its_follow_up():
    """A proposal is entitled to one follow-up; counting it as a negative first would suppress
    exactly that follow-up. Once followed up, or outside the follow-up window, it counts."""
    waiting = _req(action="create automation: x", age_h=3, followups=0, run_seq=9)
    assert _bo([waiting])[0] is False
    chased = _req(action="create automation: x", age_h=3, followups=1, run_seq=9)
    assert _bo([chased])[0] is True
    out_of_window = _req(action="create automation: x", age_h=3, followups=0, run_seq=1)
    assert _bo([out_of_window], seq=10, recent=6)[0] is True
    assert _bo([waiting], followup_max=0)[0] is True        # no follow-up configured at all


def test_a_question_without_a_proposal_counts_once_its_chase_is_over():
    assert _bo([_req(kind="", action=None, age_h=2)])[0] is True


def test_a_replied_ask_is_no_negative():
    assert _bo([_req(age_h=2, reply="vielleicht", status="asked")])[0] is False
    assert _bo([_req(age_h=2, status="replied", reply="hm")])[0] is False


@pytest.mark.parametrize("kind", ["relevance", "inbox", "memory_tidy"])
def test_notices_and_offers_never_count(kind):
    """MUTATION: count every kind (`is_ask` -> True) -> red."""
    assert _bo([_req(kind=kind, status="declined", age_h=1)])[0] is False
    assert _bo([_req(kind=kind, status="asked", age_h=5)])[0] is False


def test_note_and_todo_sourced_requests_never_count():
    assert _bo([_req(status="declined", age_h=1, source_note_id="n1")])[0] is False
    assert _bo([_req(status="declined", age_h=1, source_todo_id="t1")])[0] is False


def test_zero_base_turns_the_back_off_off():
    assert _bo([_req(status="declined", age_h=1)], base=0)[0] is False


def test_an_unreadable_store_fails_open(monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("store unavailable")
    monkeypatch.setattr(tr, "list_requests", boom)
    assert tm.ask_backoff("u-err") == (False, "error", 0.0)


# ── 2-4. the run (driven end to end with a scripted model) ────────────────────────────────

SCOPE = "ab12cd34-0000-4000-8000-0000000000b1"


class _Model:
    """The run's agent. `chat_step` records the prompt and plays a model that ALWAYS asks when a
    rung lets it (the worst case for a back-off), otherwise ends the step with thinking_done."""

    instances = []
    grounded_asks = True

    def __init__(self, verbose=False, run_kind=None, config_overrides=None, **kw):
        self.prompts = []
        self.history = [{"role": "system", "content": ""}]
        self.tools = {}
        self._current_username = None
        _Model.instances.append(self)

    def load_model(self):
        pass

    def init_chat(self):
        pass

    def load_session_context(self, sid):
        pass

    def shutdown(self):
        pass

    def _generate_for_classification(self, prompt):
        return "UNCLEAR"

    def chat_step(self, prompt, **kw):
        self.prompts.append(prompt)
        scope = self._current_user_scope_id
        asked = False
        if prompt.startswith(tm._PROMPT_GET_TO_KNOW) or prompt.startswith("You earlier reached out"):
            asked = bool(tm.deliver_tracked_message(scope, "Was machst du gerade am liebsten?"))
        elif prompt.startswith(tm._PROMPT_PROACTIVE) and _Model.grounded_asks:
            fact = "Alice joggt jeden Morgen um sieben im Park"
            tm.add_run_evidence(scope, fact)
            asked = bool(tm.deliver_tracked_message(
                scope, "Soll ich dich jeden Morgen ans Joggen erinnern?",
                proposed_action="create automation: jogging", details=fact))
        if not asked:
            self.history.append({"role": "assistant", "content": "",
                                 "tool_calls": [{"id": "t", "function": {"name": "thinking_done",
                                                                         "arguments": "{}"}}]})


@pytest.fixture
def run(monkeypatch, tmp_path):
    """One real `_thinking_pass` with only the model, the identity lookup and the delivery
    transport replaced. Returns (prompts, backend_lines, new_requests)."""
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path))
    monkeypatch.setenv("VAF_LOG_DIR", str(tmp_path / "logs"))

    from vaf.core.config import Config
    from vaf.core.identity_binding import Identity
    settings = {"memory_enabled": False, "thinking_relevance_enabled": False,
                "thinking_automation_review_enabled": False, "thinking_provider": "inherit",
                "thinking_model": None}
    real_get = Config.get.__func__
    monkeypatch.setattr(Config, "get", classmethod(
        lambda cls, k, d=None: settings[k] if k in settings else real_get(cls, k, d)))

    import vaf.core.agent as agent_mod
    _Model.instances = []
    _Model.grounded_asks = True
    monkeypatch.setattr(agent_mod, "Agent", _Model)
    monkeypatch.setattr(tm, "resolve_scope_identity",
                        lambda scope, role=None: Identity(scope=scope, username="alice", role=None))
    import vaf.core.messaging_connections as mc
    monkeypatch.setattr(mc, "get_messaging_connections", lambda **kw: {})
    monkeypatch.setattr(mc, "send_to_main_messenger", lambda *a, **kw: (False, None))
    monkeypatch.setattr(tm, "emit_message_to_web_ui", lambda *a, **kw: "sid-web")
    monkeypatch.setattr(tm, "_main_agent_busy", lambda scope: False)
    monkeypatch.setattr(tm, "_question_too_similar", lambda scope, msg: False)

    lines = []
    import vaf.core.log_helper as lh
    monkeypatch.setattr(lh, "append_domain_log_always", lambda domain, line, *a, **kw: lines.append(line))

    def _go(store=(), **cfg):
        settings.update(cfg)
        if store:
            tr._save(tr._path(SCOPE), list(store))
        before = {r["id"] for r in tr.list_requests(SCOPE)}
        tm._run_thinking_for_user(SCOPE, "run00001", NOW_TS)
        new = [r for r in tr.list_requests(SCOPE) if r["id"] not in before]
        return _Model.instances[-1].prompts, lines, new

    return _go


def _stored(kind="", status="asked", minutes_ago=60, updated_minutes_ago=None, action=None,
            followups=0, rid="s1", run_seq=0):
    now = datetime.now()
    return {"id": rid, "question": "Frueher gefragt?", "kind": kind or None, "status": status,
            "proposed_action": action, "details": None, "followups": followups, "run_seq": run_seq,
            "user_reply": None, "main_reply": None, "source_note_id": None, "source_todo_id": None,
            "needs_reconfirm": False, "reconfirmed": False,
            "created_at": (now - timedelta(minutes=minutes_ago)).isoformat(),
            "updated_at": (now - timedelta(minutes=updated_minutes_ago if updated_minutes_ago is not None
                                           else minutes_ago)).isoformat()}


def test_without_a_back_off_the_run_still_asks(run):
    """The control: the scripted model asks on the grounded rung."""
    prompts, lines, new = run()
    assert any(p.startswith(tm._PROMPT_PROACTIVE) for p in prompts)
    assert [r.get("kind") for r in new] == [None]
    assert not any("ask back-off active" in ln for ln in lines)


def test_a_fresh_no_silences_every_question_and_the_run_ends_without_a_model_call(run):
    """MUTATION: drop `and not _questions_suppressed` from the grounded branch (or the get-to-know
    gate) -> the scripted model delivers a question and this goes red."""
    prompts, lines, new = run([_stored(status="declined", minutes_ago=90, updated_minutes_ago=60)])
    assert [r for r in new if tr.is_ask(r.get("kind"))] == [], "a question went out during back-off"
    assert prompts == [tm.THINKING_PROMPT], f"model calls after the last rung: {prompts[1:]!r}"
    assert not any(p.startswith(tm._PROMPT_NOTHING_TODO) for p in prompts)
    assert any(ln.startswith("[THINKING] ask back-off active reason=declined until=") for ln in lines)


def test_the_get_to_know_question_is_stamped_with_its_kind(run):
    """The model grounds nothing, so the run reaches the get-to-know rung.
    MUTATION: drop the `set_message_kind(..., KIND_GETTO)` -> red."""
    _Model.grounded_asks = False
    prompts, _, new = run()
    assert any(p.startswith(tm._PROMPT_GET_TO_KNOW) for p in prompts)
    assert [r.get("kind") for r in new] == [tr.KIND_GETTO]


def test_one_get_to_know_question_per_cooldown(run):
    """An ACCEPTED get-to-know question two hours ago: no back-off, only the cooldown stands
    between this run and a second one. MUTATION: delete the cooldown check -> red."""
    _Model.grounded_asks = False
    prompts, _, new = run([_stored(kind="getto", status="done", minutes_ago=120)])
    assert not any(p.startswith(tm._PROMPT_GET_TO_KNOW) for p in prompts)
    assert new == []


def test_an_unanswered_proposal_is_followed_up_once_by_default(run):
    prompts, _, new = run([_stored(action="create automation: jogging", minutes_ago=120)])
    assert any(p.startswith("You earlier reached out") for p in prompts)
    assert tr.get_request(SCOPE, "s1")["followups"] == 1 and new == []


def test_a_configured_zero_means_no_follow_up(run):
    """MUTATION: put the `or 3` fallback back (`int(Config.get(...) or 3)`) -> 0 reads as 3 and
    the follow-up goes out."""
    prompts, _, _ = run([_stored(action="create automation: jogging", minutes_ago=20)],
                        thinking_followup_max=0)
    assert not any(p.startswith("You earlier reached out") for p in prompts)
    assert tr.get_request(SCOPE, "s1")["followups"] == 0


def test_a_rested_topic_silences_the_question_rungs_too(run):
    """The proposal used its follow-up 20 minutes ago (still inside its chase, so no back-off yet):
    the topic rests, and no OTHER question takes its place."""
    prompts, _, new = run([_stored(action="create automation: jogging", minutes_ago=20, followups=1)])
    assert prompts == [tm.THINKING_PROMPT]
    assert new == []


# ── 4. what is followed up (store) ────────────────────────────────────────────────────────

@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path))


def test_only_a_proposal_is_followed_up(store):
    """MUTATION: return requests without a `proposed_action` -> red."""
    s = "u-fu"
    tr.add_request(s, "Wie war dein Wochenende?", run_seq=1)
    assert tr.get_open_proactive_request(s, current_run_seq=1) is None
    p = tr.add_request(s, "Soll ich das einrichten?", run_seq=1, proposed_action="create automation: x")
    assert tr.get_open_proactive_request(s, current_run_seq=1)["id"] == p["id"]


def test_a_get_to_know_question_is_never_followed_up(store):
    """MUTATION: drop the kind filter -> the getto request (with an action, worst case) is picked."""
    s = "u-getto"
    tr.add_request(s, "Was machst du gern?", run_seq=1, kind="getto", proposed_action="x")
    assert tr.get_open_proactive_request(s, current_run_seq=1) is None


def test_the_default_follow_up_count_is_one():
    from vaf.core.config import Config
    assert Config.DEFAULTS["thinking_followup_max"] == 1
    assert Config.DEFAULTS["thinking_ask_backoff_hours"] == 24
    assert Config.DEFAULTS["thinking_getto_cooldown_hours"] == 24
