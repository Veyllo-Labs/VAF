# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""One request file from a process without the bridge is sent once, however many sender loops
drain the request folder.

THE DEFECT, measured on the code before this change: the consumer read a request file and only
then unlinked it, so two loops could both read one file before either unlinked it. Two threads
draining three files per round handed out 410 of 600 files twice. Two loops ran at once after a
failed bridge thread, whose sender loop kept polling next to the next run's.

THE SECOND DEFECT, on the Windows CI job: the claim was a rename, and a rename is no mutex there
(MoveFileEx opens the source by name, then renames by handle). Requests vanished without being
handed out and without a file left behind (11 of 600 here, 2 of 20 in a fuzz draw). With Windows
file semantics emulated (tests/windows_file_semantics.py) the rename claim lost 329 of 600.

THE RULE: a consumer claims a file with an exclusive create of `<name>.json.claim` before it reads
it (`claim_request_file`), unlinks the request before it drops the marker, and a loop whose run
has ended claims nothing. The concurrency tests run twice: as they are, and under the emulated
Windows semantics with a seeded pause inside every rename.

Files in a scratch data directory only: no bridge, no Node.
"""
import json
import os
import queue
import random
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

import windows_file_semantics
from vaf.api import whatsapp_bridge as wa
from vaf.core import whatsapp_send
from vaf.core.platform import Platform

# A rename's hold between its open and its move, in the emulated Windows mode.
RENAME_PAUSES = (0.0, 0.0002, 0.001)


@pytest.fixture
def ipc(tmp_path, monkeypatch):
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    whatsapp_send.ensure_ipc_dirs()
    return whatsapp_send.ipc_requests_dir()


def _seeded_pause(seed):
    rng = random.Random(seed)
    lock = threading.Lock()

    def pause(_src):
        with lock:
            s = rng.choice(RENAME_PAUSES)
        if s:
            time.sleep(s)
    return pause


@pytest.fixture(params=["plain", "windows"])
def mode(request, tmp_path, monkeypatch):
    """`windows`: the files under tmp_path behave as on Windows, every rename pausing for a
    seeded while between taking the file and moving it."""
    if request.param == "windows":
        seed = int(os.environ.get("VAF_FUZZ_SEED", "20261121"))
        windows_file_semantics.install(monkeypatch, tmp_path, pause=_seeded_pause(seed))
    return request.param


def _write_request(req_id):
    """A request file as `whatsapp_send.send_with_confirmation` writes it (temp name, then replace)."""
    whatsapp_send.write_json_atomic(whatsapp_send.ipc_requests_dir() / f"{time.time_ns()}_{req_id}.json", {
        "req_id": req_id, "username": "alice", "chat_jid": "491700000042@s.whatsapp.net",
        "text": "hi", "voice_path": "", "document_path": "", "response_path": "",
        "origin": "", "user_scope_id": "ab12cd34-0000-4000-8000-000000000001",
    })


def _drain(taken):
    """Dequeue until the folder answers nothing; every req_id handed out goes to `taken`."""
    while True:
        item = wa._dequeue_external_send_request()
        if item is None:
            return
        taken.append(item[4])


def _leftovers(folder):
    return sorted(p.name for p in folder.iterdir() if p.name.endswith((".json", ".claim", ".claimed")))


def test_two_consumers_never_take_one_request_file(ipc, mode):
    """MUTATION: read then unlink, without the claim (the old consumer) -> files handed out
    twice. The rename claim back in `claim_request_file` -> the windows mode loses files."""
    taken = []
    lock = threading.Lock()
    written = []
    for _ in range(200):
        ids = [uuid.uuid4().hex for _ in range(3)]
        for req_id in ids:
            _write_request(req_id)
        written.extend(ids)
        barrier = threading.Barrier(2)

        def consumer():
            mine = []
            barrier.wait()
            _drain(mine)
            with lock:
                taken.extend(mine)

        threads = [threading.Thread(target=consumer) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        assert not any(t.is_alive() for t in threads)
    twice = len(taken) - len(set(taken))
    assert twice == 0, f"{twice} of {len(written)} request files handed out twice"
    assert sorted(taken) == sorted(written)
    assert _leftovers(ipc) == []


def test_a_claimed_file_is_not_taken_again(ipc):
    """The claim is the marker: while another consumer's `<name>.json.claim` stands, the file is
    not ours, and the glob does not match the marker. MUTATION: create the marker without
    `O_EXCL`."""
    _write_request("r1")
    (found,) = ipc.glob("*.json")
    marker = whatsapp_send.claim_request_file(found)
    assert marker is not None and marker.name == found.name + ".claim"
    assert found.exists() and marker.exists()
    assert whatsapp_send.claim_request_file(found) is None
    assert wa._dequeue_external_send_request() is None
    assert found.exists() and marker.exists()


def test_an_ended_runs_sender_loop_claims_nothing(ipc):
    """A loop whose run has ended exits between items and leaves a waiting request file for the
    next run. MUTATION: the loop claims before it looks at its stop."""
    _write_request("waiting")
    stop = threading.Event()
    stop.set()
    loop = threading.Thread(target=wa._sender_loop, kwargs={"q": queue.Queue(), "stop": stop}, daemon=True)
    loop.start()
    loop.join(timeout=2.5)
    assert not loop.is_alive()
    assert [p.name.endswith("_waiting.json") for p in ipc.iterdir()] == [True]


def test_a_file_claimed_as_the_run_ends_is_handed_back(ipc, monkeypatch):
    """A loop that passed its stop check and claims a file just as its run ends drops its claim
    and leaves the request untouched for the next run's loop, instead of taking a request it
    will never send. MUTATION: keep the marker after a stop that came with the claim."""
    _write_request("for-the-next-run")
    (found,) = ipc.glob("*.json")
    before = found.read_bytes()
    stop = threading.Event()
    real_claim = whatsapp_send.claim_request_file

    def claim_as_the_run_ends(path):
        claimed = real_claim(path)
        stop.set()
        return claimed
    monkeypatch.setattr(whatsapp_send, "claim_request_file", claim_as_the_run_ends)
    assert wa._dequeue_external_send_request(stop) is None
    assert _leftovers(ipc) == [found.name]
    assert found.read_bytes() == before
    monkeypatch.setattr(whatsapp_send, "claim_request_file", real_claim)
    item = wa._dequeue_external_send_request(threading.Event())
    assert item is not None and item[4] == "for-the-next-run"


def test_a_failed_producer_ends_the_schedule(ipc, monkeypatch):
    """The fuzz's own harness: a producer that raises still releases its consumers, and the
    error reaches the test. MUTATION: set `produced` only after a successful run."""
    import sys
    before = set(threading.enumerate())
    calls = []

    def fails_on_the_third(req_id):
        calls.append(req_id)
        if len(calls) == 3:
            raise OSError("disk full")
        _write_request_real(req_id)
    module = sys.modules[__name__]
    _write_request_real = module._write_request
    monkeypatch.setattr(module, "_write_request", fails_on_the_third)
    rng = random.Random(1)
    rng.randint = lambda a, b: 2 if (a, b) == (2, 4) else 10
    with pytest.raises(OSError, match="disk full"):
        _claim_schedule(rng)
    left = [t for t in threading.enumerate() if t not in before and t.is_alive()]
    assert left == []


# -- Fuzz: the claim ------------------------------------------------------------------------------

def _claim_schedule(rng):
    """2 to 4 consumers drain while one producer writes 1 to 30 files at 0 to 2 ms gaps.
    Returns (written, taken)."""
    consumers = rng.randint(2, 4)
    count = rng.randint(1, 30)
    gaps = [rng.uniform(0, 0.002) for _ in range(count)]
    written, taken = [], []
    lock = threading.Lock()
    produced = threading.Event()
    failed = []

    def producer():
        # `produced` in any case: consumers waiting for it would otherwise poll forever and,
        # as non-daemon threads, hold the interpreter open.
        try:
            for gap in gaps:
                req_id = uuid.uuid4().hex
                _write_request(req_id)
                written.append(req_id)
                time.sleep(gap)
        except BaseException as e:  # noqa: BLE001 - raised again in the test thread
            failed.append(e)
        finally:
            produced.set()

    def consumer():
        mine = []
        while True:
            done = produced.is_set()
            _drain(mine)
            if done:
                break
            time.sleep(0.0005)
        with lock:
            taken.extend(mine)

    threads = [threading.Thread(target=producer)] + [threading.Thread(target=consumer) for _ in range(consumers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    if failed:
        raise failed[0]
    assert not any(t.is_alive() for t in threads)
    return written, taken


def test_claim_fuzz(ipc, mode):
    """Seeded draws of concurrent consumers against a producer, in both modes. Oracle: every
    req_id written is handed out exactly once, and the folder holds no `.json`, `.claim` or
    `.claimed` file at the end. `VAF_FUZZ_DRAWS` raises the draw count outside the suite.
    MUTATION: the rename claim back in `claim_request_file` -> the windows mode loses requests
    without a trace (`taken` < `written`, nothing left)."""
    draws = int(os.environ.get("VAF_FUZZ_DRAWS", "25"))
    seed = int(os.environ.get("VAF_FUZZ_SEED", "20261121"))
    master = random.Random(seed)
    failures = []
    for draw in range(draws):
        written, taken = _claim_schedule(random.Random(master.random()))
        left = _leftovers(ipc)
        if sorted(taken) != sorted(written) or left:
            failures.append((draw, len(written), len(taken), len(set(taken)), left[:3]))
    assert failures == [], f"seed {seed} ({mode}): {failures[:5]}"


def _unreadable_files_then_a_good_one(ipc):
    """Files that are not a request (not JSON, not an object, not UTF-8, nested deeper than the
    parser goes), named to sort before any real `time_ns()` reading, and a good one after them.
    Fixed names, not clock readings: on Windows before Python 3.13 `time.time_ns()` ticks every
    15.625 ms, so readings in a row are usually equal."""
    (ipc / "0000000000000000001_bad.json").write_text("{not json", encoding="utf-8")
    (ipc / "0000000000000000002_list.json").write_text(json.dumps([1, 2]), encoding="utf-8")
    (ipc / "0000000000000000003_bytes.json").write_bytes(b'{"req_id": "\xff\xfe"}')
    (ipc / "0000000000000000004_deep.json").write_bytes(b"[" * 100_000)
    _write_request("good")
    item = wa._dequeue_external_send_request()
    assert item is not None and item[4] == "good"
    assert _leftovers(ipc) == []


def test_an_unreadable_request_file_leaves_nothing_behind(ipc):
    """A file that is not JSON, not an object, not UTF-8 or nested past the parser's depth is
    removed with its marker and the next file is served. MUTATION: skip such a file without
    unlinking it; catch only `ValueError` around the parse (the deep file and its marker stay);
    decode inside the read's `OSError` branch (the non-UTF-8 file and its marker stay)."""
    _unreadable_files_then_a_good_one(ipc)


