# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Calculated reads: `vaf.read_workbook(..., calculate=)` and the cache and gates behind it
(vaf/core/workbook_calc_cache.py).

A workbook written by a program that does not calculate holds its formulas without values.
With ``calculate="on"`` the read runs the recalculation pass once for the file's bytes and
reads the window from the bytes it returned; the file is never written, the result is kept
per account and revision, and LibreOffice starts at most as often as the gates allow.

LibreOffice is tests/fake_soffice.py (42 for every formula it calculates), run through the
real workbook worker unless a test says otherwise; the real one is used where present
(`test_real_libreoffice_values`). The gate tests drive `calculated_bytes` with a stand-in
pass, so no worker and no child runs there.

MUTATIONS, each turns the named test red:
- default ``calculate="on"`` -> test_the_default_read_is_todays;
- read the first read's model instead of the calculated bytes, or keep the old sentence
  -> test_on_shows_the_calculated_values;
- write the calculated bytes to the file or beside it -> test_the_file_is_never_written;
- drop the cache store, or key on the path instead of the revision
  -> test_one_calculation_per_revision;
- drop queue_key from the key, or pass queue_key=None to the pass
  -> test_accounts_never_share_a_calculation;
- let ``cached`` fall through to a calculation -> test_cached_never_starts_a_calculation;
- cache ``busy``, never cache failures, or skip the size check
  -> test_fallbacks_keep_the_files_values_and_say_why, test_terminal_failures_are_remembered,
  test_busy_and_no_time_are_not_remembered;
- take only the LibreOffice turn (no read turn) -> test_one_read_calculation_at_a_time;
- no waiter bound -> test_past_the_waiters_the_answer_is_busy_at_once;
- remove the refund -> test_the_rate_is_per_account_and_refunded_when_no_pass_ran;
- remove the single flight -> test_concurrent_reads_of_one_key_start_one_calculation;
- remove the per-account eviction, or ignore CALC_IDLE_S -> test_the_cache_is_bounded.
"""
import io
import os
import threading
import time
from pathlib import Path

import pytest

from workbook_packages import fake_recalculator

openpyxl = pytest.importorskip("openpyxl")

import vaf  # noqa: E402
from vaf.core import workbook_calc_cache, workbook_recalc  # noqa: E402
from vaf.core.workbook_recalc import WorkbookRecalc  # noqa: E402

EURO = '#,##0.00\\ "€"'


@pytest.fixture(autouse=True)
def _workers_on(monkeypatch):
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "auto")
    monkeypatch.setattr("vaf.core.memory_admission.host_mem_available_mb", lambda: 64_000)
    workbook_recalc._found.clear()
    workbook_calc_cache.reset()
    yield
    workbook_recalc._found.clear()
    workbook_calc_cache.reset()


def _book(opening: float = 312.40, extra_rows: int = 0) -> bytes:
    """The shape of a script-written cash book: an overview whose amounts are SUMIFS over a
    bookings sheet, a total, a literal amount and one INFO, which is never calculated here.
    openpyxl writes every formula without a value."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Overview 2025"
    rows = [("Item", "Amount"), ("Opening", opening),
            ("Rent", "=SUMIFS('Bookings 2025'!B2:B5,'Bookings 2025'!A2:A5,A3)"),
            ("Food", "=SUMIFS('Bookings 2025'!B2:B5,'Bookings 2025'!A2:A5,A4)"),
            ("Total", "=SUM(B2:B4)"), ("System", '=INFO("system")')]
    for row in rows:
        ws.append(list(row))
    for ref in ("B2", "B3", "B4", "B5"):
        ws[ref].number_format = EURO
    for i in range(extra_rows):
        ws.cell(row=7 + i, column=1, value=f"row {7 + i}")
    bookings = wb.create_sheet("Bookings 2025")
    for row in (("Category", "Amount"), ("Rent", 900), ("Food", 22.5), ("Rent", 22.5),
                ("Food", 25), ("Sum", "=SUM(B2:B5)")):
        bookings.append(list(row))
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _write(tmp_path, data: bytes, name: str = "book.xlsx") -> Path:
    folder = tmp_path / "home-ab12cd34"
    folder.mkdir(exist_ok=True)
    target = folder / name
    target.write_bytes(data)
    return target


def _cells(model) -> dict:
    return {c.ref: c for c in model.sheet.cells}


def _uncached_warnings(model) -> list:
    return [w for w in model.warnings if w.code == "no_cached_values"]


class _Starts:
    """Counts the calculator passes reads start, with the arguments each got."""

    def __init__(self, monkeypatch):
        self.calls = []
        real = workbook_recalc._recalculate_package

        def counted(package, **kwargs):
            self.calls.append(kwargs)
            return real(package, **kwargs)

        monkeypatch.setattr(workbook_recalc, "_recalculate_package", counted)

    def __len__(self):
        return len(self.calls)


# ---- AC 1: the default is today's read ----------------------------------------------------------

