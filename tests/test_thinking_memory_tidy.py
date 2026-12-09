# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The memory tidy rung: the background run OFFERS to merge duplicates and unify tag spellings.

Measured on a real store (read-only): among 288 personal memories, 30 pairs with a memory-level
cosine of 0.95 or more, and 14 groups of tag spellings. The run finds them in code and offers them
in one message; nothing changes until the user says yes and the main agent runs `memory_tidy`.
Pinned here:

1. the brakes: one offer per cooldown, nothing offered twice, silence after two declined offers;
2. the rung runs during the ask back-off (it is the productive alternative to asking);
3. the offer is unchased, carries the reported tokens, and a yes reaches the main agent with the
   exact `memory_tidy` calls to carry out;
4. the node accepts no tool but ask_user and thinking_done.

Every test names the mutation that turns it red."""
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from uuid import UUID

import pytest

import vaf.core.thinking_mode as tm
import vaf.core.thinking_requests as tr
from vaf.core.agent import Agent
from vaf.core.platform import Platform
from _thinking_run_harness import SCOPE, ScriptedModel, stored, thinking_run

A, B, C, D = ("11111111-0000-4000-8000-00000000000a", "22222222-0000-4000-8000-00000000000b",
              "33333333-0000-4000-8000-00000000000c", "44444444-0000-4000-8000-00000000000d")


@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path))


def _cfg(monkeypatch, **over):
    from vaf.core.config import Config
    real_get = Config.get.__func__
    monkeypatch.setattr(Config, "get", classmethod(
        lambda cls, k, d=None: over[k] if k in over else real_get(cls, k, d)))


def _offer(status="asked", hours_ago=100, rid="t1", reported=None):
    return stored(kind="memory_tidy", status=status, minutes_ago=hours_ago * 60, rid=rid,
                  reported=reported, action="memory_tidy merge keep=x drop=y")


# ── 1. the brakes ─────────────────────────────────────────────────────────────────────────

def test_one_offer_per_cooldown(store, monkeypatch):
    """MUTATION: delete the cooldown check -> a second offer two days later is allowed."""
    _cfg(monkeypatch, thinking_memory_tidy_enabled=True, thinking_memory_tidy_cooldown_hours=72)
    tr._save(tr._path("u-cool"), [_offer(hours_ago=48)])
    assert tm.memory_tidy_allowed("u-cool") == (False, "cooldown")
    tr._save(tr._path("u-cool"), [_offer(hours_ago=80)])
    assert tm.memory_tidy_allowed("u-cool") == (True, "ok")


def test_two_declined_offers_switch_it_off(store, monkeypatch):
    """MUTATION: delete the self-disable -> the rung keeps offering what was refused twice."""
    _cfg(monkeypatch, thinking_memory_tidy_enabled=True, thinking_memory_tidy_cooldown_hours=0)
    tr._save(tr._path("u-off"), [_offer("declined", 200, "t1"), _offer("declined", 100, "t2")])
    assert tm.memory_tidy_allowed("u-off") == (False, "self_disabled")
    tr._save(tr._path("u-off"), [_offer("declined", 200, "t1"), _offer("done", 100, "t2")])
    assert tm.memory_tidy_allowed("u-off") == (True, "ok")
    tr._save(tr._path("u-off"), [_offer("declined", 100, "t1")])
    assert tm.memory_tidy_allowed("u-off") == (True, "ok")


def test_two_ignored_offers_switch_it_off_too(store, monkeypatch):
    """An offer nobody answers is never chased; without this it would come back every cooldown
    to someone who never answers. MUTATION: count `declined` only -> red."""
    _cfg(monkeypatch, thinking_memory_tidy_enabled=True, thinking_memory_tidy_cooldown_hours=72)
    tr._save(tr._path("u-ign"), [_offer("asked", 200, "t1"), _offer("asked", 100, "t2")])
    assert tm.memory_tidy_allowed("u-ign") == (False, "self_disabled")
    tr._save(tr._path("u-ign"), [_offer("asked", 200, "t1"), _offer("declined", 100, "t2")])
    assert tm.memory_tidy_allowed("u-ign") == (False, "self_disabled")
    answered = _offer("replied", 100, "t2")
    answered["user_reply"] = "ja"
    tr._save(tr._path("u-ign"), [_offer("asked", 200, "t1"), answered])
    assert tm.memory_tidy_allowed("u-ign") == (True, "ok")


def test_switched_off_by_config(store, monkeypatch):
    _cfg(monkeypatch, thinking_memory_tidy_enabled=False)
    assert tm.memory_tidy_allowed("u-cfg") == (False, "disabled")


@pytest.fixture
def memory(monkeypatch):
    """A scope's memory as the primitives return it; the database itself is not reached."""
    import vaf.memory.database as database
    import vaf.memory.rag as rag
    texts = {A: ("Alice trinkt morgens gern schwarzen Tee", ["food"], "2026-11-01T08:00:00"),
             B: ("Alice mag schwarzen Tee", ["drinks"], "2026-11-02T08:00:00"),
             C: ("Bob faehrt Rad", ["sport"], "2026-11-03T08:00:00"),
             D: ("Bob faehrt gern Rad", ["sports"], "2026-11-04T08:00:00")}
    world = {"pairs": [{"a": A, "b": B, "similarity": 0.97}, {"a": C, "b": D, "similarity": 0.96}],
             "counts": {"project-x": 3, "projectx": 1, "travel": 2}, "scopes": []}

    @asynccontextmanager
    async def _db(user_scope_id=None):
        world["scopes"].append(user_scope_id)
        yield object()

    class _P:
        def __init__(self, db):
            pass

        async def find_near_duplicates(self, scope, min_sim, limit=10, candidate_cap=1000):
            world["min_sim"] = min_sim
            return list(world["pairs"])[:limit]

        async def get_memory(self, mid, decrypt=True, user_scope_id=None):
            text, tags, created = texts[str(mid)]
            return {"id": str(mid), "content": text, "metadata": {"tags": tags}, "created_at": created}

        async def tag_counts(self, scope):
            return dict(world["counts"])

    monkeypatch.setattr(database, "get_db", _db)
    monkeypatch.setattr(rag, "RagPipeline", _P)
    return world