def test_the_request_order_does_not_depend_on_the_clock(ipc, monkeypatch):
    """The same, with every `time.time_ns()` reading inside one 15.625 ms tick, as on the
    Windows runner. MUTATION: name the list file `f"{time.time_ns() + 1}_list.json"` again ->
    it sorts after the good request and stays behind."""
    tick = 1_795_248_375_788_482_000 // 15_625_000 * 15_625_000
    monkeypatch.setattr(time, "time_ns", lambda: tick)
    _unreadable_files_then_a_good_one(ipc)


# -- After the claim: a read or an unlink that Windows refuses -------------------------------------

def test_a_request_that_cannot_be_read_yet_waits_for_the_next_pass(ipc, tmp_path, monkeypatch):
    """Another process holds the request while the claim's holder reads it (here a rename that
    is between taking the file and moving it, the hold Windows refuses an open during): the
    request stays, the marker goes, no result is written, and the next pass hands it out.
    MUTATION: delete the file when its read raises (the old `except Exception` branch)."""
    taken, release = threading.Event(), threading.Event()

    def hold(_src):
        taken.set()
        release.wait(10)
    seam = windows_file_semantics.install(monkeypatch, tmp_path, pause=hold)
    result = whatsapp_send.ipc_results_dir() / "r1.json"
    whatsapp_send.write_json_atomic(ipc / f"{time.time_ns()}_r1.json", {
        "req_id": "r1", "username": "alice", "chat_jid": "491700000042@s.whatsapp.net",
        "text": "hi", "response_path": str(result)})
    (found,) = ipc.glob("*.json")
    occupied = ipc / "occupied"
    occupied.write_bytes(b"")
    errors = []

    def holder():
        try:
            os.rename(found, occupied)
        except FileExistsError:
            pass
        except BaseException as e:  # noqa: BLE001 - reported in the test thread
            errors.append(e)
    t = threading.Thread(target=holder, daemon=True)
    t.start()
    assert taken.wait(10)
    try:
        assert wa._dequeue_external_send_request() is None
        assert seam.refusals >= 1
        assert _leftovers(ipc) == [found.name]
        assert not result.exists()
    finally:
        release.set()
        t.join(10)
    assert errors == []
    item = wa._dequeue_external_send_request()
    assert item is not None and item[4] == "r1"
    assert _leftovers(ipc) == []