def test_the_default_read_is_todays(tmp_path, monkeypatch):
    """Without ``calculate`` the model and the text are exactly what the file holds, with a
    calculator present: no pass starts, ``calculation`` is None, the old sentence stands.
    MUTATION: default ``calculate="on"`` - red."""
    fake_recalculator(monkeypatch)
    starts = _Starts(monkeypatch)
    target = _write(tmp_path, _book())
    model = vaf.read_workbook(target, locale="de")
    explicit = vaf.read_workbook(target, locale="de", calculate="off")
    assert model.to_dict() == explicit.to_dict()
    assert model.calculation is None
    assert _cells(model)["B3"].display == "" and _cells(model)["B2"].display == "312,40 €"
    assert [w.message for w in _uncached_warnings(model)] == [
        "Formulas in this window have no value saved in the file; they are shown empty and "
        "are not calculated here."]
    text = vaf.workbook_text(target)
    assert text == vaf.workbook_text(target, calculate="off")
    assert "calculated by VAF" not in text and "are not calculated here" in text
    assert len(starts) == 0


# ---- AC 2: the calculated values ----------------------------------------------------------------

def test_on_shows_the_calculated_values(tmp_path, monkeypatch):
    """The formula cells show the calculator's values in the file's number format, the
    calculation names its engine and counts, and the INFO cell stays empty with a sentence
    that no longer says "not calculated here". MUTATION: read the first read's model
    instead of the calculated bytes - red; keep the old sentence - red."""
    fake_recalculator(monkeypatch)
    target = _write(tmp_path, _book())
    model = vaf.read_workbook(target, locale="de", calculate="on", queue_key="acct-a")
    cells = _cells(model)
    assert cells["B3"].display == "42,00 €" and cells["B4"].display == "42,00 €"
    assert cells["B5"].display == "42,00 €" and cells["B2"].display == "312,40 €"
    assert cells["B3"].formula.startswith("=SUMIFS(")
    calc = model.calculation
    assert (calc.state, calc.engine, calc.reason_code) == ("calculated", "host", "")
    assert (calc.formulas, calc.calculated, calc.not_calculated) == (5, 4, 1)
    assert cells["B6"].display == "" and cells["B6"].formula == '=INFO("system")'
    (warning,) = _uncached_warnings(model)
    assert "not calculated here" not in warning.message
    assert warning.message.startswith("Formulas in this window have no value: VAF did not "
                                      "calculate them")
    assert model.to_dict()["calculation"]["state"] == "calculated"


# ---- AC 3: the file is never written ------------------------------------------------------------

def _state(target: Path) -> tuple:
    st = target.stat()
    return target.read_bytes(), st.st_size, st.st_mtime_ns, sorted(os.listdir(target.parent))


def test_the_file_is_never_written(tmp_path, monkeypatch):
    """A calculated read, a read from the kept calculation and a failed calculation leave
    the file's bytes, size and time as they were, and no new entry in its folder.
    MUTATION: write the calculated bytes to the file or beside it - red."""
    fake_recalculator(monkeypatch)
    target = _write(tmp_path, _book())
    other = _write(tmp_path, _book(opening=1.0), "other.xlsx")
    before, before_other = _state(target), _state(other)
    assert vaf.read_workbook(target, calculate="on").calculation.state == "calculated"
    assert vaf.read_workbook(target, sheet=1, calculate="on").calculation.state == "calculated"
    assert vaf.workbook_text(target, calculate="cached").count("42") >= 1
    fake_recalculator(monkeypatch, "exit1")
    failed = vaf.read_workbook(other, calculate="on")
    assert (failed.calculation.state, failed.calculation.reason_code) == ("failed", "no_result")
    assert _state(target) == before and _state(other) == before_other


# ---- AC 4: one calculation per revision ---------------------------------------------------------

def test_one_calculation_per_revision(tmp_path, monkeypatch):
    """After the first calculated read, further reads of any sheet and page of the same bytes
    by the same account, ``on`` or ``cached``, start no calculator and show its values; a
    new revision of the same file calculates again. MUTATION: drop the cache store - red;
    key on the path instead of the revision - red."""
    fake_recalculator(monkeypatch)
    starts = _Starts(monkeypatch)
    target = _write(tmp_path, _book(extra_rows=4))
    first = vaf.read_workbook(target, calculate="on", queue_key="acct-a", max_rows=4)
    assert _cells(first)["B3"].display == "42.00 €" and len(starts) == 1
    for mode in ("on", "cached"):
        for sheet, first_row in ((0, 1), (0, 5), (1, 1), (1, 4)):
            model = vaf.read_workbook(target, sheet=sheet, first_row=first_row, max_rows=4,
                                      calculate=mode, queue_key="acct-a")
            assert model.calculation.state == "calculated", (mode, sheet, first_row)
            if (sheet, first_row) == (1, 4):
                assert _cells(model)["B6"].display == "42"
    assert len(starts) == 1
    target.write_bytes(_book(opening=313.40, extra_rows=4))
    again = vaf.read_workbook(target, calculate="on", queue_key="acct-a", max_rows=4)
    assert _cells(again)["B2"].display == "313.40 €" and _cells(again)["B3"].display == "42.00 €"
    assert len(starts) == 2


