# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Three oracles that measure the test runner instead of the code under test, kept from
growing.

1. A WALL-CLOCK GATE, AT ANY MAGNITUDE: an ``assert`` that compares a difference of
   ``time.monotonic``, ``perf_counter``, ``time.time`` or an ``_ns`` form with a numeric
   literal, in either direction. The difference is seen directly, through a name assigned
   from one in the same function (``took = t1 - t0``), with a STAMP on one side (a name
   assigned from a clock reading in the same function, ``before = time.time()`` or
   ``later = time.time() + 601``), and inside a numeric call around it, nested to any
   depth (``abs(x - (before + 600)) <= 2``, ``round(..., 1)``, ``abs(took)``; abs, round,
   float, int, max and min, never ``len``, ``str`` or ``format``, which change what is
   compared).

   A loaded or slower runner moves wall time by integer factors, and the factor is no
   property of the code: measured 15.4x on a fixed, file-heavy fuzz on a Windows runner
   (2.14 s here, 32.9 s there, red at its 30 s bound) and 6.3x on a CPU-bound parse on a
   CI runner (0.17 s here, 1.07 s there, red at 1.0 s). So no magnitude separates a safe
   bound from an unsafe one: the 30 s bound was a COST that a 5 s line had read as a
   wait. A bound that stays keeps a margin of at least 30x, twice the worst factor,
   measured here: for a cost the bound over the interval, for a WAIT (the interval holds a
   designed timeout, grace or poll) the bound minus the designed wait over the interval
   minus the designed wait, since only the overhead scales with the runner. A cost is
   pinned by its growth instead: a short and a long run in one process, timed by process
   time with `command_cost.best_cpu_time`, the short floored at
   `4 * command_cost.cpu_clock_step()`, the long asserted at most a factor between linear
   and quadratic (see `best_cpu_time`'s docstring); a cost that is linear with a large
   constant gets an absolute bound on that process time, with the fixed cost and the
   regression's cost written next to it. A wait or an ordering waits on its condition
   (`timing.wait_until`, `timing.async_wait_until`) and asserts the result. A freshness
   check brackets the value by the test's own readings (``int(before) <= value <=
   after``), which is no difference and not matched. A lower bound (``elapsed >= x``) is
   counted too; the four that exist stay, since a slower runner only lengthens what they
   measure.

   The sites that exist are a frozen baseline, `_WALL_GATES`, generated from the scan:
   waits whose measured margin is 30x or more, and lower bounds. The guard fails on a site
   outside the baseline, on a function with more sites than its entry, and on an entry
   above what the scan finds (lower it: the baseline only shrinks). Keyed by the
   function's name, so a rename shows as one new and one stale entry. The lowest margins
   left, measured: `test_proxy_streaming.py::test_a_stalled_body_gets_408` (0.99 s of
   slack over 0.01 s of overhead),
   `test_whatsapp_one_node_per_login.py::test_a_busy_account_transition_answers_at_once`
   (a designed wait of 0.05 s, a regression's 3 s, the bound 2 s) and
   `test_workbook_calculated_read.py::test_fallbacks_keep_the_files_values_and_say_why`
   (27 s of slack over 0.45 s). Named boundary: a time measured by a helper and returned
   (``out, took = _timed()``), a bound that is not a literal, a stamp taken in another
   function or a fixture, and ``datetime`` clocks (measured: no assert in tests/ bounds a
   ``total_seconds()`` by a literal) are not seen; the scan follows the shape of the
   expression, not values.

   Named boundary, no slow-runner axis in scripts/hostile_env.py: both reds were run on one
   core shared with three busy loops, all at nice 19, for about 60 s. The fuzz took 7.92 s
   (3.9x) and the relay test passed: neither reproduces (the first needs a 15x file-system
   factor, the second its short sleeps stretched at least 4x), and the axis would make the
   hostile run about four times as long. The deterministic witness for ordering is a test
   that waits on its condition, which no runner speed can reorder.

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

3. A FIXED ORDERING SLEEP: ``time.sleep``, ``_time.sleep`` or ``asyncio.sleep`` with a
   numeric literal above 0 in the own body of a ``test_*`` function, or of an ``async def``
   nested in it that it runs (``asyncio.run(name())``, ``<loop>.run_until_complete(...)``),
   outside a polling loop (a ``while``, or a ``for`` whose body holds a ``break``, a
   ``return`` or an ``if``); and a fixed-count yield loop (``for _ in range(N): await
   asyncio.sleep(0)``) there. Each orders the test by how long a step took on this runner:
   the relay test sampled a table after five 10 ms sleeps that a real one-second timer
   also prunes, and went red on a Windows runner when the frame phase crossed that second
   (``[0, 0] == [1, 0]``; reproduced with the test's sleeps stretched 4x). Order on the
   condition with `timing.wait_until` / `timing.async_wait_until`; before asserting an
   ABSENCE, `timing.settle` is the one sanctioned fixed wait (not matched). The sites that
   exist are the frozen, generated `_ORDERING_SLEEPS` (shrink-only, as above); no yield
   loop is left and none may come back. Named boundary: sleeps in helpers, fixtures, fakes,
   nested functions and methods of a class not named ``Test*`` are not counted (they
   simulate work), nor ``sleep(0)`` alone, a non-literal argument, or a coroutine handed to
   something else than the two drivers. The polling exemption is syntactic: a ``for`` with
   any ``if``, ``break`` or ``return`` in its body counts as polling, whatever that
   condition waits for. A bare ``sleep(...)`` from ``from time import sleep``, or a module
   bound to another name than ``time``, ``_time`` or ``asyncio``, is not seen.

The scans read every test file that holds a clock, ``sleep(`` or ``fd`` in its text and
parse each once.
"""
import ast
import asyncio
import functools
import os
import random
import threading
import time
from collections import Counter
from pathlib import Path

import pytest

import command_cost
import timing
from fake_clock import only_on_thread
from fd_window import DescriptorWindow

_TESTS = Path(__file__).resolve().parent
_ROOT = _TESTS.parent

_CLOCKS = {"monotonic", "perf_counter", "monotonic_ns", "perf_counter_ns", "time_ns"}
_NS = {"monotonic_ns", "perf_counter_ns", "time_ns"}
_PREFILTER = ("monotonic", "perf_counter", "time.time", "time_ns")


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


def _number(node) -> bool:
    return isinstance(node, ast.Constant) and type(node.value) in (int, float)


def wall_gates(source):
    """Counter {function name: asserts that bound a wall-clock difference by a numeric
    literal, at any magnitude and in either direction}."""
    found = Counter()
    tree = source if isinstance(source, ast.AST) else ast.parse(source)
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
                        if _number(bound) and _compared_clock(clock, stamps, elapsed):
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
    ("tests/test_agent_hooks_and_visibility.py", "test_a_slow_hook_is_nothing_to_add_and_a_broken_one_is_swallowed"): 1,
    ("tests/test_automation_run_outcome.py", "test_a_turn_that_raises_in_the_grace_is_failed_at_runtime"): 1,
    ("tests/test_automation_timeout.py", "test_already_done_returns_immediately"): 1,
    ("tests/test_background_processes.py", "test_host_bash_background_returns_at_once_with_an_id"): 1,
    ("tests/test_browser_agent_stop.py", "test_watchdog_kills_the_container_when_the_loop_is_starved"): 1,
    ("tests/test_browser_interactive.py", "test_a_quiet_socket_is_closed_within_two_seconds"): 1,
    ("tests/test_browser_jar.py", "test_a_lease_waits_out_a_probe_of_another_process"): 1,
    ("tests/test_browser_queue.py", "test_a_persons_share_of_the_browser_line"): 1,
    ("tests/test_browser_render.py", "test_a_handover_in_progress_answers_busy_at_once"): 1,
    ("tests/test_cli_prompt_affordances.py", "test_learning_does_not_block_the_caller"): 1,
    ("tests/test_command_grammar_reading.py", "test_a_cmd_for_with_many_options_is_read_at_once"): 2,
    ("tests/test_command_grammar_reading.py", "test_a_text_output_gathers_in_linear_time"): 1,
    ("tests/test_config_lock_first_use.py", "test_one_thread_nests_without_waiting"): 1,
    ("tests/test_config_member_view.py", "test_the_view_is_linear_in_the_whitelist"): 1,
    ("tests/test_document_preview_queue.py", "test_no_url_takes_no_slot"): 1,
    ("tests/test_document_preview_queue.py", "test_the_upload_hears_its_place"): 1,
    ("tests/test_fair_queue.py", "test_cancel_leaves_the_queue"): 1,
    ("tests/test_fair_queue.py", "test_full_refuses_without_waiting"): 1,
    ("tests/test_final_answer_probe.py", "test_the_fence_steps_are_linear"): 1,
    ("tests/test_gate_binding.py", "test_an_answer_faster_than_the_wait_is_kept"): 1,
    ("tests/test_gate_binding.py", "test_stop_ends_the_wait_with_cancel"): 1,
    ("tests/test_llama_server_pin.py", "test_a_chain_past_the_kernels_hop_limit_is_refused"): 1,
    ("tests/test_llama_server_pin.py", "test_an_archive_with_too_many_links_is_refused_before_unpacking"): 1,
    ("tests/test_local_engine_apply.py", "test_support_class_does_not_queue_callers_behind_a_running_probe"): 1,
    ("tests/test_marked_reasoning_only.py", "test_redacted_strip_is_linear"): 1,
    ("tests/test_marked_reasoning_only.py", "test_strip_think_blocks_is_linear"): 1,
    ("tests/test_mcp_oauth.py", "test_a_sign_in_started_and_abandoned_changes_nothing"): 1,
    ("tests/test_mcp_oauth.py", "test_a_sign_in_the_service_revoked_asks_to_sign_in_again_at_once"): 1,
    ("tests/test_mcp_stdio_odd_lines.py", "test_the_connection_test_stops_a_server_that_never_answers"): 1,
    ("tests/test_messenger_subkeys_route_owned.py", "test_a_large_whitelist_strips_in_linear_time"): 1,
    ("tests/test_office_package_xlsx.py", "test_a_sheet_entry_costs_thirty_entries"): 1,
    ("tests/test_office_package_xlsx.py", "test_nested_elements_are_refused_fast"): 1,
    ("tests/test_office_package_xlsx.py", "test_one_token_over_a_megabyte_is_refused_before_it_is_built"): 1,
    ("tests/test_outbox_send_outcome.py", "test_an_approval_that_runs_out_of_time_is_ambiguous"): 1,
    ("tests/test_own_certificate.py", "test_the_pem_scan_is_linear"): 1,
    ("tests/test_proxy_page_headers.py", "test_a_lookup_from_before_dns_was_up_is_renewed_beside_the_answers"): 1,
    ("tests/test_proxy_streaming.py", "test_a_live_stream_arrives_live"): 1,
    ("tests/test_proxy_streaming.py", "test_a_stalled_body_gets_408"): 1,
    ("tests/test_qwen_tool_call_recovery.py", "test_large_adversarial_input_completes_quickly_no_backtracking_blowup"): 1,
    ("tests/test_rate_limit_gate.py", "test_a_sleep_on_another_thread_leaves_the_fake_clock_alone"): 1,
    ("tests/test_reply_needs_user_bounded.py", "test_a_hanging_classifier_falls_back_to_the_heuristic"): 1,
    ("tests/test_run_bounded_all.py", "test_a_caller_that_also_starts_a_key_waits_join_wait_for_the_joined_one"): 1,
    ("tests/test_run_bounded_all.py", "test_a_callers_own_timeout_caps_its_wait_for_a_shared_key"): 1,
    ("tests/test_run_bounded_all.py", "test_a_key_already_running_is_not_started_again"): 1,
    ("tests/test_run_bounded_all.py", "test_a_queued_key_stays_queued_for_the_next_caller"): 1,
    ("tests/test_run_bounded_all.py", "test_join_wait_caps_the_wait_for_a_call_another_caller_started"): 1,
    ("tests/test_sleep_patch_hygiene.py", "test_only_on_thread_can_name_a_thread_before_it_starts"): 1,
    ("tests/test_ssh.py", "test_a_timeout_stops_the_whole_group"): 1,
    ("tests/test_stored_reply_text.py", "test_many_unclosed_dim_openers_cost_one_pass"): 1,
    ("tests/test_terminal_markup.py", "test_a_run_of_link_openers_costs_linear_time"): 1,
    ("tests/test_thinking_run_context_isolation.py", "test_call_with_deadline_does_not_wait_for_a_hung_worker"): 1,
    ("tests/test_tool_arguments_decode.py", "_depth_fuzz"): 1,
    ("tests/test_tool_call_recovery_malformed.py", "test_wire_lane_cost_at_128k"): 1,
    ("tests/test_tool_dispatch_bounded_run.py", "test_stop_is_polled_during_the_call_not_only_before_it"): 1,
    ("tests/test_tui_agent_bridge.py", "test_quitting_mid_turn_never_blocks_process_exit"): 1,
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
    ("tests/test_workbook_calculated_read.py", "test_fallbacks_keep_the_files_values_and_say_why"): 1,
    ("tests/test_workbook_calculated_read.py", "test_past_the_waiters_the_answer_is_busy_at_once"): 1,
    ("tests/test_workbook_recalc.py", "test_failures_keep_the_save"): 1,
    ("tests/test_workflow_uses_the_shared_execution_path.py", "test_a_step_stops_when_the_callback_says_so"): 1,
}

# Today's fixed ordering sleeps in test bodies and the coroutines they run, frozen:
# (file, function) -> count. Generated from the scan, never typed; lower an entry when a
# site goes.
_ORDERING_SLEEPS = {
    ("tests/contract/test_contract_resource_queue.py", "test_a_stranger_serves_one_tenant_at_a_time"): 1,
    ("tests/test_a2a_trust.py", "test_a_resolver_failure_is_held_briefly_then_asked_again"): 1,
    ("tests/test_account_directory_down.py", "test_a_slow_store_is_not_remembered_as_down"): 1,
    ("tests/test_app_link_room.py", "test_a_question_to_vaf_agent_shows_while_its_turn_runs"): 1,
    ("tests/test_app_link_room.py", "test_open_app_room_that_only_looks_marks_nothing_seen"): 1,
    ("tests/test_app_link_room.py", "test_the_read_position_moves_forward_only_and_to_what_was_shown"): 1,
    ("tests/test_app_link_spool.py", "test_a_file_no_device_takes_evicts_nothing"): 1,
    ("tests/test_app_link_spool.py", "test_a_target_that_stopped_standing_after_selection_takes_nothing"): 1,
    ("tests/test_app_link_spool.py", "test_the_eleventh_file_evicts_the_oldest"): 1,
    ("tests/test_app_link_tool_confirm.py", "test_web_cannot_answer_a_device_card"): 1,
    ("tests/test_automation_access.py", "test_one_account_flooding_decisions_does_not_delay_another"): 1,
    ("tests/test_automation_store_lock.py", "test_a_lock_held_by_another_process_makes_update_wait_then_busy"): 1,
    ("tests/test_background_processes.py", "test_a_process_the_agent_stopped_wakes_nobody"): 1,
    ("tests/test_browser_agent_stop.py", "test_stop_monitor_signals_cooperative_stop_and_ends_run"): 1,
    ("tests/test_browser_interactive.py", "test_a_stopped_handover_does_not_queue_for_the_mutex"): 1,
    ("tests/test_browser_interactive.py", "test_a_watch_socket_forwards_nothing_while_its_grant_stands"): 1,
    ("tests/test_browser_jar.py", "test_a_queued_run_keeps_the_browser_marked_as_driven"): 1,
    ("tests/test_browser_jar.py", "test_a_run_of_one_account_waits_when_it_would_reset_the_other"): 1,
    ("tests/test_browser_jar.py", "test_a_run_stopped_while_it_waits_leaves_no_holder"): 1,
    ("tests/test_browser_jar.py", "test_one_runs_end_does_not_refuse_a_parallel_run"): 1,
    ("tests/test_browser_jar.py", "test_two_accounts_take_turns_on_the_shared_browser"): 1,
    ("tests/test_browser_queue.py", "test_a_run_of_one_account_that_would_reset_the_other_waits"): 1,
    ("tests/test_browser_queue.py", "test_stop_reaches_only_its_own_session"): 1,
    ("tests/test_browser_queue.py", "test_two_accounts_take_turns_on_the_shared_browser"): 1,
    ("tests/test_browser_render.py", "test_a_handover_in_progress_answers_busy_at_once"): 1,
    ("tests/test_certificate_reload.py", "test_a_load_the_listener_never_got_to_is_cancelled"): 1,
    ("tests/test_chat_wait.py", "test_the_forget_refresh_stays_with_the_chat"): 1,
    ("tests/test_chat_wait.py", "test_the_speech_sender_is_unchanged"): 1,
    ("tests/test_document_preview_queue.py", "test_no_place_is_shown_after_busy"): 1,
    ("tests/test_fair_queue.py", "test_a_group_shares_the_slots_only_with_itself"): 1,
    ("tests/test_fair_queue.py", "test_admit_holds_waiters_until_memory_frees"): 1,
    ("tests/test_fair_queue.py", "test_admit_only_lets_the_head_in"): 1,
    ("tests/test_fair_queue.py", "test_another_key_waits_for_every_caller_of_the_key"): 1,
    ("tests/test_fair_queue.py", "test_no_barging_past_a_waiting_key"): 1,
    ("tests/test_health.py", "test_a_caller_that_hangs_up_does_not_cancel_the_others"): 2,
    ("tests/test_health.py", "test_callers_during_a_slow_check_wait_for_the_one_collection"): 1,
    ("tests/test_inference_profile.py", "test_stop_local_server_leaves_alone_what_is_no_llama_server"): 1,
    ("tests/test_inference_profile.py", "test_stop_server_leaves_alone_what_is_no_llama_server"): 1,
    ("tests/test_ipc_notification.py", "test_engine_owned_expires_after_ttl"): 1,
    ("tests/test_local_engine_apply.py", "test_maintenance_done_frame_reaches_banner"): 1,
    ("tests/test_network_door.py", "test_a_chunked_upload_is_not_a_trailer"): 1,
    ("tests/test_network_door.py", "test_a_door_websocket_makes_its_sender_wait"): 1,
    ("tests/test_network_door.py", "test_a_dropped_pipeline_tells_the_request_in_flight"): 1,
    ("tests/test_network_door.py", "test_a_read_with_an_earlier_body_is_not_counted_as_head"): 2,
    ("tests/test_network_door.py", "test_a_repeat_refused_client_is_closed"): 1,
    ("tests/test_network_door.py", "test_a_slow_upload_is_not_a_slow_head"): 2,
    ("tests/test_network_door.py", "test_a_tls_client_that_ends_its_side_is_still_watched"): 1,
    ("tests/test_network_door.py", "test_a_tls_websocket_that_ends_its_side_is_still_watched"): 1,
    ("tests/test_network_restart_coalesce.py", "test_key_change_burst_coalesces_into_one_restart"): 1,
    ("tests/test_network_restart_coalesce.py", "test_separated_changes_each_restart"): 2,
    ("tests/test_proxy_streaming.py", "test_the_body_streams_to_the_upstream"): 1,
    ("tests/test_rate_limit_gate.py", "test_a_sleep_on_another_thread_leaves_the_fake_clock_alone"): 1,
    ("tests/test_session_crud_and_naming.py", "test_an_empty_rename_is_refused_before_the_engine"): 1,
    ("tests/test_session_crud_and_naming.py", "test_deleting_the_live_session_is_refused"): 1,
    ("tests/test_session_crud_and_naming.py", "test_shutdown_does_not_tell_the_callers_thread"): 1,
    ("tests/test_session_search_is_scoped.py", "test_iter_examines_files_and_yields_candidates_under_separate_bounds"): 1,
    ("tests/test_stack_quit_during_start.py", "test_a_browser_another_vaf_process_is_connected_to_is_left_running"): 1,
    ("tests/test_terminal_text.py", "test_the_app_shows_no_control_character_in_any_widget_toast_or_overlay"): 1,
    ("tests/test_tray_command_listener.py", "test_a_probe_that_sends_nothing_opens_no_window"): 1,
    ("tests/test_tray_command_listener.py", "test_a_reset_connection_does_not_end_the_listener"): 1,
    ("tests/test_tray_command_listener.py", "test_a_silent_client_does_not_hold_the_listener"): 1,
    ("tests/test_tray_quit_stops_only_its_own.py", "test_our_children_go_with_their_trees_a_namesake_stays"): 1,
    ("tests/test_tui_agent_bridge.py", "test_tool_turns_end_in_success_then_settle_to_idle"): 1,
    ("tests/test_tui_boot_bridge.py", "test_boot_skips_the_stack_without_a_compose_file"): 1,
    ("tests/test_tui_local_model.py", "test_a_running_turn_refuses_and_writes_nothing"): 1,
    ("tests/test_tui_transcript_replay.py", "test_boot_replay_keeps_the_banner_and_an_empty_session_stays_silent"): 1,
    ("tests/test_tui_unconditional_barge_in.py", "test_the_quiet_stop_stops_but_says_nothing"): 1,
    ("tests/test_tui_voice_capture.py", "test_cancel_stops_the_capture_and_sends_nothing"): 1,
    ("tests/test_tui_voice_capture.py", "test_the_bridge_reports_and_never_submits"): 1,
    ("tests/test_user_phone.py", "test_a_device_that_connected_resets_the_probe"): 1,
    ("tests/test_vllm_server.py", "test_stop_ignores_a_process_that_only_names_the_environment"): 2,
    ("tests/test_vllm_server.py", "test_stop_ignores_foreign_pid"): 1,
    ("tests/test_voice_call_queue.py", "test_the_grant_disarms_the_read_ahead"): 2,
    ("tests/test_voice_call_queue.py", "test_the_read_ahead_budget_counts_bytes_not_characters"): 1,
    ("tests/test_voice_call_queue.py", "test_the_read_ahead_stops_at_its_byte_budget"): 1,
    ("tests/test_voice_call_queue.py", "test_the_read_ahead_stops_when_the_wait_is_over"): 1,
    ("tests/test_whatsapp_account_process.py", "test_a_non_admin_cannot_start_what_is_not_theirs"): 1,
    ("tests/test_whatsapp_account_process.py", "test_a_non_admin_start_on_a_stopped_bridge_starts_only_them"): 1,
    ("tests/test_whatsapp_account_process.py", "test_a_restart_in_the_chat_sync_warm_up_leaves_one_loop"): 1,
    ("tests/test_whatsapp_account_process.py", "test_a_restart_whose_shutdown_overruns_reports_failure"): 1,
    ("tests/test_whatsapp_account_process.py", "test_a_stop_cancels_a_pending_cold_start"): 1,
    ("tests/test_whatsapp_account_process.py", "test_a_survivor_of_the_bridge_shutdown_blocks_a_second_node"): 1,
    ("tests/test_whatsapp_account_process.py", "test_a_timed_out_cold_start_whose_account_runs_answers_success"): 1,
    ("tests/test_whatsapp_account_process.py", "test_a_timed_out_cold_start_without_a_process_still_fails"): 1,
    ("tests/test_whatsapp_account_process.py", "test_an_account_start_into_a_bridge_with_nobody_keeps_it_up"): 1,
    ("tests/test_whatsapp_account_process.py", "test_concurrent_starts_spawn_one_process"): 1,
    ("tests/test_whatsapp_one_node_per_login.py", "test_qr_start_refuses_a_running_login"): 1,
    ("tests/test_whatsapp_own_switch.py", "test_a_switch_off_races_no_start"): 1,
    ("tests/test_whatsapp_own_switch.py", "test_nobody_to_run_is_a_400_not_a_start"): 1,
    ("tests/test_whatsapp_own_switch.py", "test_the_local_admins_switch_gates_only_their_own_process"): 2,
    ("tests/test_whatsapp_reconnector.py", "test_a_recovery_of_a_replaced_run_is_not_started"): 1,
    ("tests/test_workbook_worker.py", "test_busy_after_the_wait_and_at_the_shares"): 1,
    ("tests/test_workbook_worker.py", "test_workbook_admission_follows_the_rule"): 1,
    ("tests/test_xlsx_grid_save_route.py", "test_the_parse_and_the_chat_check_run_off_the_loop"): 1,
}

_DESCRIPTOR_EXCEPTIONS = {"tests/fd_window.py", "tests/test_mcp_stdio_deadline.py"}


def _test_sources():
    for path in sorted(_TESTS.rglob("*.py")):
        yield path.relative_to(_ROOT).as_posix(), path.read_text(encoding="utf-8",
                                                                  errors="replace")


@functools.lru_cache(maxsize=1)
def _tree_scans() -> tuple:
    """Both scans over the test tree, each file parsed once: ({(file, function): wall-clock
    gates}, {(file, function, kind): ordering sleeps})."""
    walls, orders = Counter(), Counter()
    for rel, text in _test_sources():
        clocked = any(word in text for word in _PREFILTER)
        sleeping = "sleep(" in text
        if not (clocked or sleeping):
            continue
        tree = ast.parse(text)
        if clocked:
            for func, n in wall_gates(tree).items():
                walls[(rel, func)] += n
        if sleeping:
            for (func, kind), n in ordering_sites(tree).items():
                orders[(rel, func, kind)] += n
    return walls, orders


def _wall_gates_in_tree() -> Counter:
    return Counter(_tree_scans()[0])


def _baseline_verdict(found: Counter, baseline: dict) -> list:
    """What is wrong with ``found`` against ``baseline``, one line per site."""
    wrong = []
    for key, n in sorted(found.items()):
        allowed = baseline.get(key, 0)
        if n > allowed:
            wrong.append(f"{key[0]}::{key[1]}: {n} wall-clock gate(s), {allowed} allowed. "
                         "A cost: pin it by growth (command_cost.best_cpu_time, "
                         "cpu_clock_step); a wait or an ordering: wait on the condition "
                         "(timing.wait_until, timing.async_wait_until) and assert the result")
    for key, allowed in sorted(baseline.items()):
        if found.get(key, 0) < allowed:
            wrong.append(f"{key[0]}::{key[1]}: the baseline allows {allowed}, the scan finds "
                         f"{found.get(key, 0)}: lower the entry in _WALL_GATES")
    return wrong


def test_no_new_wall_clock_gate():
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
    "five seconds": "def test_a():\n    t = time.monotonic()\n    assert time.monotonic() - t < 5\n",
    "ns at five seconds": "def test_a():\n    t = time.monotonic_ns()\n"
                          "    assert time.monotonic_ns() - t < 5_000_000_000\n",
    "abs at five seconds": "def test_a():\n    before = time.time()\n    x = make()\n"
                           "    assert abs(x - before) < 5\n",
    "a minute": "def test_a():\n    t = time.monotonic()\n    assert time.monotonic() - t < 60\n",
    "lower bound": "def test_a():\n    t = time.monotonic()\n"
                   "    assert time.monotonic() - t >= 0.5\n",
}
_NOT_FLAGGED = {
    "process time": "def test_a():\n    t = time.process_time()\n"
                    "    assert time.process_time() - t < 1\n",
    "not an assert": "def test_a():\n    t = time.monotonic()\n"
                     "    if time.monotonic() - t < 1:\n        pass\n",
    "bound by a name": "def test_a():\n    t = time.monotonic()\n"
                       "    assert time.monotonic() - t < LIMIT\n",
    "equality": "def test_a():\n    t = time.monotonic()\n    assert time.monotonic() - t != 0\n",
    "stamp bracket": "def test_a():\n    before = time.time()\n    created = make()\n"
                     "    after = time.time()\n    assert before <= created <= after\n",
    "abs of process time": "def test_a():\n    t = time.process_time()\n"
                           "    assert abs(time.process_time() - t) < 1\n",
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
    red (named elapsed); drop the stamps - red (abs stamp, stamp difference, stamp
    elapsed); drop the look through a call - red (abs stamp, wrapped); look through a call
    for subtractions only - red (wrapped elapsed); restore the 5 s exemption - red (five
    seconds, ns at five seconds, abs at five seconds, a minute)."""
    assert sum(wall_gates(_FLAGGED[label]).values()) == 1, label


@pytest.mark.parametrize("label", sorted(_NOT_FLAGGED))
def test_wall_clock_lookalikes_are_not_found(label):
    """MUTATION: count process_time as a clock - red (abs of process time, process time);
    look through every call - red (length of a formatted elapsed, format of a difference);
    count a bound that is not a literal - red (bound by a name)."""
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


# ---- fixed ordering sleeps ------------------------------------------------------------------

_SLEEP_OWNERS = {"time", "_time", "asyncio"}
_DRIVERS = {"run", "run_until_complete"}


def _literal_sleep(node) -> bool:
    """``time.sleep(x)``, ``_time.sleep(x)`` or ``asyncio.sleep(x)`` with a numeric literal
    above 0 as its first argument."""
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "sleep" and isinstance(node.func.value, ast.Name)
            and node.func.value.id in _SLEEP_OWNERS and node.args):
        return False
    first = node.args[0]
    return _number(first) and first.value > 0


def _yield_loop(node) -> bool:
    """``for _ in range(<literals>): await asyncio.sleep(0)``: a fixed number of yields."""
    if not (isinstance(node, ast.For) and isinstance(node.iter, ast.Call)
            and isinstance(node.iter.func, ast.Name) and node.iter.func.id == "range"
            and node.iter.args and all(_number(a) for a in node.iter.args)
            and len(node.body) == 1 and not node.orelse):
        return False
    stmt = node.body[0]
    call = stmt.value.value if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Await) \
        else None
    return (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
            and call.func.attr == "sleep" and isinstance(call.func.value, ast.Name)
            and call.func.value.id == "asyncio" and len(call.args) == 1
            and _number(call.args[0]) and call.args[0].value == 0)


def _polls(loop) -> bool:
    """A loop that waits on a condition: a ``while``, or a ``for`` whose own body holds a
    ``break``, a ``return`` or an ``if``."""
    if isinstance(loop, ast.While):
        return True
    return any(isinstance(node, (ast.Break, ast.Return, ast.If))
               for node in _own_nodes(loop))


def _driver_target(node):
    """The name ``asyncio.run(name())`` or ``<loop>.run_until_complete(name())`` runs."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
            and node.func.attr in _DRIVERS and node.args:
        arg = node.args[0]
        if isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name):
            return arg.func.id
    return None


def _ordering_in(func, follow: bool = True) -> Counter:
    """{"sleep": n, "yields": n} in the own body of ``func``, outside polling loops, and,
    with ``follow``, in the ``async def``s nested in it that it runs. One walk."""
    found, coroutines, driven = Counter(), {}, []
    stack = [(node, False) for node in func.body]
    while stack:
        node, polling = stack.pop()
        if isinstance(node, ast.AsyncFunctionDef):
            coroutines[node.name] = node
            continue
        if isinstance(node, _NESTED):
            continue
        if not polling and _yield_loop(node):
            found["yields"] += 1
            continue
        if isinstance(node, ast.Call):
            if not polling and _literal_sleep(node):
                found["sleep"] += 1
            target = _driver_target(node) if follow else None
            if target:
                driven.append(target)
        inner = polling or (isinstance(node, (ast.For, ast.AsyncFor, ast.While)) and _polls(node))
        stack.extend((child, inner) for child in ast.iter_child_nodes(node))
    for name in dict.fromkeys(driven):
        if name in coroutines:
            found += _ordering_in(coroutines[name], follow=False)
    return found


def _test_functions(tree):
    """The functions pytest collects as tests: ``test*`` at module level or in the body of a
    class named ``Test*`` (pytest's default ``python_classes``; no configuration here
    changes it). A helper class such as ``class Fake`` is not entered: its methods are
    fakes, even one named ``test_connection``."""
    stack = list(tree.body)
    while stack:
        node = stack.pop()
        if isinstance(node, ast.ClassDef):
            if node.name.startswith("Test"):
                stack.extend(node.body)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and node.name.startswith("test"):
            yield node


def ordering_sites(source):
    """Counter {(test function name, "sleep" or "yields"): count} of fixed waits that order a
    test: a literal sleep above zero in the own body of a ``test_*`` function, or of a
    coroutine nested in it that it runs, outside any polling loop; and a fixed-count yield
    loop there. Helpers, fakes and methods are not tests, so their sleeps are not counted;
    nor are ``sleep(0)``, a non-literal argument, or ``timing.settle``."""
    found = Counter()
    tree = source if isinstance(source, ast.AST) else ast.parse(source)
    for func in _test_functions(tree):
        for kind, n in _ordering_in(func).items():
            found[(func.name, kind)] += n
    return found


def ordering_sleeps(source):
    """Counter {test function name: fixed ordering sleeps and fixed-count yield loops}."""
    found = Counter()
    for (name, _kind), n in ordering_sites(source).items():
        found[name] += n
    return found


def _ordering_in_tree() -> Counter:
    return Counter(_tree_scans()[1])


def _ordering_verdict(found: Counter, baseline: dict) -> list:
    """What is wrong with ``found`` ({(file, function): n}) against ``baseline``."""
    wrong = []
    for key, n in sorted(found.items()):
        allowed = baseline.get(key, 0)
        if n > allowed:
            wrong.append(f"{key[0]}::{key[1]}: {n} fixed ordering sleep(s) or yield loop(s), "
                         f"{allowed} allowed. Order on the condition: timing.wait_until or "
                         "timing.async_wait_until, and assert the result; before an "
                         "absence, timing.settle")
    for key, allowed in sorted(baseline.items()):
        if found.get(key, 0) < allowed:
            wrong.append(f"{key[0]}::{key[1]}: the baseline allows {allowed}, the scan finds "
                         f"{found.get(key, 0)}: lower the entry in _ORDERING_SLEEPS")
    return wrong


def test_no_new_ordering_sleep():
    """MUTATION: add a fixed sleep to a test body outside the baseline - red; raise an entry
    above the scan - red."""
    found = Counter()
    for (rel, func, _kind), n in _ordering_in_tree().items():
        found[(rel, func)] += n
    assert _ordering_verdict(found, _ORDERING_SLEEPS) == []


def test_no_fixed_count_yield_loop():
    """A fixed number of event-loop yields orders nothing on a slower runner: none is left,
    and none is in the baseline. MUTATION: drop the yield-loop rule - red (the spelling)."""
    loops = sorted((rel, func) for (rel, func, kind), n in _ordering_in_tree().items()
                   if kind == "yields" and n)
    assert loops == [], loops


def test_the_ordering_baseline_only_shrinks():
    """MUTATION: drop the stale-entry check - red."""
    base = {("tests/a.py", "test_x"): 2}
    assert _ordering_verdict(Counter({("tests/a.py", "test_x"): 2}), base) == []
    assert len(_ordering_verdict(Counter({("tests/a.py", "test_x"): 3}), base)) == 1
    assert len(_ordering_verdict(Counter({("tests/b.py", "test_y"): 1}), {})) == 1
    (stale,) = _ordering_verdict(Counter({("tests/a.py", "test_x"): 1}), base)
    assert "lower the entry" in stale


_SLEEP_FLAGGED = {
    "body sleep": "def test_a():\n    start()\n    time.sleep(0.05)\n    check()\n",
    "flipped _time": "def test_a():\n    import time as _time\n    _time.sleep(1)\n",
    "driver sleep": "def test_a():\n    async def _go():\n        await asyncio.sleep(0.05)\n"
                    "    asyncio.run(_go())\n",
    "loop driver": "def test_a(loop):\n    async def _go():\n        await asyncio.sleep(1)\n"
                   "    loop.run_until_complete(_go())\n",
    "yield loop": "def test_a():\n    async def _go():\n        for _ in range(10):\n"
                  "            await asyncio.sleep(0)\n    asyncio.run(_go())\n",
    "plain for": "def test_a():\n    for i in range(3):\n        push(i)\n"
                 "        time.sleep(0.01)\n",
    "async test": "async def test_a():\n    await asyncio.sleep(0.1)\n",
    "test class method": "class TestRelay:\n    def test_a(self):\n        time.sleep(0.05)\n",
}
_SLEEP_NOT_FLAGGED = {
    "polling while": "def test_a():\n    while not done():\n        time.sleep(0.01)\n",
    "for with if": "def test_a():\n    for _ in range(50):\n        if done():\n"
                   "            break\n        time.sleep(0.01)\n",
    "for with break": "def test_a():\n    for _ in range(50):\n        time.sleep(0.01)\n"
                      "        break\n",
    "nested fake": "def test_a():\n    def fake():\n        time.sleep(1)\n    run(fake)\n",
    "helper": "def _helper():\n    time.sleep(1)\n",
    "zero alone": "def test_a():\n    time.sleep(0)\n",
    "non-literal": "def test_a():\n    time.sleep(DELAY)\n",
    "settle": "def test_a():\n    timing.settle(0.2)\n",
    "lambda": "def test_a():\n    run(lambda: time.sleep(1))\n",
    "class method": "def test_a():\n    class Fake:\n        def go(self):\n"
                    "            time.sleep(1)\n    run(Fake())\n",
    "helper class": "class Fake:\n    def test_connection(self):\n        time.sleep(1)\n",
    "driver not run": "def test_a():\n    async def _go():\n        await asyncio.sleep(1)\n"
                      "    hand(_go)\n",
    "yield loop with more": "def test_a():\n    async def _go():\n        for _ in range(3):\n"
                            "            poke()\n            await asyncio.sleep(0)\n"
                            "    asyncio.run(_go())\n",
}


@pytest.mark.parametrize("label", sorted(_SLEEP_FLAGGED))
def test_ordering_sleep_spellings_are_found(label):
    """MUTATION: stop following asyncio.run drivers - red (driver sleep, yield loop); stop
    following run_until_complete - red (loop driver); drop the yield-loop rule - red (yield
    loop); count only time.sleep - red (flipped _time, async test); skip every class body -
    red (test class method)."""
    assert sum(ordering_sleeps(_SLEEP_FLAGGED[label]).values()) == 1, label


@pytest.mark.parametrize("label", sorted(_SLEEP_NOT_FLAGGED))
def test_ordering_sleep_lookalikes_are_not_found(label):
    """MUTATION: count sleeps inside polling loops - red (polling while, for with if, for
    with break); count nested functions - red (nested fake, class method); count every
    nested coroutine - red (driver not run); count sleep(0) - red (zero alone); enter every
    class body - red (helper class)."""
    assert sum(ordering_sleeps(_SLEEP_NOT_FLAGGED[label]).values()) == 0, label


# The generator's positions: (statement lines, whether a sleep there counts). ``@S`` is the
# sleep; every position is valid inside a ``test_`` function body.
_POSITIONS = [
    (["@S"], True),
    (["for i in range(3):", "    poke(i)", "    @S"], True),
    (["while not done():", "    @S"], False),
    (["for _ in range(5):", "    if done():", "        break", "    @S"], False),
    (["for _ in range(5):", "    @S", "    break"], False),
    (["def fake():", "    @S"], False),
    (["fn = lambda: @S"], False),
    (["class Fake:", "    def go(self):", "        @S"], False),
    (["with lock:", "    @S"], True),
    (["try:", "    @S", "except OSError:", "    pass"], True),
]
_SLEEPS = [("time.sleep(0.05)", True), ("_time.sleep(2)", True), ("time.sleep(0)", False),
           ("time.sleep(delay)", False), ("timing.settle(0.1)", False),
           ("asyncio.sleep(0.01)", True)]


def _draw_test(rng) -> tuple:
    """A generated test function and the count its construction says the scan finds."""
    lines, expected = ["def test_drawn():"], 0
    driver = rng.random() < 0.4
    indent = "        " if driver else "    "
    if driver:
        lines.append("    async def _go():")
    for _ in range(rng.randint(1, 6)):
        shape, counts = rng.choice(_POSITIONS)
        call, live = rng.choice(_SLEEPS)
        if call.startswith("asyncio"):
            # Awaited only where the generated code is a coroutine's own body; a function,
            # a lambda or a method there gets the blocking sleep instead.
            own = driver and not shape[0].startswith(("def ", "class ", "fn ="))
            call = "await " + call if own else "time.sleep(0.05)"
        lines += [indent + line.replace("@S", call) for line in shape]
        expected += counts and live
    lines.append(indent + "pass")
    if driver:
        runs = rng.random() < 0.7
        lines.append("    asyncio.run(_go())" if runs else "    keep(_go)")
        expected = expected if runs else 0
    return "\n".join(lines) + "\n", expected


def test_fuzz_the_ordering_scan_against_its_generator():
    """Seeded: the generator places sleeps in known positions (body, driver run or not,
    polling ``while``, ``for`` with and without ``if``/``break``, nested fake, lambda,
    class method, literal 0, a name, ``timing.settle``) and knows whether each counts.
    VAF_SLEEP_SCAN_FUZZ_DRAWS raises the draw count outside the suite. A draw is at most 28
    lines. MUTATION: count sleeps in polling loops - red; stop following drivers - red."""
    rng = random.Random(0x5EE9)
    draws = int(os.environ.get("VAF_SLEEP_SCAN_FUZZ_DRAWS", "200"))
    for _ in range(draws):
        source, expected = _draw_test(rng)
        assert sum(ordering_sleeps(source).values()) == expected, source


# ---- timing.wait_until -----------------------------------------------------------------------

class _ModuleClock:
    """A clock and a sleep for timing's own seams: sleeping moves the clock."""

    def __init__(self):
        self.now = 100.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds

    async def async_sleep(self, seconds):
        self.sleep(seconds)


def _raises(*_args):
    raise AssertionError("a sleep or clock this test forbids was called")


def _on_this_thread(fake, real):
    """``fake`` on the calling thread, ``real`` on every other: a shared clock or sleep this
    test replaces must not reach a loop another test left running (tests/fake_clock.py)."""
    owner = threading.current_thread()
    return lambda *args: fake(*args) if threading.current_thread() is owner else real(*args)


def _async_on_this_thread(fake, real):
    """`_on_this_thread` for a coroutine function such as ``asyncio.sleep``."""
    owner = threading.current_thread()

    async def sleep(*args):
        if threading.current_thread() is owner:
            return fake(*args)
        return await real(*args)
    return sleep


def test_wait_until_returns_at_once_without_sleeping(monkeypatch):
    """MUTATION: sleep before the first check - red."""
    monkeypatch.setattr(timing, "_sleep", _raises)
    assert timing.wait_until(lambda: True) is True


def test_wait_until_is_false_at_the_deadline(monkeypatch):
    """The clock is timing's own seam, never the shared time module. MUTATION: return True
    at the deadline - red; ignore the deadline - red (it never returns)."""
    clock = _ModuleClock()
    monkeypatch.setattr(timing, "_monotonic", clock.monotonic)
    monkeypatch.setattr(timing, "_sleep", clock.sleep)
    assert timing.wait_until(lambda: False, timeout=1.0, interval=0.25) is False
    assert clock.sleeps == [0.25] * 4


def test_wait_until_survives_a_patched_time_module(monkeypatch):
    """A test that patches time.sleep and time.monotonic process-wide (a fake clock) does
    not reach timing: it captured both at import. MUTATION: read time.sleep at call time -
    red."""
    calls = []
    monkeypatch.setattr(time, "sleep", only_on_thread(_raises))
    monkeypatch.setattr(time, "monotonic", _on_this_thread(_raises, time.monotonic))
    assert timing.wait_until(lambda: calls.append(1) or len(calls) >= 3,
                             timeout=5.0, interval=0.001) is True
    assert len(calls) == 3


def test_async_wait_until_twin(monkeypatch):
    """The coroutine twin: untouched by a patched shared asyncio.sleep (time.monotonic stays:
    the event loop reads it itself), at once without sleeping, and False at the deadline on
    its own seams. The patched shared sleep comes first, so its mutation fails at once
    instead of sleeping for real against a clock that never moves. MUTATION: await
    asyncio.sleep at call time - red."""
    calls = []

    async def _patched():
        assert await timing.async_wait_until(lambda: calls.append(1) or len(calls) >= 3,
                                             timeout=5.0, interval=0.001) is True
    monkeypatch.setattr(asyncio, "sleep", _async_on_this_thread(_raises, asyncio.sleep))
    asyncio.run(_patched())
    assert len(calls) == 3
    monkeypatch.undo()
    clock = _ModuleClock()

    async def _go():
        monkeypatch.setattr(timing, "_async_sleep", _raises)
        assert await timing.async_wait_until(lambda: True) is True
        monkeypatch.setattr(timing, "_monotonic", clock.monotonic)
        monkeypatch.setattr(timing, "_async_sleep", clock.async_sleep)
        assert await timing.async_wait_until(lambda: False, timeout=1.0, interval=0.5) is False
        assert clock.sleeps == [0.5, 0.5]
    asyncio.run(_go())


def test_settle_sleeps_the_whole_time(monkeypatch):
    """MUTATION: return at once - red."""
    clock = _ModuleClock()
    monkeypatch.setattr(timing, "_sleep", clock.sleep)
    monkeypatch.setattr(timing, "_async_sleep", clock.async_sleep)
    timing.settle(0.2)
    asyncio.run(timing.settle_async(0.3))
    assert clock.sleeps == [0.2, 0.3]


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