def test_a_request_whose_unlink_is_refused_is_never_handed_out_twice(ipc, tmp_path, monkeypatch):
    """The claim's holder read the request, but a Windows holder (Defender, the indexer) refuses
    its unlink: the request is handed out once, its marker stays as the record, and no later
    pass hands it out again. MUTATION: drop the marker although the unlink failed."""
    seam = windows_file_semantics.install(monkeypatch, tmp_path)
    _write_request("once")
    (found,) = ipc.glob("*.json")
    with found.open("rb"):
        item = wa._dequeue_external_send_request()
        assert item is not None and item[4] == "once"
        assert seam.refusals >= 1
        assert wa._dequeue_external_send_request() is None
    assert wa._dequeue_external_send_request() is None
    assert _leftovers(ipc) == sorted([found.name, found.name + ".claim"])


def test_a_marker_a_scanner_holds_is_dropped_after_the_retry(ipc, tmp_path, monkeypatch):
    """A Windows scanner holds the fresh 0-byte marker as a loop whose run ends drops its claim:
    the unlink is refused once, the retry removes the marker, and the next run gets the request.
    MUTATION: unlink the marker in `drop_claim` without the retry - the marker stays and the
    request is never sent."""
    seam = windows_file_semantics.install(monkeypatch, tmp_path)
    windows_file_semantics.retry_like_windows(monkeypatch)
    _write_request("after-the-scan")
    (found,) = ipc.glob("*.json")
    stop = threading.Event()
    real_claim = whatsapp_send.claim_request_file
    readers = []

    def claim_held_by_a_scanner(path):
        marker = real_claim(path)
        readers.append(windows_file_semantics.hold_until_the_first_retry(monkeypatch, marker))
        stop.set()
        return marker
    monkeypatch.setattr(whatsapp_send, "claim_request_file", claim_held_by_a_scanner)
    assert wa._dequeue_external_send_request(stop) is None
    for reader in readers:
        reader.join(10)
    assert seam.refusals >= 1, "the scanner never stood in the drop's way"
    assert _leftovers(ipc) == [found.name]
    monkeypatch.setattr(whatsapp_send, "claim_request_file", real_claim)
    item = wa._dequeue_external_send_request(threading.Event())
    assert item is not None and item[4] == "after-the-scan"


