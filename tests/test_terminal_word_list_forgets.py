# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A credential the agent stored leaves the terminal's word suggestions, and stays out.

The service and each terminal keep a copy of the machine owner's word list, and each writes the
file. So what one of them forgot has to be gone from the others and from the file after the next
write of any of them. Here the terminals are the real ones (the classic prompt's `TUI` and
`VafApp`), the file is the real one below a scratch folder, and the second process is one.
"""
import json
import os
import random
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import vaf.cli.autosuggest as auto_mod
import vaf.core.forget_secrets as fs
from vaf.core import data_files
from vaf.core.platform import Platform

OWNER = "ab12cd34-owner"
SECRET = "Hunter2Geheim"
LINE = f"mein passwort ist {SECRET} bitte merken"
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path))
    # Path.home() is the person's own on Windows (tests/conftest.py), and a forget rewrites this.
    monkeypatch.setattr("vaf.cli.history.history_file", lambda: tmp_path / "history")
    monkeypatch.setattr("vaf.cli.tui.history_file", lambda: tmp_path / "history")
    monkeypatch.setattr("vaf.core.config.get_local_admin_scope_id", lambda: OWNER)
    monkeypatch.setattr(auto_mod, "_per_account", {})
    monkeypatch.setattr(auto_mod, "_loading", {})
    monkeypatch.setattr(auto_mod.TypedLine, "_waiting", set())
    # Plain text: the second process has no key of this one.
    monkeypatch.setattr(data_files, "encryption_enabled", lambda: False)
    fs.add_listener(auto_mod._forget_listener)
    return tmp_path


def _stored(home):
    path = home / "autosuggest.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _forget(value=SECRET):
    fs.forget({"VAF_SECRET_FTP_PASS": value}, session_id="", user_scope_id=OWNER)


def _until(ready, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if ready():
            return True
        time.sleep(0.01)
    return False


def _classic():
    from vaf.cli.tui import TUI
    return TUI().autosuggest


def _app(attached=False):
    from vaf.cli.tui_app.app import VafApp
    return VafApp(SimpleNamespace(attached=attached))._suggester


@pytest.mark.parametrize("saved", [True, False], ids=["saved", "not saved yet"])
@pytest.mark.parametrize("terminal", [_classic, _app])
def test_a_forget_reaches_the_terminals_own_copy(home, terminal, saved):
    """The agent runs in the terminal's process. After the next typed line is saved, the value is
    nowhere: not in memory, not in the file, not suggested, neither as a word nor as the rest of
    the line. MUTATIONS: give the terminal a `SmartAutoSuggest` of its own - red; offer a line
    without `still_knows` - red."""
    suggester = terminal()
    suggester.add_to_history(LINE)
    if saved:
        suggester.flush()
    assert (SECRET.lower() in json.dumps(_stored(home))) is saved
    assert suggester.suggest("mein passwort ist ") == SECRET.lower()
    _forget()
    suggester.add_to_history("noch eine andere zeile")
    suggester.flush()
    assert SECRET.lower() not in json.dumps(_stored(home)).lower()
    assert SECRET.lower() not in json.dumps(suggester.smart.learned_phrases).lower()
    for typed in ("mein passwort ist ", "mein passwort", "mein passwort i", LINE[:22].lower()):
        assert SECRET.lower() not in (suggester.suggest(typed) or "").lower(), typed
    # What carries nothing of it is still offered, a whole line included.
    assert suggester.suggest("noch ") == "eine"
    assert suggester.smart.still_knows("noch eine andere zeile")
    assert suggester.smart.suggest("mein ") == "passwort"


def test_a_credential_typed_alone_is_never_offered_again(home):
    """A line of one word leaves nothing in the corpus, so nothing could tell that it was
    forgotten. MUTATION: `len(words) > 1` out of `still_knows` - red."""
    suggester = _classic()
    suggester.add_to_history(SECRET)
    _forget()
    assert suggester.suggest(SECRET[:4]) is None


# Another process with the same word list: it reads the file, then does what it is told, line by
# line, and says when it is done.
_OTHER = """
    import sys
    from vaf.core import data_files
    data_files.encryption_enabled = lambda: False
    from vaf.cli.autosuggest import SmartAutoSuggest
    from pathlib import Path
    words = SmartAutoSuggest(Path(sys.argv[1]))
    print("ready", flush=True)
    for line in sys.stdin:
        what, _, text = line.rstrip().partition(" ")
        if what == "learn":
            words.learn(text)
        elif what == "forget":
            words.forget([text])
        words.flush()
        print("done", flush=True)
