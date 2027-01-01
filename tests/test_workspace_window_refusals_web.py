# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The workspace window says why something was refused (web/app/page.tsx).

The handlers are the page's REAL code: each one is cut out of page.tsx, transpiled with the
app's own TypeScript and run in node with a stubbed fetch and file reader; skipped without node.
What only the markup shows is pinned at the source.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "web" / "app" / "page.tsx"
REFUSAL = ROOT / "web" / "lib" / "apiRefusal.ts"
_TS = ROOT / "web" / "node_modules" / "typescript"

_HARNESS = r"""
const ts = require(process.argv[1]);
const compile = (src) => ts.transpileModule(src, {compilerOptions: {module: ts.ModuleKind.CommonJS,
  target: ts.ScriptTarget.ES2020}}).outputText;
const lib = {exports: {}};
new Function('module', 'exports', compile(require('fs').readFileSync(process.argv[2], 'utf8')))(lib, lib.exports);
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const calls = [], refreshes = [];
const state = {notice: ['old'], target: input.target || null, toast: null, busy: false};
const set = (key) => (v) => { state[key] = typeof v === 'function' ? v(state[key]) : v; };
class FileReader {
  readAsDataURL(f) { setTimeout(() => {
    if (f.unreadable) return this.onerror(new Error('gone'));
    this.result = 'data:x;base64,' + f.name; this.onload(); }, 0); }
}
const env = {
  apiRefusalText: lib.exports.refusalText,
  tMain: (key, v) => key + (v ? JSON.stringify(v) : ''),
  tWorkspace: (key) => key,
  getApiBase: () => '',
  FileReader,
  window: {prompt: () => 'New name'},
  setTimeout,
  fetch: async (url, init) => {
    calls.push({url, body: init.body ? JSON.parse(init.body) : null});
    const a = input.answers[calls.length - 1] || {status: 200, body: {ok: true}};
    if (input.leaves) { env.closeWorkspaceModal(); state.target = input.leaves; state.busy = true; }
    if (a.down) throw new Error('unreachable');
    return {ok: a.status < 400, status: a.status, json: async () => {
      if (a.body === undefined) throw new Error('no json'); return a.body; }};
  },
  viewedWorkspaceSidRef: {current: 'green123456'}, currentSessionId: 'green123456',
  workspaceSubpathRef: {current: 'sub'}, workspaceInfo: {path: '/w'},
  isWorkspaceModalOpenRef: {current: !input.closed},
  workspaceDeleteTarget: input.target || null, workspaceDeleteRun: {current: 0},
  ...Object.fromEntries(["setIsWorkspaceModalOpen", "setWorkspaceView", "setWorkspaceSearch",
    "setWorkspaceSearchHits", "setWorkspaceSearching", "setShowWorkspaceLegend", "setWorkspaceNavHist",
    "setWorkspaceMenu", "setWorkspaceNewFolder", "setWorkspaceDragOver"].map(n => [n, () => {}])),
  setAllWorkspaces: set('list'), setWorkspaceUnavailable: set('why'), setWorkspaceIndexUnavailable: set('whyIndex'), setWorkspaceInfo: set('info'), setWorkspaceNotice: set('notice'), setWorkspaceDeleteTarget: set('target'),
  setDownloadToast: set('toast'), setWorkspaceUploading: set('busy'), setWorkspaceDeleting: set('busy'),
  refreshWorkspace: async () => { refreshes.push('folder'); },
  refreshAllWorkspaces: async () => { refreshes.push('index'); },
};
for (const [name, src] of Object.entries(input.handlers)) {
  env[name] = new Function(...Object.keys(env), compile('const __f = ' + src + '; return __f;'
    .replace('return', '\nreturn')))(...Object.values(env));
}
env[input.run](...input.args).then(() => process.stdout.write(
  JSON.stringify({calls, refreshes, ...state}), () => process.exit(0)));
"""


def _page():
    return PAGE.read_text(encoding="utf-8")


def _handler(name):
    """The function a `const <name> = useCallback(<function>, [deps]);` of the page holds."""
    src = _page()
    start = src.index(f"const {name} = useCallback(") + len(f"const {name} = useCallback(")
    return re.match(r".*?(?=,\s*\[[^\]]*\]\);)", src[start:], re.S).group(0)


