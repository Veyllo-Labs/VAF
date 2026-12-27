# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Every hook of the chat page names what it reads.

The rows of the conversation are one memo (`transcript` in web/app/page.tsx): a state its list
leaves out goes on showing its old value, and nothing else turns red. MEASURED: without
`regenArmed`, `regenNotice` and `statusMessage` the armed "ask again" button and the status line
no longer changed, with every test green. The web build runs no lint, so this test runs the real
rule, react-hooks/exhaustive-deps, from web/node_modules.

MUTATION: take `regenArmed` out of the transcript's list, `status` out of the list of
`askSuggestion`, or `expanded` out of the timeline's reflow - red.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[1] / "web"

# What the page and the chat's own parts are made of.
FILES = ("app/page.tsx", "components/TurnActionsTimeline.tsx", "components/chat/ComposerField.tsx",
         "components/chat/ChatImage.tsx", "components/chat/ChatMarkdown.tsx", "hooks/useLatestCallback.ts",
         "components/Markdown.tsx")

# Hooks that leave something out, each by what the rule says of it. All of them are older than
# this test; a new one is not added here but given its dependency.
KNOWN = {
    "app/page.tsx": [
        "useCallback has missing dependencies: 'addImagesAsAttachments', 'setDocumentViewerState', and 'tMain'",
        "useCallback has missing dependencies: 'closeSubAgentWindow' and 'openSubAgentWindow'",
        "useEffect has a missing dependency: 'durationKey'",
        "useEffect has a missing dependency: 'preserveChatScroll'",
        "useEffect has missing dependencies: '_chatGrew', 'scrollChatToMessage', and 'setChatScroll'",
        # The socket's own effect: reconnecting on any of these would drop the connection.
        "useEffect has missing dependencies: 'IDLE_SUB_AGENT_STATE', ...",
        "'handleSessionSwitch' function makes the dependencies of useCallback change on every render",
    ],
}

_SCRIPT = r"""
const path = require('path'), fs = require('fs'), {createRequire} = require('module');
const [W, files] = [process.argv[1], JSON.parse(process.argv[2])];
const req = createRequire(path.join(W, 'package.json'));
const next = createRequire(req.resolve('eslint-config-next'));
const parser = createRequire(next.resolve('typescript-eslint'))('@typescript-eslint/parser');
const {Linter} = req('eslint');
const linter = new Linter({configType: 'flat'});
const config = {files: ['**/*.ts', '**/*.tsx'],
  languageOptions: {parser, parserOptions: {ecmaFeatures: {jsx: true}}},
  linterOptions: {reportUnusedDisableDirectives: 'off'},
  plugins: {'react-hooks': next('eslint-plugin-react-hooks'), '@next/next': {rules: {'no-img-element': {create: () => ({})}}}},
  rules: {'react-hooks/exhaustive-deps': 'warn', 'react-hooks/rules-of-hooks': 'warn'}};
const out = {};
for (const file of files) out[file] = linter.verify(fs.readFileSync(path.join(W, file), 'utf8'), config, {filename: file})
  .map((m) => [m.line, m.message, !!m.fatal]);
process.stdout.write(JSON.stringify(out));
"""


def _short(message):
    """The rule's sentence without its advice, and without the line numbers in it."""
    text = message.removeprefix("React Hook ").removeprefix("The ").split(". Either ")[0].split(". To fix")[0]
    text = text.split(" Hook (at line")[0] + (" change on every render" if "on every render" in text else "")
    if "'IDLE_SUB_AGENT_STATE'" in text:
        text = text.split(", ")[0] + ", ..."
    return text


def test_every_hook_names_what_it_reads():
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    for pkg in ("eslint", "eslint-config-next", "typescript"):
        if not (WEB / "node_modules" / pkg).is_dir():
            pytest.skip(f"web/node_modules/{pkg} is not installed")
    out = subprocess.run(["node", "-e", _SCRIPT, str(WEB), json.dumps(FILES)], capture_output=True, text=True,
                         encoding="utf-8", timeout=300)
    assert out.returncode == 0, out.stderr
    found = json.loads(out.stdout)
    assert set(found) == set(FILES)
    for file, messages in found.items():
        assert not [m for m in messages if m[2]], f"{file} could not be read: {messages}"
        new = [f"{file}:{line}: {text}" for line, text, _ in messages if _short(text) not in KNOWN.get(file, [])]
        assert not new, "a hook does not name what it reads:\n" + "\n".join(new)
        assert sorted(_short(m[1]) for m in messages) == sorted(KNOWN.get(file, [])), \
            "a known gap is closed: take it out of KNOWN"