# -- Where the result goes ------------------------------------------------------------------------

def _request_naming(ipc, response_path):
    whatsapp_send.write_json_atomic(ipc / f"{time.time_ns()}_r1.json", {
        "req_id": "r1", "username": "alice", "chat_jid": "491700000042@s.whatsapp.net",
        "text": "hi", "response_path": response_path})
    item = wa._dequeue_external_send_request()
    assert item is not None and item[2] == "hi" and _leftovers(ipc) == [], "the request itself is served"
    return item[6]


def test_a_result_goes_to_the_results_folder_only(ipc, tmp_path):
    """Writing a result replaces the file it goes to. A request that names another file is still
    sent, and no result is written. MUTATION: `Path(response_path)` unchecked -> the outside
    rows go red. MUTATION: take only the name of the given path -> red.
    MUTATION: accept a directory -> its row goes red."""
    results = whatsapp_send.ipc_results_dir()
    good = results / "r1.json"
    assert _request_naming(ipc, str(good)) == good.resolve()
    victim = tmp_path / "data" / "config.json"
    victim.write_text("keep", encoding="utf-8")
    (results / "sub").mkdir()
    outside = [str(victim), str(results / "sub"), str(results / ".." / ".." / "config.json"), str(results), "r1.json",
               str(results / "sub" / "r1.json"), "", str(tmp_path / "r1.json")]
    for given in outside:
        path = _request_naming(ipc, given)
        assert path is None, given
        wa._complete_send_request("r1", True, response_path=path)
    assert victim.read_text(encoding="utf-8") == "keep"
    assert [p.name for p in results.iterdir()] == ["sub"]


