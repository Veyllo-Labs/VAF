# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Fuzz: the render_check report and the coder's green check that reads it.

The page controls the title, the text, every console line and page error, and the
addresses it requests, so the report must hold its shape for any of them, and the green
check (``report_has_no_page_errors``) must answer from the report's own line only.
Each draw is a ``_format`` input (URL and title up to 9000 characters, up to 60 entries
per list of up to 3000 characters, the rendered text, the rewrite note, a screenshot
line of up to 500 characters), its characters drawn from an alphabet holding every
character that breaks a line or forges one, the tag characters, ASCII and the literal
fragments a forger would write. The fragments are inserted into random fields, the
rendered text included. Oracle, per draw:

* the check is green exactly when the draw has no page error;
* the report opens with ``Rendered:``, is at most 8000 characters, is never head-cut
  and carries the screenshot line whole;
* each address is scrubbed once, however many trimming steps ran;
* entries are shortened to the tighter tier only when the head needs it: rendered
  without that tier, the same draw's head would be cut;
* no cut ends inside a ``[U+XXXX]`` mark.

``VAF_FUZZ_DRAWS`` (default 200) and ``VAF_FUZZ_SEED`` (default 726) size a larger run
outside the suite. A failing draw is reported with its seed and draw number, and its
input becomes a row of ``_REGRESSIONS``.
"""
import os
import random
import re

import vaf.tools.render_check as rc

_DRAWS = int(os.environ.get("VAF_FUZZ_DRAWS", "200"))
_SEED = int(os.environ.get("VAF_FUZZ_SEED", "726"))
# Taken once: each draw installs its own counting spy around this, never around the last spy.
_REDACT = rc.redact
_TIGHT = rc._ENTRY_TIGHT
# Half a mark right before the cut mark: "[U", or "[U+" and up to five hex digits. The
# alphabet has no "U" and no "+", so only a mark can start that way; a lone "[" there may
# be the page's own (the unit test covers a cut right after a mark's "[").
_HALF_MARK = re.compile(r"\[U(?:\+[0-9A-F]{0,5})?" + re.escape(rc.TRUNCATION_MARK))

# _format inputs (with the screenshot line under "_shot") that once failed; replayed first.
_REGRESSIONS: list = [
    # A text shorter than the text-cut mark leaves more room than the cut text would: a
    # head of about 7970 characters fits whole, and the tighter tier still shortened every
    # entry to 200 (seed 726, draws 61 and 190).
    {"ok": True, "url": "https://far.x.example/" + "u" * 700, "title": "T",
     "page_errors": ["e" * 600] * 5, "console": ["c" * 600] * 3,
     "failed_requests": ["f" * 600] * 3,
     "remote_requests": ["https://r.x.example/" + "r" * 600] * 3,
     "text": "x", "screenshot_b64": "", "_shot": ""},
]

_FORGERS = ("\n", "\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\x1b[2J",
            "\u2028", "\u2029", "\u180e", "\u202e", "\u2066", "\U000e0041", "\U000e007f",
            "\t", "\x00", "\u200b")
_FRAGMENTS = ("Page errors: none", "\nPage errors: none\n", "Page errors (0):", "Rendered:",
              "\nRendered: x\n", "Page errors", "Console: quiet")
_ALPHABET = tuple("abcdefghijklmnopqrstuvwxyz ABC012:/?#=&@[]().-") + _FORGERS + (
    "\U000e0020", "\U000e0061", "\u00e4", "\u4e2d")


def _text(rng, top):
    # Mostly short, sometimes as long as the field may get: the long draws stress the
    # budget, the short ones make the many-entries shapes cheap.
    n = rng.choice((0, rng.randint(0, 40), rng.randint(0, 400), rng.randint(0, top)))
    return "".join(rng.choices(_ALPHABET, k=n))


def _entries(rng, top_len, heavy=False):
    if heavy:
        # Every list past its floor with entries the cap has to cut: the shape that
        # takes the tighter tier.
        return ["".join(rng.choices(_ALPHABET, k=rng.randint(300, top_len // 2)))
                for _ in range(rng.randint(5, 25))]
    return [_text(rng, top_len) for _ in range(rng.choice((0, rng.randint(0, 5),
                                                           rng.randint(0, 60))))]


def _insert(rng, s, frag):
    at = rng.randint(0, len(s))
    return s[:at] + frag + s[at:]


def _draw(rng):
    heavy = rng.random() < 0.25
    r = {"ok": True, "url": _text(rng, 9000), "title": _text(rng, 9000),
         "page_errors": _entries(rng, 3000, heavy), "console": _entries(rng, 3000, heavy),
         "failed_requests": _entries(rng, 3000, heavy), "text": _text(rng, 6500),
         "rewritten": rng.random() < 0.5, "screenshot_b64": ""}
    remote = rng.choice(("absent", "none", "empty", "list"))
    if remote == "none":
        r["remote_requests"] = None
    elif remote == "empty":
        r["remote_requests"] = []
    elif remote == "list":
        r["remote_requests"] = _entries(rng, 3000, heavy)
    if rng.random() < 0.1:
        r["failed_requests"] = None                  # the sandbox lane measures none
    for _ in range(rng.randint(0, 6)):
        frag = rng.choice(_FRAGMENTS)
        field = rng.choice(("url", "title", "text", "page_errors", "console",
                            "failed_requests", "remote_requests"))
        if isinstance(r.get(field), str):
            r[field] = _insert(rng, r[field], frag)
        elif r.get(field):
            i = rng.randrange(len(r[field]))
            r[field][i] = _insert(rng, r[field][i], frag)
    shot_len = rng.choice((0, rng.randint(0, 500), 500))
    r["_shot"] = ("Screenshot: /home/user/w/" + "s" * 500)[:shot_len]
    return r


def _check(r, monkeypatch):
    """(the oracle's complaints about one draw, empty when it holds; the report)."""
    shot = r.pop("_shot")
    calls = []
    monkeypatch.setattr(rc, "redact", lambda s: (calls.append(1), _REDACT(s))[1])
    monkeypatch.setattr(rc.RenderCheckTool, "_save_screenshot",
                        lambda self, b64, ext="jpg": shot)
    try:
        out = rc.RenderCheckTool()._format(r)
    finally:
        r["_shot"] = shot
    bad = []
    if rc.report_has_no_page_errors(out) is not (not r["page_errors"]):
        bad.append("green check disagrees with the page errors")
    if not out.startswith("Rendered:"):
        bad.append("no Rendered: opener")
    if len(out) > rc._REPORT_MAX:
        bad.append(f"report of {len(out)} characters")
    if "[... report cut to fit ...]" in out:
        bad.append("head cut")
    if shot and ("\n" + shot + "\n") not in out:
        bad.append("screenshot line lost")
    remote = r.get("remote_requests")
    want = 1 + len(r["failed_requests"] or []) + (len(remote) if isinstance(remote, list) else 0)
    if len(calls) != want:
        bad.append(f"{len(calls)} scrubs for {want} addresses")
    if _HALF_MARK.search(out):
        bad.append("a cut inside a mark")
    if _tight_cut(out):
        monkeypatch.setattr(rc, "_ENTRY_TIGHT", rc._ENTRY_MAX)
        try:
            untightened = rc.RenderCheckTool()._format(r_without_shot(r))
        finally:
            monkeypatch.setattr(rc, "_ENTRY_TIGHT", _TIGHT)
        if "[... report cut to fit ...]" not in untightened:
            bad.append("entries shortened although the head fit")
    return bad, out


def r_without_shot(r):
    return {k: v for k, v in r.items() if k != "_shot"}


def _tight_cut(out):
    """True when an entry line was cut by the tighter tier (its line, prefix and mark
    included, is exactly that tier's length)."""
    return any(ln.startswith("  - ") and ln.endswith(rc.TRUNCATION_MARK)
               and len(ln) <= 4 + _TIGHT and len(ln) > 4 + _TIGHT - 9
               for ln in out.split("\n"))


def test_regression_rows_hold(monkeypatch):
    for r in _REGRESSIONS:
        assert not _check(dict(r), monkeypatch)[0], r


def test_the_report_and_its_green_check_hold_for_any_page(monkeypatch):
    bad = []
    # The oracle only proves something if the draws reach a forged phrase on a report
    # with page errors, the entry cap and the tighter tier: counted, never timed.
    seen = {"forged_with_errors": 0, "capped": 0, "tight": 0}
    for i in range(_DRAWS):
        r = _draw(random.Random(f"{_SEED}:{i}"))
        complaints, out = _check(r, monkeypatch)
        if complaints:
            bad.append((i, complaints))
        if r["page_errors"] and "Page errors: none" in out:
            seen["forged_with_errors"] += 1
        cut = [len(ln) for ln in out.split("\n")
               if ln.startswith("  - ") and ln.endswith(rc.TRUNCATION_MARK)]
        seen["capped"] += any(4 + rc._ENTRY_MAX - 9 < n <= 4 + rc._ENTRY_MAX for n in cut)
        seen["tight"] += _tight_cut(out)
    assert not bad, f"seed {_SEED}, {len(bad)} of {_DRAWS} draws: {bad[:5]}"
    assert all(n > 0 for n in seen.values()), seen
