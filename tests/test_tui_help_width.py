# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The help overlay (F1) of the terminal app fits the terminal it opens in.

THE DEFECT. `#help-box` was a fixed 76 cells with nothing capping it at the screen. Below
76 columns the box kept its width, pinned to x=0, and the terminal cut its right side off:
the right border, the end of every description and the end of `esc closes`. At 40 columns
only 10 cells of the description column were visible.

THE FIX, in CSS only. `max-width: 100%` caps the box at the screen. Below 60 columns a
description column beside the 27-cell key column is too narrow and splits words, so the
screen's breakpoint class `-stacked` puts each command's description under its key,
indented by 2. Stacking costs rows, and a 24-row terminal then left the command list 2
lines, so below 60 the box also drops its title margins and half its padding, and the six
Keys rows stay beside a 19-cell key column; only below 40 columns (`-narrow`), where that
column would split words, do they stack too. From 76 up the box renders exactly as before.

NAMED BOUNDARY. At 24 rows the `esc closes` line stays on screen down to 22 columns. At 20
and narrower the stacked Keys section alone is taller than the screen, so the screen
scrolls the box; capping the box height would only clip the line inside the box instead.

MUTATIONS, each turns the named test red:
- drop `max-width: 100%` from `#help-box` -> test_the_help_box_stays_inside_narrow_terminals;
- delete `HORIZONTAL_BREAKPOINTS`, or the `-stacked #help-commands .help-row` vertical
  layout, or move the breakpoint 60 to 58 ->
  test_below_60_columns_each_command_stacks_under_its_key;
- delete the stacked `#help-commands .help-key { width: 1fr; }` (the 31-cell `/session` key
  then wraps in 27 cells) -> test_below_60_columns_each_command_stacks_under_its_key;
- delete the 19-cell Keys column rule -> test_from_40_to_59_columns_the_keys_stay_beside_their_key
  and test_a_24_row_terminal_keeps_the_command_list_readable;
- drop `-narrow` from the vertical layout rule, or move the breakpoint 40 to 36 ->
  test_below_40_columns_the_keys_stack_too;
- drop the stacked box padding or the stacked title margins ->
  test_a_24_row_terminal_keeps_the_command_list_readable;
- move the breakpoint 60 to 61 -> test_from_60_columns_the_two_columns_return;
- `#help-box` width 74, `.help-key` width 26, or the breakpoint at 80 ->
  test_76_and_wider_render_as_before;
- lower the breakpoint to 46 -> test_no_description_word_outgrows_its_column_at_the_breakpoint;
- a one-time width check in `on_mount` instead of the breakpoints ->
  test_a_resize_while_open_switches_the_form.