def _drawn_result_path(rng, results, outside):
    """One drawn value: a file of the folder, a way out of it, a link, or text no path can be."""
    name = rng.choice(["r.json", "..", ".", "a b.json", "\u00e4.json", "x" * rng.choice([10, 300, 5000]),
                       "nul\x00.json", "link.json", "dirlink", "sub", " r.json ", "~", "C:evil.json"])
    sep = rng.choice(["/", "\\"])
    parts = [rng.choice(["..", ".", "sub", "dirlink", "", "results", "requests"]) for _ in range(rng.randint(0, 4))]
    base = rng.choice([str(results), str(results.parent), str(outside), "", "/", "C:\\", "\\\\host\\share", "file://"])
    if rng.random() < 0.3:
        return str(results / rng.choice(["r.json", "ok-1.json", uuid.UUID(int=rng.getrandbits(128)).hex + ".json"]))
    return rng.choice([sep.join([base, *parts, name]), name, None, 7, ["r.json"], {"a": 1}, b"r.json"])


def _result_path_fuzz(tmp_path, draws, seed):
    results, outside = whatsapp_send.ipc_results_dir(), tmp_path / "outside"
    outside.mkdir()
    (outside / "target.json").write_text("keep", encoding="utf-8")
    (results / "sub").mkdir()
    try:
        os.symlink(outside / "target.json", results / "link.json")
        os.symlink(outside, results / "dirlink", target_is_directory=True)
    except OSError:
        pass  # no right to make links here: those names are then ordinary missing files
    rng = random.Random(seed)
    bad, inside = [], 0
    for i in range(draws):
        value = _drawn_result_path(rng, results, outside)
        try:
            got = wa._result_path(value)
        except Exception as e:  # noqa: BLE001 - "nothing raises" is the property
            bad.append((i, value, repr(e)[:80]))
            continue
        if got is None:
            continue
        inside += 1
        if os.path.dirname(os.path.realpath(got)) != os.path.realpath(results) or os.path.islink(got) or os.path.isdir(got):
            bad.append((i, value, str(got)))
    assert bad == [], (seed, len(bad), bad[:5])
    return inside


def test_result_path_fuzz(ipc, tmp_path):
    """Seeded draws of what a request may name (absolute, `..`, links, NUL, too long, both
    separators, no text at all). Oracle: the operating system's own `realpath`: the answer is
    None or a file, never a directory, directly in the results folder, and nothing raises. `VAF_FUZZ_DRAWS` raises
    the draw count outside the suite. MUTATION: `Path(value)` unchecked -> red."""
    inside = _result_path_fuzz(tmp_path, int(os.environ.get("VAF_FUZZ_DRAWS", "300")), 489)
    assert inside > 50, "the draws hardly ever name a file of the folder"