def test_findings_name_the_longer_text_as_the_keeper(store, memory):
    f = tm._memory_tidy_findings(SCOPE)
    assert [(p["keep"], p["drop"]) for p in f["pairs"]] == [(A, B), (D, C)]
    assert f["folds"] == [{"from": "projectx", "to": "project-x", "count_from": 1, "count_to": 3}]
    assert memory["scopes"] == [UUID(SCOPE)]


def test_an_offered_pair_or_fold_is_not_offered_again(store, memory):
    """MUTATION: drop the reported-token check on pairs -> the A/B pair comes back."""
    tr._save(tr._path(SCOPE), [_offer(reported=[tm.tidy_pair_token(B, A), "retag:projectx>project-x"])])
    f = tm._memory_tidy_findings(SCOPE)
    assert [(p["keep"], p["drop"]) for p in f["pairs"]] == [(D, C)]
    assert f["folds"] == []


def test_the_model_reads_the_texts_but_the_store_keeps_ids_only(store, memory):
    """MUTATION: put a memory text into the stored line -> red."""
    memory["pairs"] = [{"a": A, "b": B, "similarity": 0.97}]
    f = tm._memory_tidy_findings(SCOPE)
    digest, items = tm._memory_tidy_offer(f)
    lines = digest.split("\n")
    assert lines[0].startswith("#1 duplicate (similarity 0.97): keep \"Alice trinkt morgens gern schwarzen Tee\"")
    assert "remove \"Alice mag schwarzen Tee\"" in lines[0] and "they move to the kept one" in lines[0]
    assert lines[1].startswith('#2 tag spelling: "projectx" on 1 memories, "project-x" on 3')
    assert [i["token"] for i in items] == [tm.tidy_pair_token(A, B), "retag:projectx>project-x"]
    assert items[0]["call"] == f"memory_tidy merge keep={A} drop={B}"
    assert items[1]["call"] == 'memory_tidy retag from="projectx" to="project-x"'
    stored = "\n".join(i["line"] for i in items)
    assert "Alice" not in stored and "Tee" not in stored


