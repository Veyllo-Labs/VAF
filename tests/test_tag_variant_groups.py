# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Tag spellings that should be one (`vaf/memory/tag_links.py: tag_variant_groups`).

Measured on a real store: 311 distinct tags on personal memories, 196 used once, and 14 groups of
spelling variants holding 28 tags ("project-x" / "projectx", "preference" / "preferences"). The
grouping is pure and only PROPOSES; the background run offers it and `memory_tidy retag` applies
it on the user's yes.

The oracle is a set of invariants, run as a seeded fuzz (500 draws here; the larger draw count
runs outside the suite and is reported with the build):

- the key is idempotent;
- every `from` and its `to` share a key;
- `to` is an input tag and the best of its group by (count, shorter, alphabetically first);
- no tag maps to itself, a group of one yields nothing, every output tag is an input tag."""
import random

import pytest

from vaf.memory.tag_links import tag_variant_groups, tag_variant_key


def _folds(counts):
    return {(g["from"], g["to"]) for g in tag_variant_groups(counts)}


def test_separator_spellings_fold_into_the_most_used_one():
    """MUTATION: drop the separator strip -> "project x" and "project-x" no longer meet."""
    got = _folds({"project-x": 3, "projectx": 1, "project x": 1, "project_x": 2})
    assert got == {("projectx", "project-x"), ("project x", "project-x"), ("project_x", "project-x")}


def test_a_plural_folds_into_its_singular_when_that_is_used_more():
    assert _folds({"preference": 5, "preferences": 2}) == {("preferences", "preference")}
    assert _folds({"preference": 1, "preferences": 4}) == {("preference", "preferences")}


def test_a_tie_goes_to_the_shorter_then_the_alphabetically_first():
    """MUTATION: pick the first-seen spelling instead -> red, whatever the dict order."""
    assert _folds({"to-do": 2, "todo": 2}) == {("to-do", "todo")}
    assert _folds({"todo": 2, "to-do": 2}) == {("to-do", "todo")}
    assert _folds({"Bar": 1, "bar": 1}) == {("bar", "Bar")}


def test_case_folds():
    assert _folds({"Travel": 1, "travel": 3}) == {("Travel", "travel")}


def test_short_words_and_double_s_keep_their_s():
    assert tag_variant_key("news") == "news"          # 4 characters: no plural rule
    assert tag_variant_key("class") == "class"        # a double s is no plural
    assert tag_variant_key("notes") == "note"
    assert _folds({"bus": 1, "bu": 1}) == set()


def test_nothing_folds_alone_and_empty_tags_are_ignored():
    assert tag_variant_groups({"travel": 4}) == []
    assert tag_variant_groups({"": 3, "   ": 1, "--": 2, "travel": 1}) == []
    assert tag_variant_groups({}) == [] and tag_variant_groups(None) == []


def test_the_key_input_is_capped():
    long_a = "a" * 300
    assert len(tag_variant_key(long_a)) == 128
    assert _folds({long_a: 2, "a" * 200: 1}) == {("a" * 200, long_a)}


def test_count_from_is_reported():
    assert tag_variant_groups({"recipe": 4, "recipes": 1}) == [
        {"from": "recipes", "to": "recipe", "count_from": 1}]


# ── fuzz ──────────────────────────────────────────────────────────────────────────────────

_ALPHABET = list("abcxyzSs") + list("äöüßÉİıçñ") + list("ǅﬀ日本語한글") + [" ", "_", "-", "/", ".", "\t"]


def _random_tag(rng):
    roll = rng.random()
    if roll < 0.05:
        return ""
    if roll < 0.1:
        return "".join(rng.choice(_ALPHABET) for _ in range(200))
    base = "".join(rng.choice(_ALPHABET) for _ in range(rng.randint(1, 10)))
    if rng.random() < 0.3:
        base += "s"
    if rng.random() < 0.2:
        base = base.upper()
    return base


def _check(counts):
    out = tag_variant_groups(counts)
    inputs = set(counts)
    keyed = {}
    for t, n in counts.items():
        if str(t).strip() and tag_variant_key(t):
            keyed.setdefault(tag_variant_key(t), []).append((t, n))
    for g in out:
        src, dst = g["from"], g["to"]
        assert src != dst
        assert src in inputs and dst in inputs
        assert tag_variant_key(src) == tag_variant_key(dst)
        members = keyed[tag_variant_key(dst)]
        assert len(members) >= 2
        best = sorted(members, key=lambda m: (-m[1], len(m[0]), m[0]))[0][0]
        assert dst == best
        assert g["count_from"] == counts[src]
    for t in inputs:
        k = tag_variant_key(t)
        assert tag_variant_key(k) == k, f"key not idempotent for {t!r}"


def test_fuzz_tag_variant_groups_invariants():
    rng = random.Random(53902)
    for _ in range(500):
        counts = {}
        for _ in range(rng.randint(0, 25)):
            counts[_random_tag(rng)] = rng.randint(0, 9)
        # make collisions likely: add separator and plural variants of existing tags
        for t in list(counts)[:5]:
            if rng.random() < 0.5:
                counts[t.replace("a", "a-", 1) + rng.choice(["", "s"])] = rng.randint(0, 9)
        _check(counts)


@pytest.mark.parametrize("tag", ["Projects", "a_b-c/d.e s", "glasss", "ẞTRASSES", "İİİs", "x" * 400])
def test_the_key_is_idempotent_on_awkward_input(tag):
    k = tag_variant_key(tag)
    assert tag_variant_key(k) == k