def test_the_producers_own_path_is_accepted(ipc, monkeypatch):
    """What `send_with_confirmation` writes comes back as its own path, or no send over a request
    file would ever be confirmed. MUTATION: refuse every path -> red."""
    monkeypatch.setattr(whatsapp_send, "read_bridge_state",
                        lambda: {"running": True, "usernames": ["alice"], "reply_rule": True})
    monkeypatch.setattr(whatsapp_send, "_in_process_sender", None)
    waited = []
    monkeypatch.setattr(whatsapp_send, "wait_for_external_send_result",
                        lambda path, **k: waited.append(path) or whatsapp_send.SENT_TEXTS[0])
    whatsapp_send.send_with_confirmation("alice", "491700000042@s.whatsapp.net", "hi",
                                         user_scope_id="ab12cd34-0000-4000-8000-000000000001")
    item = wa._dequeue_external_send_request()
    assert item[6] == Path(waited[0]).resolve()


# -- A request nobody waits for -------------------------------------------------------------------

SCOPE = "ab12cd34-0000-4000-8000-000000000001"
OLD_JID, SECOND = "491700000042@s.whatsapp.net", 1_000_000_000


@pytest.fixture
def lane(ipc, monkeypatch, tmp_path):
    """A process without the bridge next to one that runs it: the account's Node is a double, the
    state file is the bridge's own, Inbound is open, and the number in every request is registered
    by nobody (the owner has another one since)."""
    from vaf.core.channel_ingress_policy import set_front_office
    from vaf.core.config import Config
    from whatsapp_node_double import AnsweringNode
    state = {"local_admin_scope_id": "ab12cd34-0000-4000-8000-0000000000aa", "local_admin_username": "admin",
             "channel_ingress_policy": set_front_office(None, True, "whatsapp"),
             "whatsapp_config": {"enabled": True, "whitelist": [
                 {"phone_number": "+491700000077", "user_scope_id": SCOPE, "vaf_username": "alice"}]}}
    monkeypatch.setattr(Config, "get", classmethod(lambda cls, key, default=None: state.get(key, default)))
    monkeypatch.setattr(Config, "APP_DIR", tmp_path / "app")
    node = AnsweringNode()
    monkeypatch.setattr(wa, "_processes", {"alice": SimpleNamespace(stdin=node, poll=lambda: None)})
    monkeypatch.setattr(wa, "_scope_by_user", {"alice": SCOPE})
    monkeypatch.setattr(wa, "_append_chat_activity", lambda *a, **k: None)
    monkeypatch.setattr(whatsapp_send, "_in_process_sender", None)
    wa._write_bridge_state(True)
    return node


def _bridge_pass():
    """What the running bridge does with the folder: every request it hands out, sent."""
    while (item := wa._dequeue_external_send_request()) is not None:
        q = queue.Queue()
        q.put(item)
        q.put(None)
        wa._sender_loop(q, threading.Event())


def _request_file(ipc, written_ns, name=None, **more):
    path = ipc / (name or f"{written_ns}_r1.json")
    whatsapp_send.write_json_atomic(path, {
        "req_id": "r1", "username": "alice", "chat_jid": OLD_JID, "text": "a private note",
        "user_scope_id": SCOPE, **more})
    return path


@pytest.mark.parametrize("age_s, sent", [
    (0, True), (40, True), (50, False), (40 * 86400, False), (-40, True), (-3600, False)],
    ids=["new", "still-waited-for", "too-old", "weeks-old", "clock-a-little-back", "clock-set-back"])
def test_an_old_request_is_removed_not_sent(ipc, lane, age_s, sent):
    """The number is no longer the owner's, and with Inbound open the reply rule admits it: only
    the age keeps an old note from going there. The time is in the name of every version's
    request, so one without any new field is judged the same. MUTATION: drop the age check in the
    dequeue -> the old rows are written to the Node -> red."""
    path = _request_file(ipc, time.time_ns() - age_s * SECOND, allow_contact_send=False)
    _bridge_pass()
    assert [c["text"] for c in lane.asked()] == (["a private note"] if sent else [])
    assert not path.exists() and _leftovers(ipc) == []


