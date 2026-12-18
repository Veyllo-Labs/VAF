# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The live-view wire types, pinned across the two languages that share them.

Rule 2 says prefer a CI guard over a prose rule, and this is the cleanest case of
it in the repo: `vaf/core/progress.py` names ten wire types in Python and
`web/app/page.tsx` switches on the same ten literals in TypeScript, and NOTHING
else connects them. A rename on one side is not an error on the other - the
frontend's else-if chain has no default branch, so the payload arrives, matches
nothing and is dropped in silence.

THE INCIDENT CLASS THIS GUARDS. Two fields have already been lost exactly this
way, `diffs` and `activity`, and the comment recording it still sits in
page.tsx's coder handler. Both were backend payload changes that the field-by-field
rebuild on the frontend simply did not forward. A type rename is the same failure
one level up: instead of one missing field, the whole view goes dark.

WHAT THIS DELIBERATELY DOES NOT REQUIRE. An embedder's own view type does not have
to appear in `VAF_LIVE_VIEW_TYPES`. That set is VAF's own ten views, and it is
what the guard can check; a third party declares their own type and ships their own
consumer, which this repo cannot see.
"""
import ast
import functools
from pathlib import Path

from vaf.core.progress import VAF_LIVE_VIEW_TYPES

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "web" / "app" / "page.tsx"
INTERFACE = ROOT / "vaf" / "harness" / "web_interface.py"


@functools.lru_cache(maxsize=1)
def _trees() -> tuple:
    """Every module under vaf/, parsed once for the scans below."""
    return tuple((path, ast.parse(path.read_text(encoding="utf-8")))
                 for path in sorted((ROOT / "vaf").rglob("*.py")))


def _produced_types() -> dict:
    """Every live-view type a producer under vaf/ hands the event port, with where: the
    first argument of `StatePublisher(...)` and the type of `publish(None, "...", ...)`.
    A literal at the call, because that is the type the browser switches on."""
    found = {}
    for path, tree in _trees():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            arg = None
            if name == "StatePublisher" and node.args:
                arg = node.args[0]
            elif (name == "publish" and len(node.args) >= 2
                  and isinstance(node.args[0], ast.Constant) and node.args[0].value is None):
                arg = node.args[1]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                found.setdefault(arg.value, []).append(
                    f"{path.relative_to(ROOT).as_posix()}:{node.lineno}")
    return found


def test_every_declared_view_type_has_a_frontend_handler() -> None:
    """A type the backend sends and the frontend does not know is a silent drop."""
    src = PAGE.read_text(encoding="utf-8")
    missing = [t for t in sorted(VAF_LIVE_VIEW_TYPES)
               if f"data.type === '{t}'" not in src]
    assert not missing, (
        f"no handler in web/app/page.tsx for: {missing}. The type dispatch there has no "
        "default branch, so these payloads arrive and are dropped without a trace."
    )


def test_every_declared_view_type_is_actually_produced() -> None:
    """A type nobody sends is a promise the set should not be making.
    MUTATION: rename the browser loop's "browser_step_update" - red."""
    produced = _produced_types()
    unsent = sorted(t for t in VAF_LIVE_VIEW_TYPES if t not in produced)
    assert not unsent, (
        f"declared in VAF_LIVE_VIEW_TYPES but produced nowhere under vaf/: {unsent}. "
        "Either wire it up or drop it from the set."
    )


def test_the_set_is_complete_for_what_the_publishers_produce() -> None:
    """The other direction: a new live view must join the set, or it is unguarded.
    Every StatePublisher's type is a live view by construction.
    MUTATION: add StatePublisher("scanner_state") anywhere under vaf/tools - red."""
    produced = _produced_types()
    publishers = set()
    for path, tree in _trees():
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "StatePublisher"
                    and node.args and isinstance(node.args[0], ast.Constant)):
                publishers.add(node.args[0].value)
    unguarded = sorted(publishers - set(VAF_LIVE_VIEW_TYPES))
    assert not unguarded, (
        f"live view types published but not declared: {unguarded} at "
        f"{[produced[t] for t in unguarded]}. Add them to VAF_LIVE_VIEW_TYPES in "
        "vaf/core/progress.py so this guard covers them."
    )


def test_the_web_listener_maps_exactly_the_declared_set() -> None:
    """The web listener's live views ARE the declared set, imported, not copied: a second
    list would be a second place to forget a view."""
    from vaf.harness import web_interface

    import vaf

    assert web_interface._LIVE_VIEW_FRAMES is VAF_LIVE_VIEW_TYPES
    assert VAF_LIVE_VIEW_TYPES <= vaf.UI_EVENT_TYPES


def test_the_wire_type_is_never_derived_from_a_name() -> None:
    """`subagent_update` is the coder's live editor feed and matches no naming rule.

    Any `f"{kind}_state"` decoration renames it to a type the frontend does not
    handle, and the editor pane goes dark. The map is the identity map on purpose.
    """
    src = INTERFACE.read_text(encoding="utf-8")
    assert '"type": f"' not in src and "'type': f'" not in src, (
        "a wire type is being built with an f-string in web_interface.py; the type must "
        "be a literal, because subagent_update is not derivable from any agent name"
    )
    for path, tree in _trees():
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "StatePublisher"
                    and node.args):
                assert isinstance(node.args[0], ast.Constant), (
                    f"{path.relative_to(ROOT).as_posix()}:{node.lineno} builds a live-view type; "
                    "it must be a literal")


def test_one_relay_for_the_live_views() -> None:
    """The reason this guard exists: eight copies of one transport fork once. One relay
    hop in the web listener, shrink-only: a second copy is a second place for the session
    and room stamps to be right about."""
    src = INTERFACE.read_text(encoding="utf-8")
    assert src.count("relay(payload)") == 1, (
        "the live-view relay is called more than once in web_interface.py; there must be "
        "exactly one, in _deliver_live_view"
    )
