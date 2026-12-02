# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Two oracles that measure the test runner instead of the code under test, kept from growing.

1. A WALL-CLOCK GATE UNDER 5 S: an ``assert`` that compares a difference of
   ``time.monotonic``, ``perf_counter``, ``time.time`` or an ``_ns`` form with a numeric
   literal below 5 s, in either direction. The difference is seen directly, through a
   name assigned from one in the same function (``took = t1 - t0``), with a STAMP on one
   side (a name assigned from a clock reading in the same function, ``before =
   time.time()`` or ``later = time.time() + 601``), and inside a numeric call around it,
   nested to any depth (``abs(x - (before + 600)) <= 2``, ``round(..., 1)``, ``abs(took)``;
   abs, round, float, int, max and min, never ``len``, ``str`` or ``format``, which change
   what is compared): a Windows runner measured 2.85 s
   between a stamp and the card it bounded, and the two app-link expiry asserts of that
   spelling (the only two the extended scan found) now bound the card by its own clock
   reading instead. A loaded or slower runner moves wall time by integer factors:
   a lock parse that takes 0.17 s here took 1.07 s on a CI runner and failed its 1.0 s
   gate, and four earlier commits fixed the same class one test at a time. A COST is
   pinned by its growth instead: a short and a long run in one process, timed by process
   time with `command_cost.best_cpu_time`, the short floored at
   `4 * command_cost.cpu_clock_step()`, the long asserted at most a factor between
   linear and quadratic (see `best_cpu_time`'s docstring). A WAIT ("answers at once") is
   bounded at 5 s or more, or by a signal that is not time (an event, a count).

   The sites that exist are a frozen baseline, `_WALL_GATES`: most are waits whose wall
   time is the property, and of the 72 found when this guard was written one went red on
   a runner (the lock parse, converted), so converting all of them is not what the
   measurement supports. The guard
   fails on a site outside the baseline, on a function with more sites than its entry,
   and on an entry above what the scan finds (lower it: the baseline only shrinks).
   Keyed by the function's name, so a rename shows as one new and one stale entry.
   Named boundary: a time measured by a helper and returned (``out, took = _timed()``),
   a bound that is not a literal, a stamp taken in another function or a fixture, and
   ``datetime`` clocks (measured: no assert in tests/ bounds a ``total_seconds()`` by a
   literal) are not seen; the scan follows the shape of the expression, not values.

2. A PROCESS-WIDE DESCRIPTOR COUNT: ``os.listdir`` or ``os.scandir`` of ``/proc/self/fd``
   or ``/dev/fd``, or psutil's ``num_fds()``. The count belongs to every thread and
   finalizer of the run: a CI runner read ``34 == 35``, one descriptor FEWER after 50
   calls that leaked none, closed by another thread inside the window. A test judges the
   descriptors its code opened itself, `fd_window.DescriptorWindow`. Exceptions:
   ``tests/fd_window.py`` itself, and ``tests/test_mcp_stdio_deadline.py``, whose count is
   an upper bound with slack (``after - before < 4``) that a decrease passes. A path check
   (``os.path.islink("/proc/self/fd/0")``) is not a count and is not matched. Named
   boundary: only a string literal naming the folder is matched; a ``listdir`` of a name or
   an f-string holding it (``os.listdir(FD_DIR)``), and this process's folder spelled by
   its number (``/proc/<pid>/fd``), are not seen.

Both scans read every test file that holds a clock or ``fd`` in its text and parse it.
"""
import ast
import os
import threading
from collections import Counter
from pathlib import Path

import pytest

import command_cost
from fd_window import DescriptorWindow

_TESTS = Path(__file__).resolve().parent
_ROOT = _TESTS.parent

_CLOCKS = {"monotonic", "perf_counter", "monotonic_ns", "perf_counter_ns", "time_ns"}
_NS = {"monotonic_ns", "perf_counter_ns", "time_ns"}
_PREFILTER = ("monotonic", "perf_counter", "time.time", "time_ns")
_LIMIT_S = 5.0


def _clock_kind(node):
    """'s' or 'ns' when ``node`` is a call of a wall clock, else None."""
    if not isinstance(node, ast.Call):
        return None
    f = node.func
    name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
    if name in _CLOCKS:
        return "ns" if name in _NS else "s"
    if name == "time" and isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) \
            and f.value.id == "time":
        return "s"
    return None


def _clock_subtraction(node, stamps=None):
    """'s' or 'ns' when ``node`` is a subtraction one of whose sides calls a wall clock or
    names a stamp (a name assigned from a clock, ``stamps`` maps it to its kind)."""
    if not (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Sub)):
        return None
    for side in (node.left, node.right):
        for sub in ast.walk(side):
            kind = _clock_kind(sub)
            if kind:
                return kind
            if stamps and isinstance(sub, ast.Name) and sub.id in stamps:
                return stamps[sub.id]
    return None


def _clock_in(node):
    """'s' or 'ns' when a wall clock is called anywhere in ``node``."""
    for sub in ast.walk(node):
        kind = _clock_kind(sub)
        if kind:
            return kind
    return None


def _assigned_names(node):
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    return [t.id for t in targets if isinstance(t, ast.Name)]


# Calls that keep a number a number of the same seconds: a difference inside one is still
# the difference. Any other call (``len``, ``str``, ``repr``, ``format``) changes what is
# compared, so the look-through stops there.
_NUMERIC_WRAPPERS = {"abs", "round", "float", "int", "max", "min"}


def _compared_clock(term, stamps, elapsed):
    """The kind of a compared term that is a wall-clock difference: a subtraction with a
    clock or a stamp on one side, a name assigned from one, or a numeric wrapper
    (`_NUMERIC_WRAPPERS`) one of whose positional arguments is any of these, nested to any
    depth (``abs(...)``, ``round(..., 1)``, ``abs(took)``)."""
    kind = _clock_subtraction(term, stamps)
    if kind:
        return kind
    if isinstance(term, ast.Name):
        return elapsed.get(term.id)
    if isinstance(term, ast.Call) and isinstance(term.func, ast.Name) \
            and term.func.id in _NUMERIC_WRAPPERS:
        for arg in term.args:
            kind = _compared_clock(arg, stamps, elapsed)
            if kind:
                return kind
    return None


_NESTED = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


def _own_nodes(func):
    """The nodes of ``func`` outside its nested functions, classes and lambdas, which are
    counted as their own (a nested assert is never counted for both)."""
    stack = list(func.body)
    while stack:
        node = stack.pop()
        if isinstance(node, _NESTED):
            continue
        yield node
        stack.extend(ast.iter_child_nodes(node))


def _seconds(node, kind):
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return node.value / 1e9 if kind == "ns" else node.value
    return None


def wall_gates(source):
    """Counter {function name: asserts that bound a wall-clock difference under 5 s}."""
    found = Counter()
    tree = ast.parse(source)
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        own = list(_own_nodes(func))
        assigns = [node for node in own
                   if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None]
        # Stamps first (``before = time.time()``, ``later = time.time() + 601``): a clock
        # reading kept in a name, not itself a difference.
        stamps = {}
        for node in assigns:
            kind = _clock_in(node.value)
            if kind and not _clock_subtraction(node.value):
                for name in _assigned_names(node):
                    stamps[name] = kind
        elapsed = {}
        for node in assigns:
            kind = _clock_subtraction(node.value, stamps)
            if kind:
                for name in _assigned_names(node):
                    elapsed[name] = kind
        for node in own:
            if not isinstance(node, ast.Assert):
                continue
            for cmp in ast.walk(node.test):
                if not isinstance(cmp, ast.Compare):
                    continue
                if not all(isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)) for op in cmp.ops):
                    continue
                terms = [cmp.left, *cmp.comparators]
                hit = False
                for a, b in zip(terms, terms[1:]):
                    for clock, bound in ((a, b), (b, a)):
                        kind = _compared_clock(clock, stamps, elapsed)
                        seconds = _seconds(bound, kind) if kind else None
                        if seconds is not None and seconds < _LIMIT_S:
                            hit = True
                if hit:
                    found[func.name] += 1
                    break
    return found


_FD_PATHS = {"/proc/self/fd", "/proc/self/fd/", "/dev/fd", "/dev/fd/"}


def descriptor_counts(source):
    """Line numbers of process-wide descriptor reads: a listdir or scandir of the process's
    descriptor folder, or psutil's num_fds()."""
    lines = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
        if name == "num_fds":
            lines.append(node.lineno)
        elif name in ("listdir", "scandir") and node.args \
                and isinstance(node.args[0], ast.Constant) and node.args[0].value in _FD_PATHS:
            lines.append(node.lineno)
    return lines


# Today's sites, frozen: (file, function) -> asserts. Lower an entry when a site goes.
_WALL_GATES = {
    ("tests/test_a2a_trust.py", "test_a_lookup_still_running_is_not_waited_for_again"): 1,
    ("tests/test_a2a_trust.py", "test_the_room_host_lookups_share_one_budget_and_run_once_per_name"): 1,
    ("tests/test_account_revocation.py", "test_a_running_tool_call_ends_when_its_account_is_revoked"): 1,
    ("tests/test_account_revocation.py", "test_a_waiting_confirmation_is_answered_cancel_when_the_account_is_revoked"): 1,
    ("tests/test_automation_run_outcome.py", "test_a_turn_that_raises_in_the_grace_is_failed_at_runtime"): 1,
    ("tests/test_automation_timeout.py", "test_already_done_returns_immediately"): 1,
    ("tests/test_browser_interactive.py", "test_a_quiet_socket_is_closed_within_two_seconds"): 1,
    ("tests/test_browser_jar.py", "test_a_lease_waits_out_a_probe_of_another_process"): 1,
    ("tests/test_browser_queue.py", "test_a_persons_share_of_the_browser_line"): 1,
    ("tests/test_browser_queue.py", "test_stop_ends_a_waiting_run"): 1,
    ("tests/test_browser_render.py", "test_a_handover_in_progress_answers_busy_at_once"): 1,
    ("tests/test_cli_prompt_affordances.py", "test_learning_does_not_block_the_caller"): 1,
    ("tests/test_command_grammar_reading.py", "test_a_cmd_for_with_many_options_is_read_at_once"): 2,
    ("tests/test_command_grammar_reading.py", "test_a_text_output_gathers_in_linear_time"): 1,
    ("tests/test_config_lock_first_use.py", "test_one_thread_nests_without_waiting"): 1,
    ("tests/test_config_member_view.py", "test_the_view_is_linear_in_the_whitelist"): 1,
    ("tests/test_document_preview_queue.py", "test_no_url_takes_no_slot"): 1,
    ("tests/test_document_preview_queue.py", "test_the_upload_hears_its_place"): 1,
    ("tests/test_excel_numfmt.py", "test_a_hostile_theme_keeps_the_office_theme_fast"): 1,
    ("tests/test_fair_queue.py", "test_cancel_leaves_the_queue"): 1,
    ("tests/test_fair_queue.py", "test_full_refuses_without_waiting"): 1,
    ("tests/test_final_answer_probe.py", "test_the_fence_steps_are_linear"): 1,
    ("tests/test_gate_binding.py", "test_an_answer_faster_than_the_wait_is_kept"): 1,
    ("tests/test_gate_binding.py", "test_stop_ends_the_wait_with_cancel"): 1,
    ("tests/test_llama_server_pin.py", "test_an_archive_with_too_many_links_is_refused_before_unpacking"): 1,
    ("tests/test_local_engine_apply.py", "test_support_class_does_not_queue_callers_behind_a_running_probe"): 1,
    ("tests/test_marked_reasoning_only.py", "test_redacted_strip_is_linear"): 1,
    ("tests/test_marked_reasoning_only.py", "test_strip_think_blocks_is_linear"): 1,
    ("tests/test_mcp_stdio_odd_lines.py", "test_an_exit_during_a_replacements_wait_stops_the_old_group"): 1,
    ("tests/test_mcp_stdio_odd_lines.py", "test_the_connection_test_stops_a_server_that_never_answers"): 1,
    ("tests/test_messenger_subkeys_route_owned.py", "test_a_large_whitelist_strips_in_linear_time"): 1,
    ("tests/test_office_package_xlsx.py", "test_many_empty_members_cost_little"): 1,
    ("tests/test_office_package_xlsx.py", "test_the_inspection_is_linear_on_its_worst_shapes"): 2,
    ("tests/test_outbox_send_outcome.py", "test_an_approval_that_runs_out_of_time_is_ambiguous"): 1,
    ("tests/test_own_certificate.py", "test_the_pem_scan_is_linear"): 1,
    ("tests/test_proxy_page_headers.py", "test_a_lookup_from_before_dns_was_up_is_renewed_beside_the_answers"): 1,
    ("tests/test_proxy_streaming.py", "test_a_live_stream_arrives_live"): 1,
    ("tests/test_proxy_streaming.py", "test_a_stalled_body_gets_408"): 1,
    ("tests/test_qwen_tool_call_recovery.py", "test_large_adversarial_input_completes_quickly_no_backtracking_blowup"): 1,
    ("tests/test_rate_limit_gate.py", "test_a_sleep_on_another_thread_leaves_the_fake_clock_alone"): 1,
    ("tests/test_run_bounded_all.py", "test_a_caller_that_also_starts_a_key_waits_join_wait_for_the_joined_one"): 1,
    ("tests/test_run_bounded_all.py", "test_a_callers_own_timeout_caps_its_wait_for_a_shared_key"): 1,
    ("tests/test_run_bounded_all.py", "test_a_key_already_running_is_not_started_again"): 1,
    ("tests/test_run_bounded_all.py", "test_a_queued_key_stays_queued_for_the_next_caller"): 1,
    ("tests/test_run_bounded_all.py", "test_join_wait_caps_the_wait_for_a_call_another_caller_started"): 1,
    ("tests/test_scope_name_directory_lookup.py", "test_many_rows_under_one_name_stay_cheap"): 2,
    ("tests/test_sleep_patch_hygiene.py", "test_only_on_thread_can_name_a_thread_before_it_starts"): 1,
    ("tests/test_stored_reply_text.py", "test_many_unclosed_dim_openers_cost_one_pass"): 1,
    ("tests/test_terminal_markup.py", "test_a_run_of_link_openers_costs_linear_time"): 1,
    ("tests/test_terminal_text.py", "test_cleaning_stays_linear_on_hostile_input"): 1,
    ("tests/test_think_strip_sites.py", "test_cleaners_are_linear"): 1,
    ("tests/test_thinking_run_context_isolation.py", "test_call_with_deadline_does_not_wait_for_a_hung_worker"): 1,
    ("tests/test_tool_arguments_decode.py", "_depth_fuzz"): 1,
    ("tests/test_tool_call_recovery_malformed.py", "test_wire_lane_cost_at_128k"): 1,
    ("tests/test_tool_dispatch_bounded_run.py", "test_stop_is_polled_during_the_call_not_only_before_it"): 1,
    ("tests/test_user_phone.py", "test_unreachable_at_once_and_not_queued"): 1,
    ("tests/test_vllm_start_memory.py", "test_died_start_is_not_relaunched"): 1,
    ("tests/test_voice_call_queue.py", "test_a_late_request_keeps_its_own_cancel_and_text"): 1,
    ("tests/test_whatsapp_account_process.py", "test_a_crashed_bridge_thread_leaves_no_pending_start_behind"): 1,
    ("tests/test_whatsapp_account_process.py", "test_a_send_after_a_crash_answers_not_running_at_once"): 1,
    ("tests/test_whatsapp_account_process.py", "test_a_send_while_the_bridge_is_down_answers_at_once"): 1,
    ("tests/test_whatsapp_account_process.py", "test_a_spawn_that_raises_answers_its_waiting_start_at_once"): 1,
    ("tests/test_whatsapp_account_process.py", "test_a_start_the_bridge_finds_nobody_for_is_answered_at_once"): 1,
    ("tests/test_whatsapp_account_process.py", "test_the_reconnect_restart_does_not_wait_for_the_spawn_report"): 1,
    ("tests/test_whatsapp_lid_binding_rights.py", "test_the_send_path_stays_fast_on_a_large_shared_map"): 1,
    ("tests/test_whatsapp_one_node_per_login.py", "test_a_busy_account_transition_answers_at_once"): 1,
    ("tests/test_workbook_calculated_read.py", "test_past_the_waiters_the_answer_is_busy_at_once"): 1,
    ("tests/test_workflow_uses_the_shared_execution_path.py", "test_a_step_stops_when_the_callback_says_so"): 1,
}

_DESCRIPTOR_EXCEPTIONS = {"tests/fd_window.py", "tests/test_mcp_stdio_deadline.py"}


def _test_sources():
    for path in sorted(_TESTS.rglob("*.py")):
        yield path.relative_to(_ROOT).as_posix(), path.read_text(encoding="utf-8",
                                                                  errors="replace")


def _wall_gates_in_tree() -> Counter:
    found = Counter()
    for rel, text in _test_sources():
        if any(word in text for word in _PREFILTER):
            for func, n in wall_gates(text).items():
                found[(rel, func)] += n
    return found


def _baseline_verdict(found: Counter, baseline: dict) -> list:
    """What is wrong with ``found`` against ``baseline``, one line per site."""
    wrong = []
    for key, n in sorted(found.items()):
        allowed = baseline.get(key, 0)
        if n > allowed:
            wrong.append(f"{key[0]}::{key[1]}: {n} wall-clock gate(s) under {_LIMIT_S:g} s, "
                         f"{allowed} allowed. A cost: pin it by growth "
                         "(command_cost.best_cpu_time, cpu_clock_step); a wait: bound it at "
                         f"{_LIMIT_S:g} s or more, or by a signal that is not time")
    for key, allowed in sorted(baseline.items()):
        if found.get(key, 0) < allowed:
            wrong.append(f"{key[0]}::{key[1]}: the baseline allows {allowed}, the scan finds "
                         f"{found.get(key, 0)}: lower the entry in _WALL_GATES")
    return wrong


def test_no_new_wall_clock_gate_under_five_seconds():
    """MUTATION: add a site outside the baseline - red; raise an entry above the scan -
    red."""
    assert _baseline_verdict(_wall_gates_in_tree(), _WALL_GATES) == []


def test_the_baseline_only_shrinks():
    """A new site, a site over its function's count and an entry above the scan are each
    reported. MUTATION: drop the stale-entry check - red."""
    base = {("tests/a.py", "test_x"): 2}
    assert _baseline_verdict(Counter({("tests/a.py", "test_x"): 2}), base) == []
    assert len(_baseline_verdict(Counter({("tests/a.py", "test_x"): 3}), base)) == 1
    assert len(_baseline_verdict(Counter({("tests/b.py", "test_y"): 1,
                                          ("tests/a.py", "test_x"): 2}), base)) == 1
    (stale,) = _baseline_verdict(Counter({("tests/a.py", "test_x"): 1}), base)
    assert "lower the entry" in stale


_FLAGGED = {
    "direct": "def test_a():\n    t = time.monotonic()\n    assert time.monotonic() - t < 1.0\n",
    "named elapsed": "def test_a():\n    t0 = time.perf_counter()\n"
                     "    took = time.perf_counter() - t0\n    assert took < 2\n",
    "flipped": "def test_a():\n    t = time.monotonic()\n    assert 0.5 > time.monotonic() - t\n",
    "chained": "def test_a():\n    t = time.monotonic()\n"
               "    assert 0.1 <= time.monotonic() - t <= 3\n",
    "time.time": "def test_a():\n    t = time.time()\n    assert time.time() - t < 4.9\n",
    "bare monotonic": "def test_a():\n    t = monotonic()\n    assert monotonic() - t < 1\n",
    "ns": "def test_a():\n    t = time.monotonic_ns()\n"
          "    assert time.monotonic_ns() - t < 2_000_000_000\n",
    "async": "async def test_a():\n    t = time.monotonic()\n"
             "    assert time.monotonic() - t < 1\n",
    "nested": "def test_a():\n    def inner():\n        t = time.monotonic()\n"
              "        assert time.monotonic() - t < 1\n    inner()\n",
    "abs stamp": "def test_a():\n    before = time.time()\n    x = make()\n"
                 "    assert abs(x - (before + 600)) <= 2\n",
    "stamp difference": "def test_a():\n    t0 = monotonic()\n    work()\n"
                        "    t1 = monotonic()\n    assert t1 - t0 < 1\n",
    "stamp elapsed": "def test_a():\n    t0 = monotonic()\n    t1 = monotonic()\n"
                     "    took = t1 - t0\n    assert took < 1\n",
    "wrapped": "def test_a(t):\n    assert round(time.monotonic() - t, 1) < 1\n",
    "wrapped elapsed": "def test_a():\n    t0 = monotonic()\n    t1 = monotonic()\n"
                       "    took = t1 - t0\n    assert abs(took) < 1\n",
}
_NOT_FLAGGED = {
    "process time": "def test_a():\n    t = time.process_time()\n"
                    "    assert time.process_time() - t < 1\n",
    "five seconds": "def test_a():\n    t = time.monotonic()\n    assert time.monotonic() - t < 5\n",
    "ns at five seconds": "def test_a():\n    t = time.monotonic_ns()\n"
                          "    assert time.monotonic_ns() - t < 5_000_000_000\n",
    "not an assert": "def test_a():\n    t = time.monotonic()\n"
                     "    if time.monotonic() - t < 1:\n        pass\n",
    "bound by a name": "def test_a():\n    t = time.monotonic()\n"
                       "    assert time.monotonic() - t < LIMIT\n",
    "equality": "def test_a():\n    t = time.monotonic()\n    assert time.monotonic() - t != 0\n",
    "stamp bracket": "def test_a():\n    before = time.time()\n    created = make()\n"
                     "    after = time.time()\n    assert before <= created <= after\n",
    "abs of process time": "def test_a():\n    t = time.process_time()\n"
                           "    assert abs(time.process_time() - t) < 1\n",
    "abs at five seconds": "def test_a():\n    before = time.time()\n    x = make()\n"
                           "    assert abs(x - before) < 5\n",
    "length of a formatted elapsed": "def test_a():\n    t0 = monotonic()\n"
                                     "    took = monotonic() - t0\n"
                                     "    assert len(str(round(took, 1))) > 2\n",
    "format of a difference": "def test_a(t):\n"
                              "    assert len(format(time.monotonic() - t, '.3f')) < 4\n",
    "abs of process elapsed": "def test_a():\n    t0 = time.process_time()\n"
                              "    took = time.process_time() - t0\n    assert abs(took) < 1\n",
    "stamp equality": "def test_a():\n    before = time.time()\n    x = make()\n"
                      "    assert x - before == approx(600)\n",
}


@pytest.mark.parametrize("label", sorted(_FLAGGED))
def test_wall_clock_spellings_are_found(label):
    """MUTATION: drop the flipped branch - red (flipped); drop the named-elapsed branch -
    red (named elapsed); read _ns bounds as seconds - red (ns); drop the stamps - red (abs
    stamp, stamp difference, stamp elapsed); drop the look through a call - red (abs
    stamp, wrapped); look through a call for subtractions only - red (wrapped elapsed)."""
    assert sum(wall_gates(_FLAGGED[label]).values()) == 1, label


@pytest.mark.parametrize("label", sorted(_NOT_FLAGGED))
def test_wall_clock_lookalikes_are_not_found(label):
    """MUTATION: count process_time as a clock - red (abs of process time, process time);
    count a 5 s bound - red (abs at five seconds, five seconds); look through every call -
    red (length of a formatted elapsed, format of a difference)."""
    assert sum(wall_gates(_NOT_FLAGGED[label]).values()) == 0, label


def test_no_process_wide_descriptor_count():
    """MUTATION: drop the exception list - red (the named exception); stop matching
    num_fds - see the spellings."""
    wrong = [f"{rel}:{line}" for rel, text in _test_sources()
             if "fd" in text and rel not in _DESCRIPTOR_EXCEPTIONS
             for line in descriptor_counts(text)]
    assert wrong == [], ("count the descriptors the code under test opened itself: "
                         "tests/fd_window.py DescriptorWindow", wrong)


@pytest.mark.parametrize("source, hits", [
    ('n = len(os.listdir("/proc/self/fd"))\n', 1),
    ('n = sum(1 for _ in os.scandir("/dev/fd"))\n', 1),
    ("n = psutil.Process().num_fds()\n", 1),
    ('n = len(listdir("/proc/self/fd/"))\n', 1),
    ('ok = os.path.islink("/proc/self/fd/0")\n', 0),
    ('ok = path.startswith("/proc/self/fd/")\n', 0),
    ('n = len(os.listdir("/proc/self/task"))\n', 0),
])
def test_descriptor_count_spellings(source, hits):
    """MUTATION: stop matching num_fds - red; match any string naming the folder - red (the
    path checks)."""
    assert len(descriptor_counts(source)) == hits


# ---- command_cost.best_cpu_time --------------------------------------------------------------

def test_best_cpu_time_takes_the_least_run_and_stops_within_the_bound(monkeypatch):
    """Runs of 5, 3 and 4 units: the least is 3; with a bound of 4 it stops after the
    second run. The clock is command_cost's own seam, never the shared time module.
    MUTATION: return the last run - red; ignore the bound - red."""
    ticks = iter([0, 5, 10, 13, 20, 24])
    monkeypatch.setattr(command_cost, "_clock", lambda: next(ticks))
    calls = []
    assert command_cost.best_cpu_time(lambda: calls.append(1)) == 3
    assert len(calls) == 3
    ticks = iter([0, 5, 10, 13, 20, 24])
    calls.clear()
    assert command_cost.best_cpu_time(lambda: calls.append(1), bound=4) == 3
    assert len(calls) == 2


# ---- fd_window.DescriptorWindow --------------------------------------------------------------

def test_a_foreign_thread_moves_the_count_but_is_not_reported(tmp_path):
    """A thread alive before the window closes a descriptor of its own and keeps a new pipe
    and a file inside it: the process's count moves, the window reports nothing. Regular
    files only: Windows refuses os.open of a folder. MUTATION: record foreign threads too -
    red."""
    for name in ("old", "kept", "own"):
        (tmp_path / name).write_bytes(b"x")
    old = os.open(str(tmp_path / "old"), os.O_RDONLY)
    go, done = threading.Event(), threading.Event()
    kept = []

    def foreign():
        go.wait(10)
        os.close(old)
        kept.extend(os.pipe())
        kept.append(os.open(str(tmp_path / "kept"), os.O_RDONLY))
        done.set()

    thread = threading.Thread(target=foreign, daemon=True)
    thread.start()
    try:
        with DescriptorWindow() as window:
            go.set()
            assert done.wait(10)
            own = os.open(str(tmp_path / "own"), os.O_RDONLY)
            os.close(own)
        assert window.left_open() == []
        assert window.recorded >= 1
    finally:
        thread.join(10)
        for fd in kept:
            os.close(fd)


def test_a_leak_on_the_test_thread_or_a_thread_started_inside_is_reported(tmp_path):
    """MUTATION: report nothing for a thread started inside the window - red (treat every
    thread but the opener as foreign)."""
    (tmp_path / "f").write_bytes(b"x")
    leaked = []
    try:
        with DescriptorWindow() as window:
            leaked.append(os.open(str(tmp_path / "f"), os.O_RDONLY))
            inner = threading.Thread(target=lambda: leaked.extend(os.pipe()))
            inner.start()
            inner.join(10)
            dup = os.dup(leaked[0])
            leaked.append(dup)
        reported = {fd for fd, _what in window.left_open()}
        assert reported == set(leaked), (reported, leaked)
    finally:
        for fd in leaked:
            os.close(fd)


def test_a_number_reused_for_another_object_is_not_reported(tmp_path):
    """A number the block opened that names another object by now was not left open by the
    block. Two distinct files; the block's descriptor stays open until os.dup2 replaces it
    in one step, so no other thread can take the number in between (os.dup2 is not
    recorded). MUTATION: compare numbers only - red."""
    (tmp_path / "a").write_bytes(b"a")
    (tmp_path / "b").write_bytes(b"b")
    other = os.open(str(tmp_path / "b"), os.O_RDONLY)
    fd = None
    try:
        with DescriptorWindow() as window:
            fd = os.open(str(tmp_path / "a"), os.O_RDONLY)
        os.dup2(other, fd)
        assert window.left_open() == []
    finally:
        if fd is not None:
            os.close(fd)
        os.close(other)


def test_the_os_functions_are_restored_after_a_raising_block():
    """MUTATION: restore the originals anywhere but __exit__ - red."""
    names = [name for name in ("open", "pipe", "pipe2", "dup") if hasattr(os, name)]
    before = {name: getattr(os, name) for name in names}
    with pytest.raises(RuntimeError):
        with DescriptorWindow():
            assert all(getattr(os, name) is not before[name] for name in names)
            raise RuntimeError("inside the window")
    assert {name: getattr(os, name) for name in names} == before