def _run(name, args=(), answers=(), target=None, closed=False, leaves=None):
    """`leaves`: while the request is out the window is closed, opened again, and the deletion of
    this other entry is started in it."""
    if shutil.which("node") is None or not _TS.is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")
    handlers = {n: _handler(n) for n in ("workspaceNoticeLines", "showWorkspaceRefusals",
                                       "closeWorkspaceModal", name)}
    res = subprocess.run(
        ["node", "-e", _HARNESS, str(_TS), str(REFUSAL)], capture_output=True, encoding="utf-8",
        input=json.dumps({"handlers": handlers, "run": name, "args": list(args),
                          "answers": list(answers), "target": target, "closed": closed,
                          "leaves": leaves}))
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def _refused(detail, status=409):
    return {"status": status, "body": {"detail": detail}}


_OK = {"status": 200, "body": {"ok": True}}


def _files(*names, size=5):
    return [{"name": n, "size": size} for n in names]


def test_a_refused_upload_names_the_file_and_the_reason_and_the_rest_still_goes_up():
    files = _files("a.txt", "b.txt", "c.txt", "d.txt", "e.txt")
    files[3]["unreadable"] = True
    out = _run("uploadWorkspaceFiles", [files],
               [_refused("This folder is a link."), {"down": True}, {"status": 500}, _OK])
    assert [c["body"]["filename"] for c in out["calls"]] == ["a.txt", "b.txt", "c.txt", "e.txt"]
    assert out["notice"] == ["a.txt: This folder is a link.", "b.txt: workspaceUploadFailed",
                             "c.txt: workspaceUploadFailed", "d.txt: workspaceUploadFailed"]
    assert out["refreshes"] == ["folder"] and out["busy"] is False


def test_an_upload_without_a_refusal_clears_the_old_notice():
    out = _run("uploadWorkspaceFiles", [_files("a.txt")], [_OK])
    assert out["notice"] == [] and out["toast"] is None


def test_a_file_too_large_and_the_files_after_the_tenth_are_named():
    big = _files("big.bin", size=25 * 1024 * 1024 + 1)
    out = _run("uploadWorkspaceFiles", [big + _files(*[f"{i}.txt" for i in range(10)])])
    assert len(out["calls"]) == 9
    assert out["notice"] == ['big.bin: workspaceUploadTooLarge{"limit":25}',
                             '9.txt: workspaceUploadTooMany{"limit":10}']


def test_a_refusal_after_the_window_was_closed_goes_to_the_toast():
    out = _run("uploadWorkspaceFiles", [_files(*"abcde")], [_refused(f"no {i}") for i in range(5)],
               closed=True)
    assert out["notice"] == []
    assert out["toast"] == {"show": True, "success": False,
                            "message": 'a: no 0 b: no 1 c: no 2 workspaceMoreFailed{"count":2}'}


@pytest.mark.parametrize("answer, reason", [
    (_refused("Could not set label", 500), "Could not set label"),
    ({"down": True}, "workspaceRenameFailed"),
    ({"status": 422, "body": {"detail": [{"msg": "x"}]}}, "workspaceRenameFailed"),
])
def test_a_refused_rename_shows_its_reason(answer, reason):
    out = _run("renameWorkspace", ["green123456", "Notes"], [answer])
    assert out["notice"] == [f"Notes: {reason}"] and out["refreshes"] == []


def test_a_rename_that_worked_refreshes_the_index():
    out = _run("renameWorkspace", ["green123456", "Notes"], [_OK])
    assert out["notice"] == [] and out["refreshes"] == ["index"]


@pytest.mark.parametrize("answer, why, listed", [
    (_refused("It cannot be opened now.", 503), "It cannot be opened now.", None),
    ({"status": 503}, "", None), ({"status": 500, "body": {"detail": "x"}}, None, None),
    ({"status": 200, "body": {"workspaces": [{"sessionId": "a"}]}}, "", [{"sessionId": "a"}])])
def test_a_list_that_cannot_be_made_now_says_why(answer, why, listed):
    """The one shown stays, and an answer ends it. MUTATIONS: only look at `res.ok`; keep the reason
    after an answer - red each."""
    out = _run("refreshAllWorkspaces", [], [answer])
    assert out.get("whyIndex") == why and "why" not in out and out["notice"] == ["old"] and out.get("list") == listed


@pytest.mark.parametrize("answer, why", [
    (_refused("It cannot be opened now.", 503), "It cannot be opened now."),
    ({"status": 200, "body": {"path": "/w", "subpath": "", "dirs": [], "files": []}}, "")])
