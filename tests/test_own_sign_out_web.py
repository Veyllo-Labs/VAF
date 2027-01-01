# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Signing out yourself is not "your session ended" (web/lib/ownSignOut.ts).

The server closes the sockets of a session it ends, and every open tab then leaves for the sign-in
page by itself. The real TypeScript runs in node; what calls it is checked in the sources.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_TS = ROOT / "web" / "node_modules" / "typescript"


def _run(story):
    """The values of `say(...)` in `story`, a script with the module as `m`, a clock `at(ms)` and a
    storage that can be broken."""
    if shutil.which("node") is None or not _TS.is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")
    script = (
        "const ts = require(process.argv[1]);"
        "const src = require('fs').readFileSync(process.argv[2], 'utf8');"
        "const js = ts.transpileModule(src, {compilerOptions: {module: ts.ModuleKind.CommonJS,"
        " target: ts.ScriptTarget.ES2019}}).outputText;"
        "let now = 1700000000000, broken = false; const kept = {}, out = [];"
        "const at = (ms) => { now = 1700000000000 + ms; };"
        "const may = (v) => { if (broken) throw new Error('storage is off'); return v; };"
        "global.localStorage = {getItem: (k) => may(k in kept ? kept[k] : null),"
        " setItem: (k, v) => { may(0); kept[k] = String(v); }, removeItem: (k) => { may(0); delete kept[k]; }};"
        "Date.now = () => now;"
        "const say = (v) => out.push(v);"
        "const module_ = {exports: {}}; new Function('module', 'exports', js)(module_, module_.exports);"
        "const m = module_.exports;" + story +
        "process.stdout.write(JSON.stringify(out));")
    done = subprocess.run(["node", "-e", script, str(_TS), str(ROOT / "web" / "lib" / "ownSignOut.ts")],
                          capture_output=True, text=True, check=True, timeout=60)
    return json.loads(done.stdout)


PLAIN, ENDED = "/login", "/login?reason=ended"


def test_an_own_sign_out_counts_for_a_minute():
    """MUTATION: always say that the session ended - red."""
    assert _run("say(m.signInAddress()); m.markOwnSignOut(); say(m.signInAddress());"
                "at(59000); say(m.signInAddress()); at(61000); say(m.signInAddress());"
                "at(-5000); say(m.signInAddress());") == [ENDED, PLAIN, PLAIN, ENDED, ENDED]


def test_a_sign_in_or_a_failed_sign_out_takes_it_back():
    assert _run("m.markOwnSignOut(); m.clearOwnSignOut(); say(m.signInAddress());") == [ENDED]


def test_a_browser_that_keeps_nothing_shows_the_notice():
    """Storage can be off or full; it stops nobody from leaving. MUTATION: let it throw - red."""
    assert _run("broken = true; m.markOwnSignOut(); m.clearOwnSignOut(); say(m.signInAddress());"
                "broken = false; kept.vaf_own_sign_out = 'nonsense'; say(m.signInAddress());") == [ENDED, ENDED]


def test_who_marks_and_who_clears():
    """Before the request, because a tab can lose its socket before the answer; taken back when it
    fails and when somebody signs in. MUTATIONS: mark after the answer; drop a clearing - red."""
    settings = (ROOT / "web/components/SettingsModal.tsx").read_text(encoding="utf-8")
    leave = settings[settings.index("const handleLogoutYes"):]
    leave = leave[:leave.index("}, [apiBase, onLogout]);")]
    assert leave.index("markOwnSignOut();") < leave.index("/api/auth/logout")
    assert "if (!res.ok) clearOwnSignOut();" in leave
    assert re.search(r"\.catch\(\(\) => \{\s+clearOwnSignOut\(\);", leave)
    login = (ROOT / "web/app/login/page.tsx").read_text(encoding="utf-8")
    enter = login[login.index("const enter = ("):]
    assert "clearOwnSignOut();" in enter[:enter.index("window.location.replace")]
    factor = (ROOT / "web/components/settings/SecondFactorSection.tsx").read_text(encoding="utf-8")
    move = factor[factor.index("const replace = async"):]
    move = move[:move.index("window.location.replace")]
    assert move.index("markOwnSignOut();") < move.index("await post('/api/auth/second-factor/replace'")
    assert "if (!data) { setMoving(false); clearOwnSignOut(); stayNoLonger(); return; }" in move