# ---- AC 5: accounts never share ------------------------------------------------------------------

def test_accounts_never_share_a_calculation(tmp_path, monkeypatch):
    """The same bytes read by two accounts: each starts its own calculation, with its own
    ``queue_key`` on the ``recalc`` request of the workbook queue, and its own rate. MUTATION:
    drop queue_key from the key - red; pass queue_key=None to the pass - red."""
    from vaf.core import workbook_pool
    fake_recalculator(monkeypatch)
    starts = _Starts(monkeypatch)
    keys = []
    real = workbook_pool.recalc_package

    def recalc_package(source, request, **kwargs):
        keys.append(kwargs.get("queue_key"))
        return real(source, request, **kwargs)

    monkeypatch.setattr(workbook_pool, "recalc_package", recalc_package)
    target = _write(tmp_path, _book())
    for key in ("acct-a", "acct-b", "acct-a", "acct-b"):
        model = vaf.read_workbook(target, calculate="on", queue_key=key)
        assert _cells(model)["B3"].display == "42.00 €"
    assert len(starts) == 2 and keys == ["acct-a", "acct-b"]
    # Account A past its rate leaves account B's untouched.
    monkeypatch.setattr(workbook_calc_cache, "CALC_PER_KEY", 1)
    workbook_calc_cache.reset()
    target.write_bytes(_book(opening=5.0))
    assert vaf.read_workbook(target, calculate="on", queue_key="acct-a").calculation.state \
        == "calculated"
    target.write_bytes(_book(opening=6.0))
    busy = vaf.read_workbook(target, calculate="on", queue_key="acct-a").calculation
    assert (busy.state, busy.reason_code) == ("failed", "busy")
    assert vaf.read_workbook(target, calculate="on", queue_key="acct-b").calculation.state \
        == "calculated"


# ---- AC 6: cached never starts one --------------------------------------------------------------

def test_cached_never_starts_a_calculation(tmp_path, monkeypatch):
    """``cached`` on a miss returns the file's own values as ``pending``, in the model and in
    the text; with the setting off it says ``off``; a window without a formula lacking its
    value has no calculation. MUTATION: let ``cached`` fall through to a calculation, in
    the model reader or in the text reader - red."""
    fake_recalculator(monkeypatch)
    starts = _Starts(monkeypatch)
    target = _write(tmp_path, _book())
    pending = vaf.read_workbook(target, calculate="cached")
    assert pending.calculation.state == "pending" and _cells(pending)["B3"].display == ""
    (warning,) = _uncached_warnings(pending)
    assert warning.message == ("Formulas in this window have no value saved in the file; they "
                               "are shown empty.")
    clean = vaf.read_workbook(target, calculate="cached", max_cols=1)
    assert clean.calculation is None and not _uncached_warnings(clean)
    text = vaf.workbook_text(target, calculate="cached")
    assert "3 | Rent | [=SUMIFS(" in text and "calculated by VAF" not in text
    assert "they are shown empty." in text and "VAF could not calculate" not in text
    monkeypatch.setenv("VAF_WORKBOOK_RECALC", "off")
    off = vaf.read_workbook(target, calculate="cached")
    assert (off.calculation.state, off.calculation.reason_code) == ("off", "off")
    off_text = vaf.workbook_text(target, calculate="cached")
    assert ("VAF could not calculate them here: "
            f"{workbook_recalc.REASONS['off']}.") in off_text
    assert len(starts) == 0


# ---- AC 7: fallbacks ------------------------------------------------------------------------------

def _strict_host(monkeypatch):
    calculator = fake_recalculator(monkeypatch)
    strict = {**calculator, "strict": True}
    monkeypatch.setattr(workbook_recalc, "find_recalculator", lambda mode=None: dict(strict))


def _none(monkeypatch):
    monkeypatch.setattr(workbook_recalc, "find_recalculator", lambda mode=None: None)