def test_a_request_of_an_unknown_age_is_not_sent(ipc, lane):
    for name in ("r1.json", "x_r1.json", "\u0661\u0662_r1.json", "9" * 60 + "_r1.json"):
        _request_file(ipc, 0, name=name)
    _bridge_pass()
    assert lane.asked() == [] and _leftovers(ipc) == []


@pytest.mark.parametrize("what", ["text", "contact", "document"])
def test_a_request_that_timed_out_is_gone(ipc, lane, monkeypatch, tmp_path, what):
    """The sender takes its request back, so "not sent" stays true when a bridge comes later.
    MUTATION: leave the request in the folder on a timeout -> it is sent -> red."""
    monkeypatch.setattr(whatsapp_send, "LONGEST_WAIT", 0.2)
    more = {}
    if what == "document":
        (tmp_path / "report.txt").write_text("report", encoding="utf-8")
        more["document_path"] = str(tmp_path / "report.txt")
    out = whatsapp_send.send_with_confirmation("alice", OLD_JID, "a private note", timeout=0.05,
                                               allow_contact_send=what != "text", user_scope_id=SCOPE, **more)
    monkeypatch.setattr(whatsapp_send, "LONGEST_WAIT", 45.0)
    assert out == whatsapp_send.failure_text(whatsapp_send.NOT_TAKEN)
    assert _leftovers(ipc) == [] and not list(whatsapp_send.ipc_files_dir().glob("*"))
    _bridge_pass()
    assert lane.asked() == []


def test_no_sender_waits_longer_than_a_request_is_good_for(lane, monkeypatch):
    """A request older than `LONGEST_WAIT` is not sent, so a sender asking for more time gets no
    more than that. MUTATION: drop the bound on `timeout` -> red."""
    waits = []
    monkeypatch.setattr(whatsapp_send, "wait_for_external_send_result",
                        lambda path, *, timeout, **k: waits.append(timeout) or "Message sent via WhatsApp.")
    for asked in (15.0, 600.0):
        whatsapp_send.send_with_confirmation("alice", OLD_JID, "x", timeout=asked,
                                             allow_contact_send=True, user_scope_id=SCOPE)
    assert waits == [15.0, whatsapp_send.LONGEST_WAIT]


@pytest.mark.parametrize("moment", ["claimed", "taken"])
def test_a_request_the_bridge_has_is_answered_as_unconfirmed(ipc, lane, monkeypatch, moment):
    """The bridge claims the request at the very moment its sender gives up: it may be on its
    way, so the sender does not say "not sent". MUTATION: answer NOT_TAKEN without having won the
    claim -> red. MUTATION: count a request that is gone as withdrawn -> the second row is red."""
    waited = whatsapp_send.wait_for_external_send_result

    def bridge_is_first(*a, **k):
        out = waited(*a, **k)
        (path,) = ipc.glob("*.json")
        if moment == "claimed":
            assert whatsapp_send.claim_request_file(path) is not None
        else:
            assert wa._dequeue_external_send_request() is not None
        return out
    monkeypatch.setattr(whatsapp_send, "wait_for_external_send_result", bridge_is_first)
    out = whatsapp_send.send_with_confirmation("alice", OLD_JID, "hi", timeout=0.05, user_scope_id=SCOPE)
    assert out == whatsapp_send.SEND_UNCONFIRMED
    assert len(_leftovers(ipc)) == (2 if moment == "claimed" else 0)


def test_the_senders_wait_does_not_follow_the_wall_clock(ipc, monkeypatch):
    """MUTATION: count the wait by `time.time()` -> a clock set back prolongs it -> red."""
    import time as real
    naps, clock = [], iter(range(10 ** 9, 0, -3600))

    def sleep(seconds):
        naps.append(seconds)
        assert len(naps) < 100, "the wait goes on"
        real.sleep(0.005)
    monkeypatch.setattr(whatsapp_send, "time", SimpleNamespace(
        time=lambda: next(clock), monotonic=real.monotonic, time_ns=real.time_ns, sleep=sleep))
    assert whatsapp_send.wait_for_external_send_result(
        whatsapp_send.ipc_results_dir() / "none.json", timeout=0.05) == whatsapp_send.SEND_UNCONFIRMED