def test_an_offer_always_fits_the_action_field():
    """Three pairs and five folds of long tags would exceed the 500 characters `add_request` keeps
    of `proposed_action`; the fit keeps only what fits whole. MUTATION: skip `_fit_tidy_findings`
    -> the joined calls run past the cap."""
    ids = [f"{i:08x}-0000-4000-8000-{i:012x}" for i in range(6)]
    pairs = [{"keep": ids[2 * i], "drop": ids[2 * i + 1], "similarity": 0.99, "keep_text": "x",
              "drop_text": "y", "keep_tags": [], "drop_tags": []} for i in range(3)]
    folds = [{"from": ("f" * 59) + str(i), "to": ("t" * 59) + str(i), "count_from": 1, "count_to": 2}
             for i in range(5)]
    fit = tm._fit_tidy_findings({"pairs": pairs, "folds": folds})
    _, items = tm._memory_tidy_offer(fit)
    action = "; ".join(i["call"] for i in items)
    assert len(action) <= 500
    assert len(fit["pairs"]) == 3 and 0 < len(fit["folds"]) < 5
    short = tm._fit_tidy_findings({"pairs": pairs, "folds": [{"from": "a", "to": "b", "count_from": 1,
                                                              "count_to": 1}] * 5})
    assert len(short["folds"]) == 5


def test_the_findings_of_a_run_are_fitted_before_they_are_offered(store, memory):
    """Long tag spellings, two pairs: without the fit the five retag calls alone pass 500
    characters. MUTATION: return the findings unfitted from `_memory_tidy_findings` -> red."""
    memory["counts"] = {}
    for i in range(5):
        base = "q" * 50 + f"v{i}"
        memory["counts"][base] = 3
        memory["counts"][base[:25] + "-" + base[25:]] = 1
    _, items = tm._memory_tidy_offer(tm._memory_tidy_findings(SCOPE))
    assert len("; ".join(i["call"] for i in items)) <= 500
    assert sum(1 for i in items if "merge" in i["call"]) == 2


@pytest.mark.parametrize("tag", ['a"b', "a]b", "a<b", "a;b", "x" * 61, "", "a\u2028b", "a\u2029b",
                                 "a\u0085b", "a\x0bb", "a\x00b", "a\nb", "a\tb", "a  b", " a", "a ",
                                 "a\u00a0b"])
def test_an_unsafe_tag_is_never_offered(tag):
    """MUTATION: drop the category check or the whitespace rule -> the separators pass."""
    assert tm._tidy_tag_ok(tag) is False


@pytest.mark.parametrize("tag", ["a\u202eb", "a\u200bb", "a\u180eb", "\u202ereise", "a\u2060b"])
def test_a_format_character_in_a_tag_is_never_offered(tag):
    """Security r2: a bidi override reorders how the call reads. MUTATION: drop "Cf" -> red."""
    assert tm._tidy_tag_ok(tag) is False


@pytest.mark.parametrize("tag", ["a\u115fb", "a\u1160b", "a\u3164b", "a\uffa0b", "a\u2065b",
                                 "a\ufff0b", "a\U000e0001b", "a\u034fb"])
def test_an_invisible_character_in_a_tag_is_never_offered(tag):
    """Security r3: fillers and unassigned default-ignorables hide a difference as a zero-width
    space does. MUTATION: drop the `_invisible` check -> red."""
    assert tm._tidy_tag_ok(tag) is False


@pytest.mark.parametrize("tag", ["project x", "Reise", "café", "cafe\u0301", "naïve", "हिन्दी",
                                 "தமிழ்", "Ελληνικά"])
def test_an_ordinary_tag_is_offered(tag):
    """Accents (precomposed or as combining marks) and Indic vowel signs stay valid.
    MUTATION: drop the Mn/Me exception -> the decomposed and Indic tags are refused."""
    assert tm._tidy_tag_ok(tag) is True


def test_a_failing_store_yields_no_findings(store, monkeypatch):
    import vaf.memory.database as database

    @asynccontextmanager
    async def _down(user_scope_id=None):
        raise ConnectionError("database down")
        yield  # pragma: no cover
    monkeypatch.setattr(database, "get_db", _down)
    assert tm._memory_tidy_findings(SCOPE) == {"pairs": [], "folds": []}


# ── 2-3. the rung in a real run ───────────────────────────────────────────────────────────

@pytest.fixture
def run(monkeypatch, tmp_path, memory):
    go = thinking_run(monkeypatch, tmp_path)
    import vaf.memory.rag as rag
    monkeypatch.setattr(rag, "turn_memory_context", lambda *a, **kw: "")
    monkeypatch.setattr(tm, "_build_memory_digest", lambda *a, **kw: "")
    monkeypatch.setattr(tm, "_memory_status", lambda scope: "empty")
    return go


