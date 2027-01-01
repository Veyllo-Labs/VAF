# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Every hook of the chat page names what it reads.

The rows of the conversation are one memo (`transcript` in web/app/page.tsx): a state its list
leaves out goes on showing its old value, and nothing else turns red. MEASURED: without
`regenArmed`, `regenNotice` and `statusMessage` the armed "ask again" button and the status line
no longer changed, with every test green. The web build runs no lint, so this test runs the real
rule, react-hooks/exhaustive-deps, from web/node_modules.

A hook behind an early return is the other half, and that one is asked of every file of the
interface: it runs on some renders only, and React throws the page away at the first change. The
Settings window did that when it opened.

MUTATION: take `regenArmed` out of the transcript's list, `status` out of the list of
`askSuggestion`, `authChecking` out of the socket effect's, or `expanded` out of the timeline's
reflow; put a `useRef` behind SettingsModal's `if (!isOpen) return null` - red. On GitHub the job `own-interface` runs this test; elsewhere it skips without
web/node_modules.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[1] / "web"

# What the page and the chat's own parts are made of.
FILES = ("app/page.tsx", "components/TurnActionsTimeline.tsx", "components/chat/ComposerField.tsx",
         "components/chat/ChatImage.tsx", "components/chat/ChatMarkdown.tsx", "hooks/useLatestCallback.ts",
         "components/Markdown.tsx")

_ADD = "Either include {} or remove the dependency array."
# Hooks that leave something out: what the rule says of each, whole, only the line numbers taken
# out. All of them are older than this test; a new one is not added here but given its dependency.
KNOWN = {
    "app/page.tsx": [
        "React Hook useCallback has missing dependencies: 'addImagesAsAttachments', 'setDocumentViewerState', "
        "and 'tMain'. " + _ADD.format("them"),
        "React Hook useCallback has missing dependencies: 'closeSubAgentWindow' and 'openSubAgentWindow'. "
        + _ADD.format("them"),
        "React Hook useEffect has a missing dependency: 'durationKey'. " + _ADD.format("it")
        + " If 'setDurationSec' needs the current value of 'durationKey', you can also switch to useReducer "
        "instead of useState and read 'durationKey' in the reducer.",
        "React Hook useEffect has a missing dependency: 'preserveChatScroll'. " + _ADD.format("it"),
        "React Hook useEffect has missing dependencies: '_chatGrew', 'scrollChatToMessage', and 'setChatScroll'. "
        + _ADD.format("them"),
        # The socket's own effect: reconnecting on any of these would drop the connection.
        "React Hook useEffect has missing dependencies: 'IDLE_SUB_AGENT_STATE', 'appendWorkflowLine', "
        "'clearChatWait', 'clearDocPreviewWait', 'clearWorkflow', 'fireAgentReaction', 'forgetSocketAnswers', "
        "'holdLiveHistory', 'loadWorkflow', 'openSubAgentWindow', 'refreshWorkspace', 'requestHistory', "
        "'sendLatest', 'setDocumentEditorStateForSession', 'setDocumentViewerState', "
        "'setDocumentViewerStateForSession', 'tMain', 'tRefusal', and 'updateStepStatus'. " + _ADD.format("them"),
        "The 'handleSessionSwitch' function makes the dependencies of useCallback Hook (at line N) change on "
        "every render. To fix this, wrap the definition of 'handleSessionSwitch' in its own useCallback() Hook.",
    ],
}

_SCRIPT = r"""
const path = require('path'), fs = require('fs'), {createRequire} = require('module');
const [W, files, only] = [process.argv[1], JSON.parse(process.argv[2]), process.argv[3]];
const req = createRequire(path.join(W, 'package.json'));
const next = createRequire(req.resolve('eslint-config-next'));
const parser = createRequire(next.resolve('typescript-eslint'))('@typescript-eslint/parser');
const {Linter} = req('eslint');
const linter = new Linter({configType: 'flat'});
const config = {files: ['**/*.ts', '**/*.tsx'],
  languageOptions: {parser, parserOptions: {ecmaFeatures: {jsx: true}}},
  linterOptions: {reportUnusedDisableDirectives: 'off'},
  plugins: {'react-hooks': next('eslint-plugin-react-hooks'), '@next/next': {rules: {'no-img-element': {create: () => ({})}}}},
  rules: only ? {[only]: 'warn'} : {'react-hooks/exhaustive-deps': 'warn', 'react-hooks/rules-of-hooks': 'warn'}};
const out = {};
for (const file of files) out[file] = linter.verify(fs.readFileSync(path.join(W, file), 'utf8'), config, {filename: file})
  .map((m) => [m.line, m.message, !!m.fatal]);
process.stdout.write(JSON.stringify(out));
"""


def _lint(files, *only):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    for pkg in ("eslint", "eslint-config-next", "typescript"):
        if not (WEB / "node_modules" / pkg).is_dir():
            pytest.skip(f"web/node_modules/{pkg} is not installed")
    out = subprocess.run(["node", "-e", _SCRIPT, str(WEB), json.dumps(files), *only], capture_output=True, text=True,
                         encoding="utf-8", timeout=300)
    assert out.returncode == 0, out.stderr
    found = json.loads(out.stdout)
    assert set(found) == set(files)
    unread = {file: messages for file, messages in found.items() if any(m[2] for m in messages)}
    assert not unread, f"could not be read: {unread}"
    return found


def test_every_hook_names_what_it_reads():
    for file, messages in _lint(FILES).items():
        said = [(line, re.sub(r"\(at line \d+\)", "(at line N)", text)) for line, text, _ in messages]
        new = [f"{file}:{line}: {text}" for line, text in said if text not in KNOWN.get(file, [])]
        assert not new, "a hook does not name what it reads:\n" + "\n".join(new)
        assert sorted(text for _, text in said) == sorted(KNOWN.get(file, [])), \
            "a known gap is closed: take it out of KNOWN"


def test_no_hook_runs_on_some_renders_only():
    files = sorted(p.relative_to(WEB).as_posix() for part in ("app", "components", "hooks", "lib")
                   for p in (WEB / part).rglob("*.ts*") if p.suffix in (".ts", ".tsx"))
    assert {"app/page.tsx", "components/SettingsModal.tsx"} < set(files) and len(files) > 150
    found = _lint(files, "react-hooks/rules-of-hooks")
    wrong = [f"{file}:{line}: {text}" for file, messages in found.items() for line, text, _ in messages]
    assert not wrong, "a hook that does not run on every render:\n" + "\n".join(wrong)