"""


def _child_env(folder):
    """A process with a home, a data folder and a key ring of its own."""
    path = os.pathsep.join([str(ROOT), *filter(None, [os.environ.get("PYTHONPATH")])])
    return dict(os.environ, HOME=str(folder), USERPROFILE=str(folder), PYTHONPATH=path,
                XDG_DATA_HOME=str(folder / "data"), XDG_CONFIG_HOME=str(folder / "config"),
                LOCALAPPDATA=str(folder / "local"), APPDATA=str(folder / "roaming"),
                PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring")


@pytest.fixture
def other(home):
    process = subprocess.Popen([sys.executable, "-c", textwrap.dedent(_OTHER),
                                str(home / "autosuggest.json")], cwd=str(home),
                               env=_child_env(home),
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def tell(line):
        process.stdin.write(line + "\n")
        process.stdin.flush()
        assert process.stdout.readline().strip() == "done"

    assert process.stdout.readline().strip() == "ready"
    yield tell
    process.stdin.close()
    process.wait(60)
    process.stdout.close()


def test_a_forget_in_the_service_reaches_an_open_terminal(home, other):
    """The terminal has the value in memory, the service forgets it, the terminal goes on typing
    and saves: gone from the suggestions at the next key and from the file for good. MUTATIONS:
    `_behind` always False - red; write the corpus from memory (`_join_file` returns True
    whatever the file is) - red."""
    other(f"learn {LINE}")
    suggester = _app()
    assert suggester.suggest("mein passwort ist ") == SECRET.lower()
    other(f"forget {SECRET}")
    assert suggester.suggest("mein passwort ist ") != SECRET.lower()    # before the file is read
    suggester.add_to_history("noch eine andere zeile")
    suggester.flush()
    stored = _stored(home)
    assert SECRET.lower() not in json.dumps(stored) and stored["noch"] == {"eine": 1}
    assert _until(lambda: suggester.suggest("mein ") == "passwort"), "suggestions did not return"
    assert suggester.suggest("mein passwort ist ") is None


def test_a_forget_here_reaches_what_another_process_saved(home, other):
    """This copy never saw the value, only the file has it. MUTATION: `forget` writes only when
    something was dropped from memory - red."""
    suggester = auto_mod.autosuggest_for(OWNER)
    other(f"learn {LINE}")
    assert SECRET.lower() in json.dumps(_stored(home))
    _forget()
    assert SECRET.lower() not in json.dumps(_stored(home))
    assert suggester.learned_phrases["mein"] == {"passwort": 1}


def test_two_writers_keep_each_others_words(home, other):
    """MUTATIONS: write the corpus from memory - red; keep what was written as unsaved - red, the
    next join counts it twice."""
    suggester = _classic()
    for _ in range(3):
        suggester.add_to_history("alpha beta")
        suggester.flush()
        other("learn gamma delta")
    suggester.add_to_history("alpha beta")
    suggester.flush()
    assert _stored(home) == {"alpha": {"beta": 4}, "gamma": {"delta": 3}}


def test_two_processes_that_write_at_once_lose_nothing(home, other):
    """MUTATION: no lock file in `_only_writer` - red."""
    suggester = _classic()
    talking = threading.Thread(target=lambda: [other(f"learn dort wort{i}x ende") for i in range(40)])
    talking.start()
    for i in range(40):
        suggester.add_to_history(f"hier wort{i}y ende")
        suggester.flush()
    talking.join(60)
    stored = _stored(home)
    assert len(stored["hier"]) == len(stored["dort"]) == 40


def test_an_attached_terminal_leaves_the_learning_to_the_service(home, monkeypatch):
    """It sends the line there. Learned here as well, a line sent just before the forget would be
    written back after it. MUTATION: learn in an attached terminal too - red."""
    from vaf.cli.tui_app import app as app_mod
    monkeypatch.setattr(app_mod, "append_history", lambda _text: None)
    for attached, words in ((True, {}), (False, {"passwort"})):
        app = app_mod.VafApp(SimpleNamespace(attached=attached, busy=False,
                                             queued_line=lambda: "",
                                             submit_turn=lambda text: True))
        box = SimpleNamespace(_history=[LINE])
        app.query_one = lambda *_a: box
        app._mount_scrolled = lambda _bubble: None
        app._send_user(LINE)
        app._suggester.flush()
        assert set(_stored(home).get("mein", ())) == set(words), attached
    assert _until(lambda: app._suggester.smart.still_knows(LINE))


def test_a_failed_write_keeps_the_words_and_not_the_credential(home, monkeypatch):
    """The disk refuses one write, a credential is forgotten meanwhile, the next write goes
    through. MUTATIONS: drop what was not written - red; no `_strike` in the join - red."""
    suggester, real = _classic(), data_files.write_json_atomic
    suggester.add_to_history("alpha beta")
    suggester.add_to_history(LINE)

    def refused(_path, _data):
        suggester.smart._forget_in_file |= {SECRET.lower()}     # a forget that waits its turn
        raise OSError("full")

    monkeypatch.setattr(data_files, "write_json_atomic", refused)
    suggester.flush()
    monkeypatch.setattr(data_files, "write_json_atomic", real)
    # Another process saved in between, so the corpus is put together from the file again.
    real(home / "autosuggest.json", {"gamma": {"delta": 1}})
    suggester.flush()
    stored = _stored(home)
    assert stored["alpha"] == {"beta": 1} and stored["gamma"] == {"delta": 1}
    assert SECRET.lower() not in json.dumps(stored)


def test_a_look_at_the_file_is_all_a_key_costs(home, monkeypatch):
    """The typing thread never reads the file: while it has news and answers late, there is no
    suggestion and no wait. MUTATION: join the file in `suggest` itself - red."""
    suggester = _app()
    suggester.add_to_history("alpha beta")
    suggester.flush()
    data_files.write_json_atomic(home / "autosuggest.json", {"alpha": {"gamma": 9}})
    real, held, readers = data_files.read_bytes, threading.Event(), []

    def slow(*args, **kwargs):
        readers.append(threading.current_thread())
        held.wait(20)
        return real(*args, **kwargs)

    monkeypatch.setattr(data_files, "read_bytes", slow)
    assert [suggester.suggest("alpha ") for _ in range(5)] == [None] * 5
    assert _until(lambda: readers)
    held.set()
    assert _until(lambda: suggester.suggest("alpha ") == "gamma")
    assert threading.current_thread() not in readers and len(readers) == 1


def test_a_file_that_stays_unreadable_costs_neither_suggestions_nor_reads(home, monkeypatch):
    """Another process saved, and this one cannot read it. It suggests from what it knows, tries
    again after a while, and at once when the file changes. MUTATIONS: no `_unreadable` in
    `_behind` - red; no look at the time - red; nor at the file - red."""
    suggester = _app()
    suggester.add_to_history("alpha beta")
    suggester.flush()
    path, real, reads = home / "autosuggest.json", data_files.read_bytes, []

    def refused(*args, **kwargs):
        reads.append(True)
        raise PermissionError(13, "refused")

    monkeypatch.setattr(data_files, "read_bytes", refused)
    data_files.write_json_atomic(path, {"alpha": {"gamma": 9}})
    assert _until(lambda: suggester.suggest("alpha ") == "beta")
    assert [suggester.suggest("alpha ") for _ in range(50)] == ["beta"] * 50 and len(reads) == 1
    # What is forgotten here is gone here all the same.
    _forget("beta")
    assert suggester.suggest("alpha ") is None
    before = len(reads)
    suggester.smart._read_again_at = 0.0
    suggester.suggest("alpha ")
    assert _until(lambda: len(reads) == before + 1 and not suggester.smart._catching_up)
    monkeypatch.setattr(data_files, "read_bytes", real)
    data_files.write_json_atomic(path, {"alpha": {"beta": 1, "delta": 5}})
    assert _until(lambda: suggester.suggest("alpha ") == "delta")


def test_the_service_takes_it_out_of_the_terminals_input_history(tmp_path):
    """In a process that starts as the service does. MUTATION: drop the import of
    vaf.cli.history from web_server.py - red."""
    code = """
        from pathlib import Path
        import vaf.harness.web_server
        from vaf.core.forget_secrets import forget
        path = Path.home() / ".vaf" / "history"
        path.parent.mkdir(exist_ok=True)
        path.write_text("\\n# 2026-01-01\\n+pw Hunter2Geheim ok\\n", encoding="utf-8")
        forget({"VAF_SECRET_X": "Hunter2Geheim"}, session_id="")
        assert "Hunter2Geheim" not in path.read_text(encoding="utf-8")
        print("GONE")
    """
    ran = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], cwd=str(tmp_path),
                         env=_child_env(tmp_path),
                         capture_output=True, text=True, encoding="utf-8", errors="replace",
                         timeout=300)
    assert "GONE" in ran.stdout, ran.stderr[-2000:]


def test_random_orders_in_two_copies(home):
    """Two copies of the list, as two processes hold them, learn, forget, save and suggest in any
    order. The forgotten is never suggested by a copy whose save followed, never in the file after
    all saved; nothing else is lost or counted twice. MUTATIONS: write from memory; no
    `_strike` in the join - red. VAF_FUZZ_DRAWS draws more of them."""
    rng = random.Random(890)
    path = home / "autosuggest.json"
    for draw in range(int(os.environ.get("VAF_FUZZ_DRAWS", "60"))):
        path.unlink(missing_ok=True)
        copies = [auto_mod.SmartAutoSuggest(path) for _ in range(2)]
        for copy in copies:
            copy.SAVE_DEBOUNCE_SECONDS = 3600
        typed, gone, saved = {}, set(), [set(), set()]
        for step in range(rng.randint(4, 16)):
            n = rng.randrange(2)
            action = rng.choice(("learn", "learn", "save", "forget", "suggest"))
            if action == "learn":
                word = f"geheim{draw}x{step}z"
                copies[n].learn(f"das wort {word} hier")
                typed[word] = n
                saved[n].add(word)
            elif action == "save":
                copies[n].flush()
                saved[n].clear()
            elif action == "forget":
                # What the other copy has not saved is only there: its own process forgets it.
                known = [w for w in typed if w not in gone and w not in saved[1 - n]]
                if known:
                    word = rng.choice(known)
                    copies[n].forget([word])
                    gone.add(word)
                    assert word not in path.read_text(encoding="utf-8")
            else:
                assert copies[n].suggest("das wort ") not in gone
        for copy in copies + copies:
            copy.flush()
        stored = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        left = set(typed) - gone
        assert stored.get("wort", {}) == {w: 1 for w in left}, draw
        assert stored.get("das", {}) == ({"wort": len(typed)} if typed else {}), draw
        for copy in copies:
            assert not any(w in json.dumps(copy.learned_phrases) for w in gone), draw