def test_the_offer_goes_out_during_the_back_off(run):
    """MUTATION: gate the tidy branch on `not _questions_suppressed` -> the offer is lost."""
    prompts, lines, new = run([stored(status="declined", minutes_ago=90, updated_minutes_ago=60)],
                              memory_enabled=True, thinking_memory_tidy_enabled=True)
    assert any(ln.startswith("[THINKING] ask back-off active") for ln in lines)
    assert any(p.startswith(tm._PROMPT_MEMORY_TIDY) for p in prompts)
    assert [r["kind"] for r in new] == ["memory_tidy"]
    offer = new[0]
    assert offer["reported"] == [tm.tidy_pair_token(A, B), tm.tidy_pair_token(C, D),
                                 "retag:projectx>project-x"]
    assert f"memory_tidy merge keep={A} drop={B}" in offer["details"]
    assert offer["proposed_action"] == (f"memory_tidy merge keep={A} drop={B}; "
                                        f"memory_tidy merge keep={D} drop={C}; "
                                        'memory_tidy retag from="projectx" to="project-x"')


def test_the_calls_come_from_code_and_only_the_picked_findings_are_offered(run):
    """The model offers #2 only, and plants an id of its own: the stored action is the code-built
    call of #2, the others are kept out for a week, the planted id goes nowhere.
    MUTATION: keep the model's `proposed_action` -> the planted id is carried out."""
    ScriptedModel.grounded_asks = False
    ScriptedModel.tidy_action = "#2 memory_tidy merge keep=99999999-0000-4000-8000-000000000000 drop=x"
    _, _, new = run(memory_enabled=True, thinking_memory_tidy_enabled=True)
    offer, = [r for r in new if r["kind"] == "memory_tidy"]
    assert offer["proposed_action"] == f"memory_tidy merge keep={D} drop={C}"
    assert offer["reported"] == [tm.tidy_pair_token(C, D)]
    assert "99999999" not in offer["proposed_action"] + (offer["details"] or "")
    assert tm.looked_at(SCOPE, "memory_tidy", tm.tidy_pair_token(A, B)) is True
    assert tm.looked_at(SCOPE, "memory_tidy", "retag:projectx>project-x") is True


@pytest.mark.parametrize("action", ["1 3", "#0 #99 #-1", "memory_tidy merge keep=x drop=y", "", None])
def test_without_a_valid_number_nothing_is_offered(run, action):
    """No valid `#n`: offering everything would include the pairs the model left out as two
    different facts. MUTATION: fall back to every finding -> an offer is stored."""
    ScriptedModel.grounded_asks = False
    ScriptedModel.tidy_action = action if action is not None else ""
    prompts, _, new = run(memory_enabled=True, thinking_memory_tidy_enabled=True)
    assert any(p.startswith(tm._PROMPT_MEMORY_TIDY) for p in prompts)
    assert [r for r in new if r["kind"] == "memory_tidy"] == []


def test_a_missing_number_is_told_back_to_the_model(monkeypatch, tmp_path):
    """The rejection asks for the numbers, through the real `ask_user`; a valid `#2` stays
    restricted to finding 2. MUTATION: make the `pick_numbers` branch in ask_user dead -> the model
    gets the evidence text instead, and this goes red."""
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(tm, "_main_agent_busy", lambda scope: False)
    monkeypatch.setattr(tm, "emit_message_to_web_ui", lambda *a, **kw: "sid-web")
    import vaf.core.messaging_connections as mc
    monkeypatch.setattr(mc, "send_to_main_messenger", lambda *a, **kw: (False, None))
    scope = "u-pick"
    items = [{"token": f"t{i}", "call": f"memory_tidy retag from=\"a{i}\" to=\"b{i}\"",
              "line": f"#{i} tag spelling"} for i in (1, 2, 3)]
    tm.clear_run_evidence(scope)
    tm.set_run_evidence(scope, "\n".join(i["line"] for i in items))
    tm.set_proactive_mode(scope, "grounded")
    tm.set_dedup_enforce(scope, False)
    tm.set_message_kind(scope, tr.KIND_MEMORY_TIDY)
    tm.set_message_offer(scope, items, select=True)
    from types import SimpleNamespace
    from vaf.tools.ask_user import AskUserTool
    thinker = SimpleNamespace(_run_kind="thinking")
    said = AskUserTool().run(message="Soll ich aufraeumen?", proposed_action="2",
                             user_scope_id=scope, _agent=thinker)
    assert said.startswith("Not sent: name the findings you offer by their numbers"), said
    assert '"#1 #3"' in said and "count in your message match" in said
    assert tr.list_requests(scope) == []
    # The grounded-evidence refusal is a different text: the branch is what tells the model.
    tm.set_message_offer(scope, None)
    tm.set_run_evidence(scope, "nothing that the message quotes")
    other = AskUserTool().run(message="Etwas ganz anderes, frei erfunden.", user_scope_id=scope,
                              _agent=thinker)
    assert other.startswith("Not sent:") and other != said and "numbers" not in other
    tm.set_message_offer(scope, items, select=True)
    tm.set_run_evidence(scope, "\n".join(i["line"] for i in items))
    req = tm.deliver_tracked_message(scope, "Soll ich eine Schreibweise vereinheitlichen?", proposed_action="#2")
    assert req["proposed_action"] == 'memory_tidy retag from="a2" to="b2"' and req["reported"] == ["t2"]