@pytest.mark.parametrize("setup, state, reason", [
    (lambda mp: mp.setenv("VAF_WORKBOOK_RECALC", "off"), "off", "off"),
    (lambda mp: (_none(mp), mp.setenv("VAF_WORKBOOK_RECALC", "auto")), "unavailable",
     "unavailable"),
    (lambda mp: (_none(mp), mp.setenv("VAF_WORKBOOK_RECALC", "container")), "unavailable",
     "no_container"),
    (lambda mp: (_none(mp), mp.setenv("VAF_WORKBOOK_RECALC", "host")), "unavailable",
     "no_soffice"),
    (lambda mp: fake_recalculator(mp, "sleep", max_s=3), "failed", "timeout"),
    (_strict_host, "failed", "refused_copy"),
    (lambda mp: (fake_recalculator(mp), mp.setenv("VAF_WORKBOOK_WORKERS", "0"),
                 mp.setattr(workbook_recalc, "DEPENDENCY_WORK", 5)), "failed", "too_complex"),
    (lambda mp: (fake_recalculator(mp),
                 mp.setattr(workbook_calc_cache, "CALC_ENTRY_MAX_BYTES", 1_000)),
     "failed", "too_large"),
])
def test_fallbacks_keep_the_files_values_and_say_why(tmp_path, monkeypatch, setup, state,
                                                     reason):
    """Every way a calculation does not happen keeps the file's own values and names its
    reason, in the model and in the sentence. A file over CALC_ENTRY_MAX_BYTES is refused
    before any work. MUTATION: skip the size check - red (a pass starts)."""
    setup(monkeypatch)
    starts = _Starts(monkeypatch)
    book = _book()
    if reason == "refused_copy":
        wb = openpyxl.load_workbook(io.BytesIO(book))
        wb["Overview 2025"]["C1"] = '="cells"&1'
        out = io.BytesIO()
        wb.save(out)
        book = out.getvalue()
    target = _write(tmp_path, book)
    started = time.monotonic()
    model = vaf.read_workbook(target, calculate="on")
    assert time.monotonic() - started < 30
    assert (model.calculation.state, model.calculation.reason_code) == (state, reason)
    assert _cells(model)["B3"].display == "" and _cells(model)["B2"].display == "312.40 €"
    (warning,) = _uncached_warnings(model)
    assert warning.message.endswith(f"VAF could not calculate them here: "
                                    f"{workbook_recalc.REASONS[reason]}.")
    if reason in ("off", "too_large"):
        assert len(starts) == 0


class _Clock:
    def __init__(self):
        self.now = 1_000.0

    def __call__(self):
        return self.now


@pytest.mark.parametrize("mode, reason", [("exit1", "no_result"), ("sleep", "timeout")])
def test_terminal_failures_are_remembered(tmp_path, monkeypatch, mode, reason):
    """A failure that repeats on the same bytes is remembered for CALC_FAILED_S: no second
    pass inside it, one after it. MUTATION: never cache failures - red."""
    fake_recalculator(monkeypatch, mode, max_s=3)
    clock = _Clock()
    workbook_calc_cache.reset(clock)
    starts = _Starts(monkeypatch)
    target = _write(tmp_path, _book())
    for _ in range(2):
        model = vaf.read_workbook(target, calculate="on")
        assert (model.calculation.state, model.calculation.reason_code) == ("failed", reason)
    assert vaf.read_workbook(target, calculate="cached").calculation.reason_code == reason
    assert len(starts) == 1
    clock.now += workbook_calc_cache.CALC_FAILED_S - 1
    vaf.read_workbook(target, calculate="on")
    assert len(starts) == 1
    clock.now += 2
    fake_recalculator(monkeypatch)
    assert vaf.read_workbook(target, calculate="on").calculation.state == "calculated"
    assert len(starts) == 2


def test_busy_and_no_time_are_not_remembered(tmp_path, monkeypatch):
    """``busy`` (both LibreOffice turns taken) and ``no_time`` are transient: the next read
    tries again. MUTATION: cache ``busy`` - red."""
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "0")
    fake_recalculator(monkeypatch)
    starts = _Starts(monkeypatch)
    target = _write(tmp_path, _book())
    monkeypatch.setattr(workbook_recalc, "RECALC_WAIT_S", 0.2)
    taken = [workbook_recalc._slots.acquire(timeout=5) for _ in range(workbook_recalc.RECALC_CHILDREN)]
    try:
        busy = vaf.read_workbook(target, calculate="on").calculation
    finally:
        for got in taken:
            if got:
                workbook_recalc._slots.release()
    assert (busy.state, busy.reason_code) == ("failed", "busy")
    fake_recalculator(monkeypatch, max_s=1)
    short = vaf.read_workbook(target, calculate="on").calculation
    assert (short.state, short.reason_code) == ("failed", "no_time")
    fake_recalculator(monkeypatch)
    assert vaf.read_workbook(target, calculate="on").calculation.state == "calculated"
    assert len(starts) == 3


# ---- AC 8: the gates, with a stand-in pass ---------------------------------------------------

class _Package:
    max_bytes = 1 << 20

    def __init__(self, size: int = 100):
        self.size = size


class _Pass:
    """A stand-in for the recalculation pass: sets ``entered`` when a pass starts, blocks
    until ``go`` is set, counts how many run at once, answers ``state`` with ``size``
    bytes."""

    def __init__(self, monkeypatch, state: str = "calculated", size: int = 10,
                 reason: str = ""):
        self.go = threading.Event()
        self.entered = threading.Event()
        self.lock = threading.Lock()
        self.running = self.most = self.calls = 0
        self.state, self.size, self.reason = state, size, reason
        monkeypatch.setattr(workbook_recalc, "_recalculate_package", self)

    def __call__(self, package, **kwargs):
        with self.lock:
            self.calls += 1
            self.running += 1
            self.most = max(self.most, self.running)
        self.entered.set()
        try:
            assert self.go.wait(20)
            data = b"x" * self.size if self.state == "calculated" else b""
            return WorkbookRecalc(state=self.state, engine="host", reason_code=self.reason,
                                  data=data)
        finally:
            with self.lock:
                self.running -= 1


