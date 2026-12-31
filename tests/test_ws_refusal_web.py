# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A refusal over /ws, said in the interface language (web/lib/wsRefusal.ts).

The server puts a registered `code` beside every answer frame's English `error` text
(vaf/harness/ws_protocol.py). The page says the code's sentence from the `wsRefusal`
catalogue, with the server's text as the detail only for the codes whose text names the
particular reason; an unknown code or none shows the server's text as sent. The helper is the
web's REAL code, transpiled with the app's TypeScript and run in node (skipped without node);
the wiring in page.tsx is pinned at the source.
"""
import json
import os
import random
import re
from pathlib import Path

from test_live_view_web import _between, _run
from test_ws_protocol import _answer_codes_used

ROOT = Path(__file__).resolve().parents[1]
REFUSAL = ROOT / "web" / "lib" / "wsRefusal.ts"
PAGE = ROOT / "web" / "app" / "page.tsx"
SETTINGS = ROOT / "web" / "components" / "SettingsModal.tsx"
SKILLS = ROOT / "web" / "components" / "settings" / "SkillsEditor.tsx"
LOCALES = ("de", "en", "ja", "ko", "th", "tr", "zh")

CODES = ("access_denied", "admin_required", "invalid_command", "not_found", "conflict", "busy",
         "old_copy_left", "unavailable", "blocked", "failed")
DETAIL = {"invalid_command", "not_found", "conflict", "unavailable", "blocked", "failed"}

# A fake translator: every word is marked, so the test sees which key was asked.
_FAKE_T = ("const t = (key, v) => key === 'withDetail' ? `[${v.lead}|${v.detail}]` : `<${key}>`;")


def _texts(cases):
    """refusalText over `cases` ([code, text] pairs), in node, 1000 per process (the script
    travels on the command line)."""
    out = []
    for start in range(0, len(cases), 1000):
        chunk = cases[start:start + 1000]
        out += _run(REFUSAL, "cases.map(([c, x]) => m.refusalText(t, c, x))",
                    setup=_FAKE_T + f"const cases = {json.dumps(chunk)};")
    return out


def test_a_refusal_is_said_by_its_code():
    """Each of the ten codes gives its own sentence; the server's text is added exactly for
    the detail codes; an unknown code and no code show the server's text; an empty or missing
    text falls back to `failed`; the code token itself is never the answer.
    MUTATIONS: `admin_required` in DETAIL_CODES - red; return the text for a known code - red;
    return '' for an empty text - red."""
    cases = [[code, "why"] for code in CODES] + [[code, ""] for code in CODES]
    cases += [["room_rate", "slow down"], [None, "older server"], ["nope", ""], [None, None],
              [42, "a number"], ["busy", "   "], ["failed", None]]
    out = _texts(cases)
    for code, got in zip(CODES, out[:10]):
        want = f"[<{code}>|why]" if code in DETAIL else f"<{code}>"
        assert got == want, (code, got)
    for code, got in zip(CODES, out[10:20]):
        assert got == f"<{code}>", (code, got)
    assert out[20:] == ["slow down", "older server", "<failed>", "<failed>", "a number",
                        "<busy>", "<failed>"]


def test_the_two_code_lists_are_the_registry_codes():
    """`REFUSAL_CODES` and `DETAIL_CODES` hold the ten codes and the six detail codes, typed
    by the generated registry (a code that leaves it fails the build). MUTATION: add a code to
    DETAIL_CODES - red."""
    src = REFUSAL.read_text(encoding="utf-8")
    assert "import type { WsErrorCode } from '@/lib/wsProtocol';" in src
    lists = {}
    for name in ("REFUSAL_CODES", "DETAIL_CODES"):
        block = _between(src, f"export const {name}: readonly WsErrorCode[] = [", "];")
        lists[name] = re.findall(r"'([a-z_]+)'", block)
    assert tuple(lists["REFUSAL_CODES"]) == CODES
    assert set(lists["DETAIL_CODES"]) == DETAIL and len(lists["DETAIL_CODES"]) == len(DETAIL)


def test_every_catalogue_words_the_ten_codes():
    """The `wsRefusal` namespace holds exactly the ten codes and `withDetail` in all seven
    catalogues, `withDetail` with both placeholders; and every code the server puts on an
    answer frame (a literal, a conditional branch, a name's bindings, a return of
    `_answer_code`, read by tests/test_ws_protocol.py's own scan) is one of the ten.
    MUTATIONS: delete `wsRefusal.busy` from ko.json - red; make `_answer_code` return a
    registered code outside the ten (`room_rate`) for a new case - red."""
    for loc in LOCALES:
        words = json.loads((ROOT / "web" / "messages" / f"{loc}.json").read_text(encoding="utf-8"))["wsRefusal"]
        assert set(words) == set(CODES) | {"withDetail"}, loc
        assert all(isinstance(v, str) and v.strip() for v in words.values()), loc
        assert "{lead}" in words["withDetail"] and "{detail}" in words["withDetail"], loc
    used = _answer_codes_used()
    assert used, "the scan found no answer codes"
    assert used <= set(CODES), sorted(used - set(CODES))


# The ten frames whose error text a person reads, and the expression each passes on.
_WORDED = {
    "custom_tool_error": "setCustomToolBackendError(refusalText(tRefusal, data.code, data.error));",
    "mcp_server_error": "setMcpBackendError(refusalText(tRefusal, data.code, data.error));",
    "mcp_server_test_result": "error: data.error ? refusalText(tRefusal, data.code, data.error) : null,",
    "workflow_error": "setWorkflowBackendError(refusalText(tRefusal, data.code, data.error));",
    "skill_error": "setSkillBackendError(refusalText(tRefusal, data.code, data.error));",
    "trusted_source_updated": "setTrustedSourcesError(refusalText(tRefusal, data.code, data.error));",
    "model_download_done": "const downloadRefusal = data.success ? '' : refusalText(tRefusal, data.code, data.error);",
    "model_preview": "const previewError = data.error ? refusalText(tRefusal, data.code, data.error) : undefined;",
    "create_automation_result": "error: data.ok === true ? undefined : refusalText(tRefusal, data.code, data.error) });",
    "stt_error": "alert(tMain('sttRefused', { reason: refusalText(tRefusal, sttCode, data.error) }));",
}


def _branch(src, kind):
    start = f"else if (data.type === '{kind}') {{"
    return _between(src, start, "\n                else if (")


def test_the_page_words_every_refusal_it_shows():
    """The ten branches of page.tsx that show a server's error text pass it through
    `refusalText`, and none of the English fallbacks is left; speech input says what refused
    in front of the reason. MUTATION: restore `data.error || 'Unknown error'` in one branch -
    red; alert the reason without the speech lead - red."""
    src = PAGE.read_text(encoding="utf-8")
    assert "import { refusalText } from '@/lib/wsRefusal';" in src
    assert "const tRefusal = useTranslations('wsRefusal');" in src
    for kind, expr in _WORDED.items():
        assert expr in _branch(src, kind), kind
    update = _branch(src, "update_automation_result")
    assert "error: data.ok === true ? undefined : refusalText(tRefusal, data.code, data.error) });" in update
    assert "message: data.success ? tMain('modelDownloaded') : downloadRefusal" in _branch(src, "model_download_done")
    # Speech input keeps its context in front of the worded reason, in every language.
    for loc in LOCALES:
        main = json.loads((ROOT / "web" / "messages" / f"{loc}.json").read_text(encoding="utf-8"))["main"]
        lead = main.get("sttRefused", "")
        assert "{reason}" in lead and lead.replace("{reason}", "").strip(), (loc, lead)
    for literal in ("'Unknown error'", "'Download failed'", "'Model downloaded.'", "Voice Error:",
                    "setTrustedSourcesError(data.error"):
        assert literal not in src, literal


def test_the_skill_override_follows_the_blocked_code():
    """The security override is offered only for a `skill_error` coded `blocked`: the page
    keeps that as `skillScanBlocked` (set from the code through the registry type, reset on
    every skill success and on any other refusal), Settings passes it on, and the editor's
    override block is gated on it; a tick the hidden block can no longer show is cleared.
    MUTATION: gate the block on `backendError` alone - red; never reset on success - red; keep
    the tick when the block hides - red."""
    src = PAGE.read_text(encoding="utf-8")
    assert "const [skillScanBlocked, setSkillScanBlocked]       = useState(false);" in src
    error = _branch(src, "skill_error")
    assert "setSkillScanBlocked((data.code as WsErrorCode | undefined) === 'blocked');" in error
    done = _between(src, "else if (data.type === 'skill_created' || data.type === 'skill_updated' "
                         "|| data.type === 'skill_deleted') {", "\n                }")
    assert "setSkillScanBlocked(false);" in done
    assert "setSkillScanBlocked(false);" in _branch(src, "skill_permissions_updated")
    assert "skillScanBlocked={skillScanBlocked}" in src
    settings = SETTINGS.read_text(encoding="utf-8")
    assert "skillScanBlocked = false," in settings and "scanBlocked={skillScanBlocked}" in settings
    editor = SKILLS.read_text(encoding="utf-8")
    assert "scanBlocked = false," in editor
    gate = _between(editor, "{/* Security-scan override", "<label")
    assert "{backendError && scanBlocked && (" in gate
    # A tick the hidden checkbox can no longer show is cleared, so neither save path sends it.
    assert "useEffect(() => {\n    if (!scanBlocked) setOverride(false);\n  }, [scanBlocked]);" in editor


def test_refusal_text_fuzz():
    """Seeded fuzz of `refusalText` (500 draws; the larger run, VAF_REFUSAL_FUZZ_DRAWS, is made
    outside the suite).
    Oracle: never throws, never empty, never a bare registered token; contains t(code) for a
    registered code; contains the trimmed text exactly when the code is a detail code or not
    registered (and the text is not empty)."""
    rng = random.Random(679)
    pool = list(CODES) + ["room_rate", "bad_frame", "", "BUSY", "failed ", "x" * 40]
    alphabet = "ab cd\u00e9\u4e2d\u0e01!.:{}<>|"
    cases = []
    for _ in range(int(os.environ.get("VAF_REFUSAL_FUZZ_DRAWS", "500"))):
        roll = rng.random()
        code = rng.choice(pool) if roll < 0.8 else (None if roll < 0.9 else rng.randint(-5, 5))
        kind = rng.random()
        if kind < 0.6:
            text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 30)))
        elif kind < 0.7:
            text = rng.choice(CODES)
        elif kind < 0.8:
            text = None
        elif kind < 0.9:
            text = rng.randint(0, 9)
        else:
            text = " " * rng.randint(0, 3)
        cases.append([code, text])
    out = _texts(cases)
    mismatches = []
    for (code, text), got in zip(cases, out):
        detail = text.strip() if isinstance(text, str) else ""
        registered = isinstance(code, str) and code in CODES
        ok = isinstance(got, str) and got != ""
        if registered:
            ok = ok and f"<{code}>" in got and got != code
            shows = code in DETAIL and detail != ""
        else:
            shows = detail != ""
            ok = ok and (got == detail if shows else got == "<failed>")
        ok = ok and ((detail in got) if shows else (not detail or detail not in got or got == f"<{code}>"))
        if not ok:
            mismatches.append((code, text, got))
    assert mismatches == []