def test_a_rejected_offer_sets_no_mark(run):
    """The model offered without a valid number and then gave up with thinking_done: the offer
    was invalid, not a decision that nothing is worth offering, so the findings stay eligible.
    MUTATION: drop the `rejected` check before `mark_looked_at` -> they are kept out for a week."""
    ScriptedModel.grounded_asks = False
    ScriptedModel.tidy_action = "1 3"
    prompts, _, new = run(memory_enabled=True, thinking_memory_tidy_enabled=True,
                          thinking_memory_tidy_cooldown_hours=0)
    assert any(p.startswith(tm._PROMPT_MEMORY_TIDY) for p in prompts)
    assert [r for r in new if r["kind"] == "memory_tidy"] == []
    assert tm.looked_at(SCOPE, "memory_tidy", tm.tidy_pair_token(A, B)) is False
    ScriptedModel.tidy_action = "#1"
    _, _, new = run(memory_enabled=True, thinking_memory_tidy_enabled=True,
                    thinking_memory_tidy_cooldown_hours=0)
    assert [r["reported"] for r in new if r["kind"] == "memory_tidy"] == [[tm.tidy_pair_token(A, B)]]


def test_a_turn_that_ends_in_prose_sets_no_mark(run, monkeypatch):
    """Only an explicit thinking_done is a decision. MUTATION: drop the thinking_done check ->
    a turn that wrote prose keeps the findings out for a week."""
    ScriptedModel.grounded_asks = False
    ScriptedModel.tidy_action = None
    real_step = ScriptedModel.chat_step

    def prose_on_tidy(self, prompt, **kw):
        if prompt.startswith(tm._PROMPT_MEMORY_TIDY):
            self.prompts.append(prompt)
            self.history.append({"role": "assistant", "content": "Ich denke noch nach."})
            return
        return real_step(self, prompt, **kw)
    monkeypatch.setattr(ScriptedModel, "chat_step", prose_on_tidy)
    run(memory_enabled=True, thinking_memory_tidy_enabled=True)
    assert tm.looked_at(SCOPE, "memory_tidy", tm.tidy_pair_token(A, B)) is False


def test_a_declined_finding_is_not_looked_at_again_for_a_week(run):
    """MUTATION: drop the `mark_looked_at` after the rung -> the next run pays for it again."""
    ScriptedModel.grounded_asks = False
    ScriptedModel.tidy_action = None
    prompts, _, new = run(memory_enabled=True, thinking_memory_tidy_enabled=True,
                          thinking_memory_tidy_cooldown_hours=0)
    assert any(p.startswith(tm._PROMPT_MEMORY_TIDY) for p in prompts)
    assert [r for r in new if r["kind"] == "memory_tidy"] == []
    prompts, _, _ = run(memory_enabled=True, thinking_memory_tidy_enabled=True,
                        thinking_memory_tidy_cooldown_hours=0)
    assert not any(p.startswith(tm._PROMPT_MEMORY_TIDY) for p in prompts)


def test_the_offer_is_not_chased_and_not_followed_up(run):
    """No back-off: the grounded rung comes first and grounds nothing, the offer follows."""
    ScriptedModel.grounded_asks = False
    _, _, new = run(memory_enabled=True, thinking_memory_tidy_enabled=True)
    assert [r["kind"] for r in new] == ["memory_tidy"]
    w = tm.get_waiting_for_reply(SCOPE)
    assert w and tm.chase_is_active(w) is False
    assert tr.get_open_proactive_request(SCOPE, current_run_seq=tm.current_run_seq(SCOPE)) is None