def _read(revision: str, account: str = "acct-a"):
    return workbook_calc_cache.calculated_bytes(
        _Package(), revision, queue_key=account, max_bytes=_Package.max_bytes,
        max_unpacked_bytes=1, max_cells=1)


def _threads(calls) -> tuple:
    results, threads = {}, []
    for name, call in calls:
        thread = threading.Thread(target=lambda n=name, c=call: results.__setitem__(n, c()))
        thread.start()
        threads.append(thread)
    return results, threads


def _until(condition, timeout: float = 10.0) -> None:
    """Wait until ``condition()`` holds, at most ``timeout`` seconds: the threads' order is
    taken from the store's own state (who runs, who waits), never from a fixed sleep."""
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "the threads never reached the expected state"
        time.sleep(0.005)


def _store_sizes() -> dict:
    return workbook_calc_cache._STORE.sizes()


@pytest.fixture
def gates(monkeypatch):
    monkeypatch.setenv("VAF_WORKBOOK_RECALC", "auto")
    monkeypatch.setattr(workbook_recalc, "RECALC_WAIT_S", 15)
    workbook_calc_cache.reset()
    return monkeypatch


def test_one_read_calculation_at_a_time(gates):
    """Three reads of three workbooks: their calculations run one after the other, never two
    at once, and each gets its own values. MUTATION: take only the LibreOffice turn - red."""
    fake = _Pass(gates)
    results, threads = _threads([(r, lambda r=r: _read(r)) for r in ("r1", "r2", "r3")])
    _until(lambda: fake.entered.is_set() and _store_sizes()["waiting"] == 2)
    assert fake.running == 1
    fake.go.set()
    for thread in threads:
        thread.join(20)
    assert fake.most == 1 and fake.calls == 3
    assert all(results[r][1].state == "calculated" and results[r][0] == b"x" * 10
               for r in ("r1", "r2", "r3"))
    assert workbook_calc_cache._STORE.sizes()["running"] == 0
    assert workbook_calc_cache._STORE.sizes()["waiting"] == 0


def test_past_the_waiters_the_answer_is_busy_at_once(gates):
    """With CALC_WAITERS requests waiting, the next one is ``busy`` at once, uncharged, and
    the ones that waited still get their values. MUTATION: no waiter bound - red."""
    gates.setattr(workbook_calc_cache, "CALC_WAITERS", 1)
    fake = _Pass(gates)
    results, threads = _threads([("r1", lambda: _read("r1"))])
    _until(fake.entered.is_set)
    more, more_threads = _threads([("r2", lambda: _read("r2"))])
    _until(lambda: _store_sizes()["waiting"] == 1)
    started = time.monotonic()
    data, busy = _read("r3")
    assert time.monotonic() - started < 1
    assert data is None and (busy.state, busy.reason_code) == ("failed", "busy")
    fake.go.set()
    for thread in threads + more_threads:
        thread.join(20)
    assert results["r1"][1].state == "calculated" and more["r2"][1].state == "calculated"
    # r3 was refunded: two units charged, for the two passes that ran.
    assert workbook_calc_cache._STORE.charged("acct-a") == 2


def test_the_rate_is_per_account_and_refunded_when_no_pass_ran(gates):
    """An account starts at most CALC_PER_KEY calculations per window; past it the answer is
    ``busy`` and no pass runs. A start after which no pass ran (``unavailable``) gives its
    unit back. MUTATION: remove the refund - red."""
    gates.setattr(workbook_calc_cache, "CALC_PER_KEY", 2)
    workbook_calc_cache.reset()
    fake = _Pass(gates, state="unavailable", reason="unavailable")
    fake.go.set()
    for k in range(3):
        assert _read(f"u{k}")[1].state == "unavailable"
    assert workbook_calc_cache._STORE.charged("acct-a") == 0
    fake.state = "calculated"
    assert _read("c1")[1].state == "calculated" and _read("c2")[1].state == "calculated"
    calls = fake.calls
    data, busy = _read("c3")
    assert data is None and busy.reason_code == "busy" and fake.calls == calls
    assert _read("c3", account="acct-b")[1].state == "calculated"


def test_concurrent_reads_of_one_key_start_one_calculation(gates):
    """Four reads of the same bytes at once: one pass, and all four get its bytes.
    MUTATION: remove the single flight - red."""
    fake = _Pass(gates)
    results, threads = _threads([(k, lambda: _read("same")) for k in range(4)])
    _until(lambda: fake.entered.is_set() and _store_sizes()["waiting"] == 3)
    fake.go.set()
    for thread in threads:
        thread.join(20)
    assert fake.calls == 1
    assert all(results[k] == (b"x" * 10, results[0][1]) for k in range(4))


# ---- AC 9: the bounds ------------------------------------------------------------------------------