def test_the_chats_own_folder_says_why_too(answer, why):
    """MUTATIONS: go on as for any other failure; keep the reason after an answer - red each."""
    out = _run("refreshWorkspace", ["green123456", ""], [answer])
    assert out.get("why") == why and "whyIndex" not in out and len(out["calls"]) == 1 and ("info" in out) is not bool(why)


def test_the_reason_stands_where_nothing_yet_would():
    src = _page()
    index = src[src.index("{workspaceView === 'index' && (\n                            <div className=\"vaf-scroll"):]
    assert index.index("{workspaceIndexUnavailable && (") < index.index("{visibleWorkspaces.map(")
    assert "{allWorkspaces.length === 0 && !workspaceIndexUnavailable && (" in index
    assert "{workspaceIndexUnavailable && allWorkspaces.length === 0 ? null : " in index
    assert "{workspaceView === 'folder' && workspaceUnavailable && (" in src


_ENTRY = {"name": "old.txt", "isDir": False, "error": "an earlier reason"}
_WHOLE = {"name": "Notes", "isDir": True, "kind": "workspace", "sessionId": "red654321"}


@pytest.mark.parametrize("target, url, body, refresh", [
    (_ENTRY, "/api/session/workspace/delete",
     {"sessionId": "green123456", "name": "old.txt", "subpath": "sub"}, "folder"),
    (_WHOLE, "/api/workspaces/delete", {"sessionId": "red654321"}, "index"),
])
@pytest.mark.parametrize("answer, reason", [
    (_refused("Invalid target", 400), "Invalid target"),
    ({"down": True}, "workspaceDeleteFailed"),
    (_OK, None),
    # Gone already is what was asked for.
    (_refused("Not found", 404), None),
    ({"status": 404}, None),
])
def test_a_refused_delete_keeps_the_dialog_open_with_the_reason(target, url, body, refresh,
                                                                answer, reason):
    out = _run("deleteWorkspaceEntry", [], [answer], target=target)
    assert out["calls"] == [{"url": url, "body": body}]
    assert out["target"] == ({**target, "error": reason} if reason else None)
    assert out["refreshes"] == [refresh] and out["busy"] is False


@pytest.mark.parametrize("answer, notice", [
    (_refused("Locked"), ["old.txt: Locked"]), (_OK, [])])
def test_a_late_answer_changes_no_dialog_opened_since(answer, notice):
    """The deletion waits, the window is closed and another workspace opened in it: its dialog
    stays as it is, and a retry in it never deletes a file of the same name there. MUTATIONS: set
    the target whatever became of the window - red; do not end the wait on closing - red."""
    other = {"name": "other.txt", "isDir": False}
    out = _run("deleteWorkspaceEntry", [], [answer], target=_ENTRY, leaves=other)
    assert out["target"] == other and out["busy"] is True
    assert out["notice"] == notice


def test_the_window_draws_the_strip_and_the_reason():
    src = _page()
    window = src[src.index("{workspaceWindowOnScreen && ("):
                 src.index("{isContextModalOpen && contextStats && (")]
    strip = window[window.index("{workspaceNotice.length > 0 && ("):]
    # Before the folder view's toolbar and outside its condition: both views show it.
    assert window.index("{workspaceNotice.length > 0 && (") < window.index("{workspaceView === 'folder' && workspaceInfo?.path && (")
    assert 'role="alert"' in strip[:200]
    assert "workspaceNoticeLines(workspaceNotice).map(" in strip[:900]
    dialog = window[window.index("{workspaceDeleteTarget.error && ("):]
    assert 'role="alert"' in dialog[:200]
    assert dialog.index("{workspaceDeleteTarget.error}") < dialog.index("onClick={deleteWorkspaceEntry}")


@pytest.mark.parametrize("start, end", [
    ("const navigateWorkspace = useCallback(", "}, [refreshWorkspace]);"),
    ("const workspaceGoBack = useCallback(", "}, [refreshWorkspace]);"),
    ("const openWorkspace = useCallback(", "}, [refreshWorkspace]);"),
    ("const closeWorkspaceModal = useCallback(", "}, []);"),
    ("if (workspaceNavHist.length === 0 && !workspaceInfo?.subpath) {", "refreshAllWorkspaces();"),
])
def test_moving_on_clears_the_strip(start, end):
    src = _page()
    at = src.index(start)
    assert "setWorkspaceNotice([]);" in src[at:src.index(end, at)]


def test_a_refused_new_folder_uses_the_same_helper():
    body = _handler("createWorkspaceFolder")
    assert "apiRefusalText(res.ok" in body and body.count("tMain('workspaceCreateFailed')") == 2
    assert "Could not create" not in body
