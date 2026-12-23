# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The interrupt helper (tests/interrupts.py) leaves nothing behind for the tests after it.

Found by the whole suite in one process: the interrupts of tests/test_fair_queue.py had left a
QueueBusy "being handled", so it stood in the `__context__` of every exception raised after it,
and tests/test_local_api_outage.py, which reads that chain, failed."""
import contextlib

import pytest

from interrupts import assert_nothing_left, interrupted_at


def _swallows():
    with contextlib.suppress(LookupError):
        raise LookupError("swallowed")
    try:
        raise LookupError("caught")
    except LookupError:
        pass


def test_an_interrupt_on_any_line_leaves_no_exception_being_handled():
    """Also on the closing line of a `with` that has just swallowed one. MUTATION: call it
    without the generator in `interrupted` - red."""
    step = 1
    while interrupted_at(_swallows, step, ("test_interrupts.py",)):
        assert_nothing_left()
        step += 1
    assert step > 6, "anchor lost: almost no line was interrupted"


def test_only_the_named_file_is_interrupted():
    """`fair_queue.py` is not `test_fair_queue.py`: the test's own code runs to its end.
    MUTATION: compare the ends of the names - red."""
    assert not interrupted_at(_swallows, 1, ("errupts.py",))
    assert interrupted_at(_swallows, 1, ("test_interrupts.py",))


def test_the_check_sees_an_exception_that_stayed():
    """MUTATION: compare nothing in `assert_nothing_left` - red."""
    try:
        raise LookupError("being handled")
    except LookupError as handled:
        assert_nothing_left(handled)
        with pytest.raises(AssertionError, match="still being handled"):
            assert_nothing_left()