def test_the_cache_is_bounded(gates):
    """Kept bytes stay within CALC_CACHE_BYTES in all and CALC_CACHE_KEY_BYTES per account,
    entries within CALC_CACHE_ENTRIES, and an entry unused for CALC_IDLE_S is gone.
    MUTATION: remove the per-account eviction - red; ignore CALC_IDLE_S - red."""
    gates.setattr(workbook_calc_cache, "CALC_CACHE_BYTES", 100)
    gates.setattr(workbook_calc_cache, "CALC_CACHE_KEY_BYTES", 60)
    gates.setattr(workbook_calc_cache, "CALC_CACHE_ENTRIES", 4)
    clock = _Clock()
    workbook_calc_cache.reset(clock)
    fake = _Pass(gates, size=25)
    fake.go.set()
    store = workbook_calc_cache._STORE
    for k in range(3):
        _read(f"a{k}", "acct-a")
        clock.now += 1
        sizes = store.sizes()
        assert sizes["accounts"].get("acct-a", 0) <= 60 and sizes["bytes"] <= 100
    assert [key[1] for key in store.keys()] == ["a1", "a2"]
    for k in range(3):
        _read(f"b{k}", "acct-b")
        clock.now += 1
        sizes = store.sizes()
        assert sizes["bytes"] <= 100 and sizes["entries"] <= 4
        assert all(size <= 60 for size in sizes["accounts"].values())
    assert workbook_calc_cache.lookup("b2", queue_key="acct-b", max_bytes=_Package.max_bytes,
                                      max_unpacked_bytes=1, max_cells=1) is not None
    clock.now += workbook_calc_cache.CALC_IDLE_S + 1
    assert workbook_calc_cache.lookup("b2", queue_key="acct-b", max_bytes=_Package.max_bytes,
                                      max_unpacked_bytes=1, max_cells=1) is None
    assert store.sizes()["entries"] == 0 and store.sizes()["bytes"] == 0


def test_a_result_larger_than_an_accounts_share_is_used_once(gates):
    """Calculated bytes larger than an account's share serve the read that made them and are
    not kept."""
    gates.setattr(workbook_calc_cache, "CALC_CACHE_KEY_BYTES", 5)
    workbook_calc_cache.reset()
    fake = _Pass(gates, size=25)
    fake.go.set()
    data, calc = _read("big")
    assert data == b"x" * 25 and calc.state == "calculated"
    assert workbook_calc_cache._STORE.sizes()["entries"] == 0


# ---- AC 16: the real LibreOffice ----------------------------------------------------------------

def _real_lane(lane: str) -> bool:
    workbook_recalc._found.clear()
    try:
        return workbook_recalc._discover(lane) is not None
    finally:
        workbook_recalc._found.clear()


@pytest.mark.parametrize("lane", ["container", "host"])
def test_real_libreoffice_values(tmp_path, monkeypatch, lane):
    """Where a lane exists: the SUMIFS cells across sheets read with ``calculate="on"`` show
    LibreOffice's values (Rent 900 + 22.50, Food 22.50 + 25, the total with the literal
    312.40), the INFO cell stays empty, and the file is unchanged."""
    from vaf.core import workbook_worker
    if not _real_lane(lane):
        pytest.skip(f"no {lane} lane here")
    if lane == "host" and workbook_worker.neutral_temp() is None:
        # The INFO cell holds letters the strict host rule refuses (refused_copy).
        pytest.skip("the strict host rule takes this workbook (no neutral folder): tested "
                    "on its own")
    monkeypatch.setenv("VAF_WORKBOOK_RECALC", lane)
    target = _write(tmp_path, _book())
    before = _state(target)
    model = vaf.read_workbook(target, locale="de", calculate="on", queue_key="acct-a")
    cells = _cells(model)
    assert (model.calculation.state, model.calculation.engine) == ("calculated", lane)
    assert (cells["B3"].display, cells["B4"].display, cells["B5"].display) == (
        "922,50 €", "47,50 €", "1.282,40 €")
    assert cells["B6"].display == ""
    assert _state(target) == before


# ---- round 1: the joiners, the transient start failure, the sentinel, the sweep, the time --------

class _Moved(_Pass):
    """A pass whose bytes were another revision (the file changed in place meanwhile)."""

    def __call__(self, package, **kwargs):
        result = super().__call__(package, **kwargs)
        result.source_revision = "moved"
        return result


def _lookup(revision: str, account: str = "acct-a"):
    return workbook_calc_cache.lookup(revision, queue_key=account, max_bytes=_Package.max_bytes,
                                      max_unpacked_bytes=1, max_cells=1)


def test_a_file_changed_in_place_is_kept_under_its_own_revision(gates):
    """The pass read other bytes than the revision looked up: the read that calculated gets
    the result, it is kept under the bytes' own revision (the old one misses, the new one
    hits), and a read that joined for the old revision gets ``busy``, uncharged, never the
    other bytes' values. MUTATION: keep it under the looked-up key - red; hand the joiners
    the leader's bytes - red."""
    fake = _Moved(gates)
    results, threads = _threads([("leader", lambda: _read("old"))])
    _until(fake.entered.is_set)
    joined, joined_threads = _threads([("joiner", lambda: _read("old"))])
    _until(lambda: _store_sizes()["waiting"] == 1)
    fake.go.set()
    for thread in threads + joined_threads:
        thread.join(20)
    assert fake.calls == 1
    assert results["leader"][0] == b"x" * 10 and results["leader"][1].state == "calculated"
    data, calc = joined["joiner"]
    assert data is None and (calc.state, calc.reason_code) == ("failed", "busy")
    assert _lookup("old") is None
    assert _lookup("moved") == (b"x" * 10, results["leader"][1])
    assert workbook_calc_cache._STORE.charged("acct-a") == 1


