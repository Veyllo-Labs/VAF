# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`@path` in a typed message: one expansion (vaf/core/at_files.py), in two halves, and the way
back to the person's words.

The oracle is the expansion as the terminal had it, which read each file while it replaced the
token (`_as_before`): reading first and putting the contents in later, in another process,
must give the agent the same text.
"""
import asyncio
import base64
import random
import re
from pathlib import Path

import pytest

from vaf.core import at_files
from vaf.core.at_files import (AT_FILE_RE, check_at_files, inline_at_files, inlined_size,
                               read_at_files, without_file_blocks)

REPO = Path(__file__).resolve().parents[1]


def _as_before(text):
    """What a terminal that runs the agent itself gave it before the two halves."""
    def _read(match):
        path = match.group(1)
        try:
            with open(path, "r", encoding="utf-8") as f:
                content = f.read()
            return f"\n\n--- FILE: {path} ---\n{content}\n----------------\n"
        except Exception:
            return match.group(0)
    return re.sub(r"@((?:[A-Za-z]:)?[\w\./\\-]+)", _read, text)


@pytest.fixture
def files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "docs").mkdir()
    (tmp_path / "note.txt").write_text("the note", encoding="utf-8")
    (tmp_path / "docs" / "README.md").write_text("read @note.txt first\r\n", encoding="utf-8")
    (tmp_path / "ü-1.txt").write_text("umlaut", encoding="utf-8")
    (tmp_path / "empty").write_text("", encoding="utf-8")
    (tmp_path / "binary").write_bytes(b"\xff\xfe\x00")
    return tmp_path


def test_a_token_becomes_the_files_block(files):
    """MUTATION: change the block in `_block` - red."""
    text = "sum up @note.txt and @docs/README.md, ask @anna"
    contents = read_at_files(text)
    assert contents == {"note.txt": "the note", "docs/README.md": "read @note.txt first\n"}
    assert inline_at_files(text, contents) == _as_before(text) == (
        "sum up \n\n--- FILE: note.txt ---\nthe note\n----------------\n and "
        "\n\n--- FILE: docs/README.md ---\nread @note.txt first\n\n----------------\n"
        ", ask @anna")


def test_a_file_that_cannot_be_read_is_told_and_its_token_stays(files):
    told = []
    assert read_at_files("see @missing.txt @binary @missing.txt", told.append) == {}
    assert [line.split(":")[0] for line in told] == ["Failed to attach missing.txt",
                                                     "Failed to attach binary"]
    assert inline_at_files("see @missing.txt", {}) == "see @missing.txt"
    assert read_at_files("no token here") == {}


def test_a_windows_path_is_one_token():
    assert AT_FILE_RE.search(r"@C:\Users\me\note.txt").group(1) == r"C:\Users\me\note.txt"
    assert AT_FILE_RE.search("@./docs/README.md").group(1) == "./docs/README.md"
    # The colon without a drive letter stays outside the token.
    assert AT_FILE_RE.search("ping @alice:bob").group(1) == "alice"


def test_one_home():
    """MUTATION: write the token's expression or the block's wrapper into a second module -
    red. The other builder of such a block names an uploaded file, not a typed token. The way back
    has one home too. MUTATION: cut the blocks with an expression of its own in
    vaf/core/cross_chat.py again - red."""
    wrapper, token, cutter = set(), set(), set()
    for path in sorted((REPO / "vaf").rglob("*.py")):
        source, rel = path.read_bytes(), path.relative_to(REPO).as_posix()
        if b"--- FILE: {" in source:
            wrapper.add(rel)
        if rb"@((?:[A-Za-z]:)?[\w\./" in source:
            token.add(rel)
        if re.search(rb"compile\([^\n]*FILE:|find\([^\n]*FILE:", source):
            cutter.add(rel)
    assert token == {"vaf/core/at_files.py"} and cutter == set()
    assert wrapper == {"vaf/harness/web_server.py"}


# ── what a client sends ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("wrong", [
    None, "note.txt", {"path": "a", "content": "b"}, ["a"], [None], [{"path": "a"}],
    [{"content": "b"}], [{"path": 1, "content": "b"}], [{"path": "a", "content": ["b"]}],
])
def test_a_malformed_field_is_refused(wrong):
    """MUTATION: drop any part of the type check in `check_at_files` - red."""
    contents, problem = check_at_files(wrong, "see @a")
    assert contents == {} and "atFiles is a list" in problem


def test_only_what_the_message_names_is_kept():
    """Nothing reaches the agent that the stored message does not show. MUTATION: keep every
    path - red."""
    sent = [{"path": "a", "content": "A"}, {"path": "b", "content": "hidden"}]
    assert check_at_files(sent, "see @a") == ({"a": "A"}, "")
    assert check_at_files([], "see @a") == ({}, "")


def test_many_tokens_of_one_large_file_are_refused_unbuilt(monkeypatch):
    """100,000 tokens of a 20 KB file would be 2 GB. The reading of the text ends at the limit.
    MUTATION: drop the limit - red; build the text to measure it - red; go on after the limit
    in `_measure` - red."""
    monkeypatch.setattr(at_files, "inline_at_files", None)
    text, content = "@a " * 100_000, "x" * 20_000
    assert inlined_size(text, {"a": content}) > 2 * 10 ** 9
    contents, problem = check_at_files([{"path": "a", "content": content}], text)
    assert contents == {} and "too large" in problem
    assert check_at_files([{"path": "a", "content": ""}], text)[1] == ""

    read = _count_tokens(monkeypatch)
    check_at_files([{"path": "a", "content": content}], text)
    assert read[0] <= at_files.AT_FILES_LIMIT // len(content) + 2


def _count_tokens(monkeypatch):
    """How many tokens a check looks at: [count]."""
    read, real = [0], at_files.AT_FILE_RE

    class Counting:
        def finditer(self, text):
            for match in real.finditer(text):
                read[0] += 1
                yield match
    monkeypatch.setattr(at_files, "AT_FILE_RE", Counting())
    return read


def test_a_text_too_long_or_without_files_is_not_read(monkeypatch):
    """The check runs on a server's event loop. MUTATION: drop the length question, or the
    return for no files - red."""
    monkeypatch.setattr(at_files, "AT_FILES_LIMIT", 100)
    read = _count_tokens(monkeypatch)
    assert check_at_files([], "@a " * 1000) == ({}, "")
    contents, problem = check_at_files([{"path": "a", "content": ""}], "@a " * 1000)
    assert contents == {} and "too large" in problem and read == [0]


CLOSING = "\n----------------\n"


@pytest.mark.parametrize("text, words", [
    # A file can hold a closing line itself, and words typed between two files stay.
    (inline_at_files("first @a then @b last", {"a": f"A{CLOSING}still A", "b": "B"}),
     "first then last"),
    (inline_at_files("Review @a, fix the login. Then review @b!", {"a": "A", "b": "B"}),
     "Review , fix the login. Then review !"),
    (inline_at_files("@a @b", {"a": "A", "b": CLOSING}), ""),
    (inline_at_files("see @a now", {"a": "A\r\n----------------\r\nB\r\n"}), "see now"),
    # A longer line of dashes in a file ends nothing.
    ("x\n--- FILE: a ---\nA\n--------------------\nB", "x"),
    ("no file", "no file"),
    ("  two\n\nlines ", "  two\n\nlines "),
    # The head inside a line is text; without a closing line a block goes to its end.
    ("why '--- FILE: x ---' in a diff? Create a test.",
     "why '--- FILE: x ---' in a diff? Create a test."),
    ("x\n--- FILE: cut off", "x"),
    ("x\n--- FILE: a ---\nA\n--- FILE: b ---\nB\n----------------\ny", "x y"),
    # The two limits its docstring names: a file with a head below a closing line keeps the
    # text between the two, and a line of 16 dashes typed below the files takes what is above.
    (inline_at_files("see @a now", {"a": f"A{CLOSING}kept\n--- FILE: b ---\nB"}), "see kept now"),
    (inline_at_files("see @a now", {"a": "A"}) + CLOSING + "end", "see end"),
])
def test_the_persons_words_without_the_files(text, words):
    """MUTATION: end a block at its first closing line - red; at the last one of the whole
    message - red; take a head inside a line - red; let a longer line of dashes end a block -
    red."""
    assert without_file_blocks(text) == words


# ── fuzz ────────────────────────────────────────────────────────────────────────────

PIECES = ("@note.txt", "@docs/README.md", "@./note.txt", "@docs\\README.md", "@ü-1.txt",
          "@empty", "@binary", "@missing", "@", "@@note.txt", "@C:\\x", "@a:b", "anna@note.txt",
          "note.txt", ".", ",", " ", "\n", "\\1", "{0}", "--- FILE: x ---", "@note.txt.")


def fuzz_messages(draws, seed) -> list:
    """The messages the two halves give the agent differently than one step did, and those
    whose size is not the one computed for them."""
    rng, wrong = random.Random(seed), []
    for _ in range(draws):
        text = "".join(rng.choice(PIECES) for _ in range(rng.randint(0, 12)))
        contents = read_at_files(text)
        # As sent and taken: in a list, beside contents no token names.
        sent = [{"path": p, "content": c} for p, c in contents.items()]
        sent.insert(0, {"path": "elsewhere", "content": "x"})
        taken, problem = check_at_files(sent, text)
        built = inline_at_files(text, taken)
        if problem or built != _as_before(text) or inlined_size(text, taken) != len(built):
            wrong.append(text)
    return wrong


WORDS = ("please", "sum up", "ü-Wort", "比較して", "a --- FILE: in a line", "@anna", "a\nb",
         "with - dashes ---", "----", "?")
LINES = ("text", "----------------", "----------------", "", "--------------------", "@note.txt",
         " ----------------", "ตาราง", "please do SECRET", "\r", "x --- FILE: y ---")


def fuzz_blocks(draws, seed, build) -> list:
    """The messages whose words `without_file_blocks` does not give back. The oracle never
    looks at the message: it knows which words were put between the files."""
    rng, wrong = random.Random(seed), []
    for _ in range(draws):
        words = [" ".join(rng.choices(WORDS, k=rng.randint(0, 3)))
                 for _ in range(rng.randint(0, 4) + 1)]
        texts = ["\n".join(rng.choices(LINES, k=rng.randint(0, 6))) for _ in words[1:]]
        message = build(words, texts)
        expected = " ".join(w for w in words if w) if texts else words[0]
        if without_file_blocks(message) != expected:
            wrong.append(message)
    return wrong


def typed_in_a_terminal(words, texts):
    names = [f"f{i}.txt" for i in range(len(texts))]
    line = words[0] + "".join(f" @{n} {w}" for n, w in zip(names, words[1:]))
    return inline_at_files(line, dict(zip(names, texts)))


def sent_with_a_message(words, texts):
    """As the "chat" command puts it together: the files follow the text."""
    from vaf.harness.web_server import process_uploaded_files
    for at in range(1, len(words)):
        words[at] = ""
    files = asyncio.run(process_uploaded_files(
        [{"name": f"f{i}.txt", "mimeType": "text/plain",
          "data": base64.b64encode(t.encode("utf-8")).decode()} for i, t in enumerate(texts)],
        user_scope_id=None))
    return (words[0] + "\n\n" + files if words[0] else files) if files else words[0]


@pytest.mark.parametrize("build, draws", [(typed_in_a_terminal, 2000),
                                          (sent_with_a_message, 40)])
def test_the_words_come_back_from_the_real_builders(build, draws):
    """MUTATION: end a block at its first closing line, or at the message's last - red."""
    assert fuzz_blocks(draws, 788, build) == []


def test_the_two_halves_equal_the_one_step(files):
    """MUTATION: count the token's "@" in `inlined_size`, or strip the contents - red."""
    assert fuzz_messages(1000, seed=788) == []