"""
import asyncio

import pytest

from test_tui_app_smoke import _settle, smoke_app  # noqa: F401
from vaf.cli.tui_app.screens import HelpScreen

HEIGHT = 40
# The right edge of a round border, top to bottom.
RIGHT_BORDER = {"╮", "│", "╯"}


def _texts():
    """The description text of every row, in the order the help mounts them."""
    return [desc for _key, desc in HelpScreen.KEY_ROWS + HelpScreen.command_rows()]


def _form(app):
    screen = app.screen
    for name in ("narrow", "stacked", "columns"):
        if screen.has_class(f"-{name}"):
            return name
    return None


async def _open_help(app, pilot):
    await pilot.pause()
    await pilot.press("f1")
    # The breakpoint class lands with the screen's first resize, one pass after the mount;
    # measuring before it reads the unstyled layout.
    assert await _settle(pilot, lambda: isinstance(app.screen, HelpScreen)
                         and bool(app.screen.query("#help-box")) and _form(app) is not None)
    await pilot.pause()
    await pilot.pause()


KEY_ROWS = "#help-box > .help-row"
COMMAND_ROWS = "#help-commands .help-row"


def _rows(app, rows=".help-row"):
    """(key, description) pairs of the rows the selector names, in mount order."""
    return [(row.query_one(".help-key"), row.query_one(".help-desc"))
            for row in app.screen.query(rows)]


def _run(smoke, width, body, height=HEIGHT):
    app, bridge = smoke.app, smoke.bridge

    async def _drive():
        async with app.run_test(size=(width, height)) as pilot:
            await _open_help(app, pilot)
            await body(app, pilot)

    asyncio.run(_drive())
    bridge.shutdown()


@pytest.mark.parametrize("width", [30, 40, 50, 59, 60, 64, 70, 75])
def test_the_help_box_stays_inside_narrow_terminals(smoke_app, width):
    async def body(app, pilot):
        box = app.screen.query_one("#help-box").region
        assert box.x >= 0 and box.right <= width, f"box {box} runs past {width} columns"

        strips = app.screen._compositor.render_strips()
        for y in range(box.y, box.bottom):
            cell = strips[y].text[box.right - 1:box.right]
            assert cell in RIGHT_BORDER, f"row {y}: right border missing, got {cell!r}"

        for _key, desc in _rows(app):
            r = desc.region
            assert r.x >= box.x and r.right <= box.right, f"description {r} leaves box {box}"
        esc = app.screen.query_one(".modal-keys").region
        assert esc.x >= box.x and esc.right <= box.right and box.y <= esc.y < box.bottom

    _run(smoke_app, width, body)


async def _assert_stacked(app, pilot, rows, need_wrap):
    for key, desc in rows:
        assert desc.region.y > key.region.y, f"{desc.region} not under {key.region}"
        assert desc.region.x == key.region.x
        assert desc.content_region.x == key.region.x + 2
        # The key spans the row too: a 27-cell key column would wrap the 31-cell
        # `/session <id>|new|rename <name>` although the row has room for it.
        assert key.region.width == desc.region.width, f"{key.region} vs {desc.region}"

    # A description that wraps keeps the indent on every line: scroll it into view
    # and read the cells of each of its lines.
    tall = [d for _k, d in rows if d.region.height > 1]
    if need_wrap:
        assert tall, "no description wraps at this width"
    for desc in tall:
        app.screen.query_one("#help-commands").scroll_to_widget(desc, animate=False)
        await pilot.pause()
        await pilot.pause()
        r, x = desc.region, desc.content_region.x
        assert x == r.x + 2
        strips = app.screen._compositor.render_strips()
        for y in range(r.y, r.bottom):
            line = strips[y].text
            assert line[r.x:x] == "  ", f"line {y} is not indented: {line!r}"
            assert line[x] != " ", f"line {y} does not start at the indent: {line!r}"


@pytest.mark.parametrize("width", [30, 40, 59])
def test_below_60_columns_each_command_stacks_under_its_key(smoke_app, width):
    async def body(app, pilot):
        assert _form(app) in ("narrow", "stacked")
        rows = _rows(app, COMMAND_ROWS)
        assert len(rows) == len(HelpScreen.command_rows()) > 6
        # At 30 and 40 columns the longest description (41 cells) wraps; at 59 none does.
        await _assert_stacked(app, pilot, rows, need_wrap=width < 59)

    _run(smoke_app, width, body)


@pytest.mark.parametrize("width", [40, 59])
def test_from_40_to_59_columns_the_keys_stay_beside_their_key(smoke_app, width):
    async def body(app, pilot):
        assert _form(app) == "stacked"
        rows = _rows(app, KEY_ROWS)
        assert len(rows) == len(HelpScreen.KEY_ROWS)
        for (key, desc), (_k, text) in zip(rows, HelpScreen.KEY_ROWS):
            assert desc.region.y == key.region.y
            assert key.region.width == 19
            assert desc.region.x == key.region.right
            longest = max(text.split(), key=len)
            assert len(longest) <= desc.content_region.width, (
                f"{longest!r} splits in a {desc.content_region.width}-cell column")

    _run(smoke_app, width, body)


@pytest.mark.parametrize("width", [30, 39])
def test_below_40_columns_the_keys_stack_too(smoke_app, width):
    async def body(app, pilot):
        assert _form(app) == "narrow"
        rows = _rows(app, KEY_ROWS)
        assert len(rows) == len(HelpScreen.KEY_ROWS)
        # At 30 columns "inline a file into the message" (30 cells) wraps.
        await _assert_stacked(app, pilot, rows, need_wrap=width == 30)

    _run(smoke_app, width, body)


# Lines of the command list on a 24-row terminal, the most each width reaches: the rest
# of the box is its border, the two titles, the Keys rows and `esc closes`, with no blank
# line left. Below 60 columns it was 2 lines (one command) before the stacked form
# gave its rows back.
@pytest.mark.parametrize("width,lines", [(22, 5), (30, 5), (40, 11), (50, 12), (59, 13)])
def test_a_24_row_terminal_keeps_the_command_list_readable(smoke_app, width, lines):
    async def body(app, pilot):
        box = app.screen.query_one("#help-box").region
        assert box.y >= 0 and box.bottom <= 24, f"box {box} runs past 24 rows"
        commands = app.screen.query_one("#help-commands")
        assert commands.region.height >= lines, (
            f"{commands.region.height} lines of commands at {width}x24")
        # The list is longer than the view, and the scrollbar says so.
        assert commands.max_scroll_y > 0 and commands.show_vertical_scrollbar
        esc = app.screen.query_one(".modal-keys").region
        assert esc.bottom <= 24 and box.y <= esc.y < box.bottom

    _run(smoke_app, width, body, height=24)


@pytest.mark.parametrize("width", [60, 76])
def test_from_60_columns_the_two_columns_return(smoke_app, width):
    async def body(app, pilot):
        assert _form(app) == "columns"
        rows = _rows(app)
        for key, desc in rows:
            assert desc.region.y == key.region.y
            assert desc.region.x >= key.region.right
        assert len({desc.region.x for _k, desc in rows}) == 1

    _run(smoke_app, width, body)


@pytest.mark.parametrize("width,box_x", [(76, 0), (80, 2), (120, 22)])
def test_76_and_wider_render_as_before(smoke_app, width, box_x):
    async def body(app, pilot):
        assert _form(app) == "columns"
        box = app.screen.query_one("#help-box").region
        assert tuple(box) == (box_x, 5, 76, 30)
        key, desc = _rows(app)[0]
        assert key.region.width == 27
        assert desc.region.x == box.x + 30 and desc.region.width == 43
        assert app.screen.query_one(".modal-keys").region.width == 70

    _run(smoke_app, width, body)


def test_no_description_word_outgrows_its_column_at_the_breakpoint(smoke_app):
    width = dict((name, w) for w, name in HelpScreen.HORIZONTAL_BREAKPOINTS)["-columns"]

    async def body(app, pilot):
        assert _form(app) == "columns"
        rows = _rows(app)
        texts = _texts()
        assert len(rows) == len(texts)
        for (_key, desc), text in zip(rows, texts):
            longest = max(text.split(), key=len)
            assert len(longest) <= desc.content_region.width, (
                f"{longest!r} ({len(longest)} cells) does not fit a "
                f"{desc.content_region.width}-cell description column at {width} columns")

    _run(smoke_app, width, body)


def test_a_resize_while_open_switches_the_form(smoke_app):
    app, bridge = smoke_app.app, smoke_app.bridge
    seen = []

    async def _drive():
        async with app.run_test(size=(100, HEIGHT)) as pilot:
            await _open_help(app, pilot)
            seen.append(_form(app))
            for width in (50, 30, 59, 60, 100):
                await pilot.resize_terminal(width, HEIGHT)
                await _settle(pilot, lambda: app.screen.size.width == width)
                await pilot.pause()
                seen.append(_form(app))

    asyncio.run(_drive())
    bridge.shutdown()
    assert seen == ["columns", "stacked", "narrow", "stacked", "columns", "columns"]