@pytest.mark.parametrize("message, remembered", [
    ("start", False), ("protocol", True)])
def test_a_worker_that_cannot_start_is_not_remembered(gates, message, remembered):
    """No worker could start: that is this machine's state, not the file's, so the read is
    ``busy``, refunded and not remembered; a worker that answered out of protocol is the
    file's doing and is remembered as ``no_result``. MUTATION: remember a start failure -
    red."""
    from vaf.core.workbook_pool import _NOT_STARTED, _OUT_OF_PROTOCOL, ReaderUnavailable
    text = _NOT_STARTED if message == "start" else _OUT_OF_PROTOCOL

    def broken(package, **kwargs):
        raise ReaderUnavailable(text)

    gates.setattr(workbook_recalc, "_recalculate_package", broken)
    data, calc = _read("r1")
    assert data is None
    if remembered:
        assert calc.reason_code == "no_result" and _lookup("r1") is not None
        assert workbook_calc_cache._STORE.charged("acct-a") == 1
    else:
        assert calc.reason_code == "busy" and _lookup("r1") is None
        assert workbook_calc_cache._STORE.charged("acct-a") == 0


def test_the_none_account_evicts_only_its_own_entries(gates):
    """``queue_key`` None is the local admin's account: past its share it gives up its own
    oldest entry, never another account's. MUTATION: use None as "every account" in the
    eviction - red."""
    gates.setattr(workbook_calc_cache, "CALC_CACHE_KEY_BYTES", 50)
    clock = _Clock()
    workbook_calc_cache.reset(clock)
    fake = _Pass(gates, size=20)
    fake.go.set()
    _read("b0", "acct-b")
    clock.now += 1
    for k in range(3):
        _read(f"n{k}", None)
        clock.now += 1
    keys = [(key[0], key[1]) for key in workbook_calc_cache._STORE.keys()]
    assert ("acct-b", "b0") in keys
    assert [k for k in keys if k[0] is None] == [(None, "n1"), (None, "n2")]


def test_an_idle_server_drops_its_calculations_without_a_read(gates):
    """Kept figures do not wait for the next read to idle out: a sweep drops them.
    MUTATION: never arm the sweep - red."""
    gates.setattr(workbook_calc_cache, "CALC_SWEEP_S", 0.05)
    clock = _Clock()
    workbook_calc_cache.reset(clock)
    fake = _Pass(gates)
    fake.go.set()
    _read("r1")
    store = workbook_calc_cache._STORE
    assert store.sizes()["entries"] == 1
    clock.now += workbook_calc_cache.CALC_IDLE_S + 1
    deadline = time.monotonic() + 5
    while store.sizes()["entries"] and time.monotonic() < deadline:
        time.sleep(0.02)
    assert store.sizes()["entries"] == 0 and store.sizes()["bytes"] == 0
    assert store._sweeper is None


def test_an_account_has_a_time_budget_for_the_read_turn(gates):
    """Slow workbooks cannot hold the read turn: past CALC_SECONDS_PER_KEY seconds of passes
    in the window the account's next calculation is ``busy`` before any pass, and another
    account still calculates. MUTATION: drop the time check - red."""
    gates.setattr(workbook_calc_cache, "CALC_SECONDS_PER_KEY", 0.05)
    workbook_calc_cache.reset()
    fake = _Pass(gates)
    real = fake.__class__.__call__

    def slow(package, **kwargs):
        time.sleep(0.1)
        return real(fake, package, **kwargs)

    gates.setattr(workbook_recalc, "_recalculate_package", slow)
    fake.go.set()
    assert _read("r1")[1].state == "calculated"
    data, busy = _read("r2")
    assert data is None and busy.reason_code == "busy" and fake.calls == 1
    assert workbook_calc_cache._STORE.charged("acct-a") == 1
    assert _read("r2", account="acct-b")[1].state == "calculated"


def test_the_agent_note_reads_as_one_sentence():
    """The failure note joins the fixed reason with a colon (a reason can carry brackets of
    its own), and for busy and no_time says that reading again may calculate them.
    MUTATION: drop the hint - red; put the reason in brackets - red."""
    from vaf.core.workbook_model import _calc_note
    for code in workbook_recalc.RECALC_REASON_CODES:
        note = _calc_note({"state": "failed", "reason_code": code}, True)
        assert "((" not in note and "))" not in note, code
        assert f"here: {workbook_recalc.REASONS[code] or workbook_recalc.REASONS['no_result']}." in note
        assert ("Reading the file again in a moment" in note) == (code in ("busy", "no_time")), code
    assert _calc_note({"state": "failed", "reason_code": "busy"}, False) == ""