def test_no_offer_when_switched_off_or_memory_is_down(run, monkeypatch):
    prompts, _, new = run(memory_enabled=True, thinking_memory_tidy_enabled=False)
    assert not any(p.startswith(tm._PROMPT_MEMORY_TIDY) for p in prompts)
    monkeypatch.setattr(tm, "_memory_status", lambda scope: "unavailable")
    prompts, _, new = run(memory_enabled=True, thinking_memory_tidy_enabled=True)
    assert not any(p.startswith(tm._PROMPT_MEMORY_TIDY) for p in prompts)


def test_a_yes_reaches_the_main_agent_with_the_calls_to_carry_out():
    """The pickup is the ordinary question note with the proposal to carry out on a clear yes."""
    carry = f" If they CLEARLY confirm, carry out this proposal now: memory_tidy merge keep={A} drop={B}."
    note = Agent._build_reply_pickup_note("Soll ich die doppelten Erinnerungen zusammenfuehren?", carry,
                                          "", False, " The concrete information ...", "", "memory_tidy")
    assert f"memory_tidy merge keep={A} drop={B}" in note
    assert "not a question" not in note


def test_the_yes_turn_can_call_the_tool():
    """MUTATION: return () from `_pickup_tools` (or drop its call in the pickup) -> the router,
    which only sees "ja", leaves memory_tidy out of the turn."""
    assert Agent._pickup_tools("memory_tidy", "memory_tidy merge keep=a drop=b") == ("memory_tidy",)
    assert Agent._pickup_tools("memory_tidy", "") == ()
    assert Agent._pickup_tools("", "create automation: x") == ()
    from pathlib import Path
    import vaf.core.agent as agent_mod
    src = Path(agent_mod.__file__).read_text(encoding="utf-8")
    assert "self._note_tools_this_turn.update(self._pickup_tools(_req_kind, _action))" in src


# ── 4. the node ───────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("tool", ["memory_tidy", "memory_update", "memory_search", "web_search"])
def test_the_tidy_node_can_only_offer(tool):
    """MUTATION: drop `memory_tidy` from `_THINKING_NODE_ONLY_TOOLS` -> red."""
    a = Agent.__new__(Agent)
    a._run_kind, a._thinking_node = "thinking", "memory_tidy"
    blocked = Agent._thinking_node_mutation_block(a, tool)
    assert blocked and blocked.startswith("[BLOCKED]") and "thinking_done" in blocked
    assert Agent._thinking_node_mutation_block(a, "ask_user") is None


def test_the_prompt_makes_the_model_drop_contradictions_and_say_what_a_yes_does():
    p = tm._PROMPT_MEMORY_TIDY
    assert "say DIFFERENT things" in p and "leave it out" in p
    assert "You cannot change anything here" in p
    assert "ONE memory is removed and its tags move to the one that stays" in p
    assert "a partial answer is fine" in p and "Never show ids" in p
    assert "the numbers of the findings you offer" in p
    assert "spellings you offer" in p and "the count in your message must match the numbers you name" in p
    assert "without a number nothing is offered" in p
    assert p.rstrip().endswith("FINDINGS:")


def test_the_defaults():
    from vaf.core.config import Config
    d = Config.DEFAULTS
    assert (d["thinking_memory_tidy_enabled"], d["thinking_memory_tidy_cooldown_hours"],
            d["thinking_memory_dup_similarity"]) == (True, 72, 0.95)
    assert (d["thinking_inbox_enabled"], d["thinking_inbox_cooldown_hours"],
            d["thinking_inbox_min_wait_minutes"]) == (True, 6, 120)


def test_every_new_key_has_a_schema_row():
    """AC 18: the keys are documented where a reader looks for them."""
    from pathlib import Path
    doc = (Path(tm.__file__).resolve().parents[2] / "docs" / "setup" / "CONFIG_SCHEMA.md").read_text(
        encoding="utf-8")
    for key in ("thinking_followup_max", "thinking_ask_backoff_hours", "thinking_getto_cooldown_hours",
                "thinking_inbox_enabled", "thinking_inbox_cooldown_hours", "thinking_inbox_min_wait_minutes",
                "thinking_memory_tidy_enabled", "thinking_memory_tidy_cooldown_hours",
                "thinking_memory_dup_similarity"):
        assert f"| `{key}` |" in doc, key
