# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A credential that was forgotten does not come back into the word suggestions.

The web server learns a sent message on a worker, some time after it arrived
(vaf/harness/web_server.py), while a credential in it is forgotten on the agent's thread at once
(vaf/core/forget_secrets.py). MEASURED on the first form of that worker: a 20 MB paste of one
account kept it busy for 7 s, the other account's credential was forgotten after 2 s, learned
after 9 s, and suggested from then on. Whatever the order, it must be gone from memory, from the
file and from the suggestions, and forgetting must not wait for the worker.
"""
import json
import os
import random
import threading
import time

import pytest

import vaf.cli.autosuggest as auto_mod
import vaf.core.forget_secrets as fs
from vaf.core import data_files
from vaf.core.bounded_run import DaemonPool
from vaf.core.platform import Platform

ALICE, BOB = "alice-scope-0001", "bob-scope-0002"
SECRET = "Hunter2Geheim"
LINE = f"mein passwort ist {SECRET} bitte merken"


@pytest.fixture(autouse=True)
def corpora(tmp_path, monkeypatch):
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path))
    monkeypatch.setattr("vaf.core.config.get_local_admin_scope_id", lambda: "ab12cd34-owner")
    monkeypatch.setattr(auto_mod, "_per_account", {})
    monkeypatch.setattr(auto_mod, "_loading", {})
    monkeypatch.setattr(auto_mod.TypedLine, "_waiting", set())
    data_files.reset_key_cache()
    fs.add_listener(auto_mod._forget_listener)
    yield
    data_files.reset_key_cache()


def _forget(scope=ALICE, value=SECRET):
    fs.forget({"VAF_SECRET_FTP_PASS": value}, session_id="", user_scope_id=scope)


def _traces(scope=ALICE, value=SECRET):
    """Where the value still is, for this account."""
    corpus = auto_mod.autosuggest_for(scope)
    corpus.flush()
    stored = data_files.read_json(auto_mod.autosuggest_file(scope), default={})
    places = {"memory": {k: dict(v) for k, v in corpus.learned_phrases.items()}, "file": stored,
              "suggestion": corpus.suggest("mein passwort ist "),
              "waiting": [line._words for line in auto_mod.TypedLine._waiting]}
    return [name for name, held in places.items() if value.lower() in json.dumps(held).lower()]


def test_a_message_learned_after_the_forget_does_not_bring_it_back():
    """The worker is held, the message waits, the credential is forgotten, the worker goes on.
    MUTATION: drop `TypedLine.strike` from the forget listener - red."""
    pool, held = DaemonPool(1, "test-words"), threading.Event()
    pool.submit(held.wait, 20)
    learned = pool.submit(auto_mod.TypedLine(ALICE, LINE).learn)
    _forget()  # returns while the worker is still held: it does not wait for it
    assert not learned.done()
    assert _traces() == [], "a waiting message still holds it"
    held.set()
    learned.result(20)
    assert _traces() == []
    # The rest of the message is learned, only nothing across the gap.
    corpus = auto_mod.autosuggest_for(ALICE)
    assert corpus.suggest("mein passwort ") == "ist" and corpus.suggest("bitte ") == "merken"
    assert not [k for k in corpus.learned_phrases if k.startswith("ist")], "learned across the gap"


def test_a_forget_in_the_middle_of_learning_waits_for_that_message_only(monkeypatch):
    """The words have left the queue and are being counted. MUTATION: count them without the
    corpus lock - red."""
    corpus = auto_mod.autosuggest_for(ALICE)
    counting, go_on = threading.Event(), threading.Event()
    add = corpus._add

    def slow(words):
        counting.set()
        go_on.wait(20)
        add(words)

    monkeypatch.setattr(corpus, "_add", slow)
    worker = threading.Thread(target=auto_mod.TypedLine(ALICE, LINE).learn)
    worker.start()
    assert counting.wait(20)
    forgetting = threading.Thread(target=_forget)
    forgetting.start()
    # It waits for the message being counted; without that it would be done by now, too early.
    forgetting.join(0.5)
    go_on.set()
    worker.join(20)
    forgetting.join(20)
    assert _traces() == []


def test_a_write_under_way_does_not_put_it_back_into_the_file(monkeypatch):
    """The debounced save copied the corpus before the forget and ends after it. MUTATION: write
    outside `_write_lock` - red."""
    corpus = auto_mod.autosuggest_for(ALICE)
    corpus.learn(LINE)
    real, copied, go_on, first = data_files.write_json_atomic, threading.Event(), threading.Event(), [True]

    def slow(path, data):
        if first and first.pop():
            copied.set()
            go_on.wait(20)
        return real(path, data)

    monkeypatch.setattr(data_files, "write_json_atomic", slow)
    saving = threading.Thread(target=corpus._write_learned)
    saving.start()
    assert copied.wait(20)
    forgetting = threading.Thread(target=_forget)
    forgetting.start()
    # The forget either waits for that write or has its own done before it ends.
    forgetting.join(0.5)
    go_on.set()
    saving.join(20)
    forgetting.join(20)
    stored = data_files.read_json(auto_mod.autosuggest_file(ALICE), default={})
    assert SECRET.lower() not in json.dumps(stored)


def test_another_accounts_load_holds_up_no_forget(monkeypatch):
    """Bob's corpus is being read from a store that hangs, and Alice's is not read yet either.
    MUTATION: load under one lock for all accounts - red."""
    held, loading = threading.Event(), threading.Event()
    real = auto_mod.SmartAutoSuggest._load_learned

    def load(self):
        if "bob" in str(self.history_file):
            loading.set()
            held.wait(20)
        real(self)

    monkeypatch.setattr(auto_mod.SmartAutoSuggest, "_load_learned", load)
    auto_mod.autosuggest_for(ALICE).learn(LINE)
    auto_mod.autosuggest_for(ALICE).flush()
    auto_mod._per_account.clear()
    bob = threading.Thread(target=auto_mod.autosuggest_for, args=(BOB,))
    bob.start()
    assert loading.wait(20)
    forgetting = threading.Thread(target=_forget, daemon=True)
    forgetting.start()
    forgetting.join(10)
    done = not forgetting.is_alive()
    held.set()
    bob.join(20)
    assert done, "the forget waited for another account's corpus"
    assert _traces() == []


def test_a_forget_touches_its_own_account_only():
    alice, bob = auto_mod.TypedLine(ALICE, LINE), auto_mod.TypedLine(BOB, LINE)
    _forget(ALICE)
    alice.learn()
    bob.learn()
    assert _traces(ALICE) == [] and "memory" in _traces(BOB)


def test_only_a_bounded_text_is_learned_and_no_half_word():
    """MUTATION: learn the whole text, or cut inside a word - red."""
    many = "wort" + " wort" * auto_mod.LEARN_CHARS
    words = auto_mod._words_to_learn(many)
    assert 0 < len(words) <= auto_mod.LEARN_CHARS / 5 + 1 and set(words) == {"wort"}
    edge = "a " * (auto_mod.LEARN_CHARS // 2 - 3) + SECRET + " ende"
    assert set(auto_mod._words_to_learn(edge)) == {"a"}, "a cut credential is not found again"
    assert auto_mod._words_to_learn("x" * (auto_mod.LEARN_CHARS + 1)) == []
    # A text of exactly the limit is whole.
    exact = "a " * (auto_mod.LEARN_CHARS // 2 - 2) + "ende"
    assert len(exact) == auto_mod.LEARN_CHARS and auto_mod._words_to_learn(exact)[-1] == "ende"


def test_random_orders_of_learning_and_forgetting():
    """Two accounts type and forget on threads of their own, the worker learns in between and is
    sometimes busy with something else. MUTATION: no `TypedLine.strike` - red.
    VAF_FUZZ_DRAWS draws more of them."""
    rng = random.Random(71)
    for draw in range(int(os.environ.get("VAF_FUZZ_DRAWS", "12"))):
        pool = DaemonPool(1, "test-words")
        jobs, forgotten = [], {ALICE: [], BOB: []}

        def person(scope, plan):
            for n, (wait, kind, pause) in enumerate(plan):
                value = f"geheim{scope[:3]}{draw}x{n}z"
                if kind:
                    jobs.append(pool.submit(time.sleep, 0.002))
                line = auto_mod.TypedLine(scope, f"mein passwort ist {value} " + "wort " * kind)
                jobs.append(pool.submit(line.learn))
                time.sleep(wait)
                _forget(scope, value)
                forgotten[scope].append(value)
                time.sleep(pause)

        plans = {scope: [(rng.choice((0, 0, rng.random() * 0.002)), rng.choice((0, 5, 3000)),
                          rng.random() * 0.001) for _ in range(rng.randint(2, 6))]
                 for scope in (ALICE, BOB)}
        people = [threading.Thread(target=person, args=item) for item in plans.items()]
        for p in people:
            p.start()
        for p in people:
            p.join(60)
        for job in jobs:
            job.result(60)
        for scope, values in forgotten.items():
            assert len(values) == len(plans[scope])
            assert not [v for v in values if _traces(scope, v)], (draw, scope)
        assert not auto_mod.TypedLine._waiting