def _coarse(real, tick: float = 1 / 64):
    """``real`` read in whole ticks, as Python before 3.13 reads ``time.monotonic`` on
    Windows (GetTickCount64, 15.6 ms)."""
    return lambda: int(real() / tick) * tick


@pytest.mark.parametrize("clock", ["host", "coarse"])
def test_a_request_that_waited_for_the_turn_checks_the_time_again(gates, clock):
    """A request that queued while its account was under the time budget, behind the
    account's own pass that used it up, is ``busy`` once it gets the turn, before any pass,
    and its start is given back.

    The pass is charged by the module's monotonic clock, so the first pass holds the turn
    until that clock has moved past its start: on a clock that counts whole ticks (Windows
    before Python 3.13) a pass shorter than a tick is charged nothing, and the Windows
    runner's second request calculated (``b'xxxxxxxxxx'``). The ``coarse`` case reads the
    module's clock in 15.6 ms ticks through its own ``time`` name, never the shared module.
    MUTATION: drop the check once the turn is held - red; release the pass without waiting
    for the clock to move - red (the ``coarse`` case)."""
    import types
    if clock == "coarse":
        gates.setattr(workbook_calc_cache, "time",
                      types.SimpleNamespace(monotonic=_coarse(time.monotonic)))
    read_clock = workbook_calc_cache.time.monotonic
    # Any time the first pass holds the turn uses up a budget this small; on arrival the
    # second request's account has spent nothing yet (the first pass is still running).
    gates.setattr(workbook_calc_cache, "CALC_SECONDS_PER_KEY", 1e-6)
    workbook_calc_cache.reset()
    fake = _Pass(gates)
    results, threads = _threads([("first", lambda: _read("r1"))])
    _until(fake.entered.is_set)
    entered_at = read_clock()
    queued, queued_threads = _threads([("second", lambda: _read("r2"))])
    _until(lambda: _store_sizes()["waiting"] == 1)
    # The pass started before entered_at; once the clock reads past it by more than the
    # budget, whatever the clock's tick, the pass is charged more than the budget.
    _until(lambda: read_clock() - entered_at > 1e-5)
    fake.go.set()
    for thread in threads + queued_threads:
        thread.join(20)
    assert results["first"][1].state == "calculated"
    data, busy = queued["second"]
    assert data is None and busy.reason_code == "busy" and fake.calls == 1
    assert workbook_calc_cache._STORE.charged("acct-a") == 1
    assert workbook_calc_cache._STORE.sizes()["running"] == 0


def test_a_failed_pass_spends_the_time_it_held_the_turn(gates):
    """A pass that ran out of time raises (the worker killed for its time is
    `OfficeFileUnreadable`): the seconds it held the turn are charged all the same, so the
    account's next start is ``busy`` before any pass while another account calculates.
    MUTATION: charge no seconds on the failure path - red."""
    from vaf.core.office_package import OfficeFileUnreadable
    gates.setattr(workbook_calc_cache, "CALC_SECONDS_PER_KEY", 0.05)
    workbook_calc_cache.reset()
    calls = []

    def slow_failure(package, **kwargs):
        calls.append(kwargs.get("queue_key"))
        time.sleep(0.1)
        raise OfficeFileUnreadable("too large to open here", "too_large")

    gates.setattr(workbook_recalc, "_recalculate_package", slow_failure)
    first = _read("r1")[1]
    assert (first.state, first.reason_code) == ("failed", "unreadable_file")
    data, busy = _read("r2")
    assert data is None and busy.reason_code == "busy" and calls == ["acct-a"]
    assert _read("r3", account="acct-b")[1].reason_code == "unreadable_file"
    assert calls == ["acct-a", "acct-b"]


def test_a_busy_answer_spends_the_time_it_held_the_turn(gates):
    """A request that held the read turn and then answered ``busy`` (it waited for
    LibreOffice's turn in vain) is charged the seconds it held the turn, so the account's
    next start is ``busy`` before any pass; its start unit is given back. MUTATION: charge no
    seconds for a busy answer - red."""
    gates.setattr(workbook_calc_cache, "CALC_SECONDS_PER_KEY", 0.05)
    workbook_calc_cache.reset()
    calls = []

    def busy_after_a_wait(package, **kwargs):
        calls.append(kwargs.get("queue_key"))
        time.sleep(0.1)
        return WorkbookRecalc(state="failed", engine="host", reason_code="busy")

    gates.setattr(workbook_recalc, "_recalculate_package", busy_after_a_wait)
    first = _read("r1")[1]
    assert (first.state, first.reason_code) == ("failed", "busy")
    assert workbook_calc_cache._STORE.charged("acct-a") == 0
    data, busy = _read("r2")
    assert data is None and busy.reason_code == "busy" and calls == ["acct-a"]
    assert workbook_calc_cache._STORE.charged("acct-a") == 0