def test_an_unconfirmed_request_is_unclear_to_the_delivery(ipc, lane, monkeypatch):
    """The bridge took the request and says nothing: through the real sender, not a constant,
    the delivery hears that it may have arrived. MUTATION: put the "could not deliver" prefix on
    the timeout's answer -> it reads as refused -> red."""
    from vaf.core.messaging_connections import _via_whatsapp
    from vaf.core.outgoing_file import ArrivalUnknown
    monkeypatch.setattr(whatsapp_send, "LONGEST_WAIT", 0.3)
    took = []

    def bridge():
        while not took and time.monotonic() < end:
            item = wa._dequeue_external_send_request()
            took.extend([item] if item else [])
    end = time.monotonic() + 10
    worker = threading.Thread(target=bridge, daemon=True)
    worker.start()
    with pytest.raises(ArrivalUnknown):
        _via_whatsapp("alice", OLD_JID, SCOPE)[0]("hi")
    worker.join(10)
    assert len(took) == 1


@pytest.mark.parametrize("server", ["@hosted.lid", ":3@hosted.lid", "@lid"])
@pytest.mark.parametrize("what", ["text", "document", "voice"])
def test_a_hosted_lid_goes_to_the_node_as_a_plain_one(ipc, lane, tmp_path, server, what):
    """Baileys reads the digits of "<n>@hosted.lid" as a phone number when it sends. MUTATION:
    hand the Node the stored spelling -> the hosted rows go red."""
    part = tmp_path / "f.ogg"
    part.write_bytes(b"x")
    q = queue.Queue()
    q.put(("alice", "123456789012345" + server, "hi", str(part) if what == "voice" else None, None,
           str(part) if what == "document" else None, None, None, SCOPE))
    q.put(None)
    wa._sender_loop(q, threading.Event())
    assert [cmd["to"] for cmd in lane.asked()] == ["123456789012345@lid"]


def test_withdrawing_and_taking_never_both_win(ipc, mode):
    """MUTATION: unlink the request without claiming it -> both get it sooner or later -> red."""
    for i in range(150):
        _write_request(f"r{i}")
        (path,) = ipc.glob("*.json")
        barrier, got = threading.Barrier(2), {}

        def withdraw():
            barrier.wait()
            got["withdrawn"] = whatsapp_send.withdraw_request(path)

        def take():
            barrier.wait()
            got["taken"] = wa._dequeue_external_send_request() is not None
        threads = [threading.Thread(target=withdraw), threading.Thread(target=take)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        assert not (got["withdrawn"] and got["taken"]), i
        if not got["withdrawn"] and not got["taken"]:
            # The loser of the claim reads nothing this time; the bridge's next pass gets it.
            assert wa._dequeue_external_send_request() is not None
        assert _leftovers(ipc) == []


@pytest.mark.parametrize("pid, host, running", [
    ("own", "own", True), ("ended", "own", False), ("ended", "another", True), (None, None, True)],
    ids=["alive", "ended", "another-machine", "older-bridge"])
def test_a_state_whose_process_ended_is_not_running(ipc, lane, monkeypatch, pid, host, running):
    """VAF's tray ends its process at once, without the bridge's last word. MUTATION: believe the
    file -> the second row is red and a send waits its whole time for nobody."""
    import psutil
    state = json.loads(whatsapp_send.ipc_state_path().read_text(encoding="utf-8"))
    assert state["pid"] == os.getpid()
    if pid == "ended":
        monkeypatch.setattr(psutil, "pid_exists", lambda p: p != state["pid"])
    if host == "another":
        state["host"] = "elsewhere"
    if pid is None:
        del state["pid"], state["host"]
    whatsapp_send.write_json_atomic(whatsapp_send.ipc_state_path(), state)
    assert whatsapp_send.read_bridge_state()["running"] is running
