# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""An editor save never overwrites silently.

The measured gaps: no save route checked a revision, so the agent's edit of an open file -
or another tab's save - was overwritten by the next save with nothing said; the Excel,
PowerPoint and Word saves wrote back only what the editor shows, so formulas, numbers, rows
past 500, pictures and unsupported Word content were lost from the original; a Markdown file
was sniffed for HTML tags and rewritten when it merely contained a table; the native Word
editor took an EMPTY model when its load failed and kept Save enabled. Each test names the
mutation it catches. The workbook save no longer goes through HTML at all: the grid editor
saves cell edits (tests/test_xlsx_grid_save_route.py).
"""
import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from fastapi import HTTPException

from test_file_routes_account_jail import TENANT, _request, tree  # noqa: F401 - fixtures
from server_app import shared_app

ROOT = Path(__file__).resolve().parents[1]


def _rev(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _save(fn, body_cls, **body):
    return asyncio.run(fn(body_cls(**body), _request(TENANT, path="/api/file/save")))


def _conflict(fn, body_cls, **body):
    with pytest.raises(HTTPException) as refused:
        _save(fn, body_cls, **body)
    assert refused.value.status_code == 409
    return refused.value.detail


def test_the_file_route_names_the_revision(tree):
    from vaf.harness import web_server as ws
    own = tree["own"]
    response = asyncio.run(ws.get_file(_request(TENANT), str(own)))
    assert response.headers["X-VAF-Revision"] == _rev(own)


def test_a_file_changed_since_it_was_opened_is_not_overwritten(tree):
    """MUTATION: drop the comparison in write_if_revision."""
    from vaf.harness import web_server as ws
    own = tree["own"]
    opened = _rev(own)
    own.write_text("the agent's edit", encoding="utf-8")
    detail = _conflict(ws.save_file, ws.FileSaveRequest, path=str(own), content="mine",
                       base_revision=opened)
    assert detail["code"] == "conflict" and detail["current_revision"] == _rev(own)
    assert own.read_text(encoding="utf-8") == "the agent's edit"


def test_a_save_that_names_no_revision_does_not_overwrite_an_existing_file(tree):
    from vaf.harness import web_server as ws
    detail = _conflict(ws.save_file, ws.FileSaveRequest, path=str(tree["own"]), content="mine")
    assert detail["code"] == "conflict"
    assert tree["own"].read_text(encoding="utf-8") == "x"


def test_the_right_revision_saves_and_answers_the_new_one(tree):
    from vaf.harness import web_server as ws
    own = tree["own"]
    out = _save(ws.save_file, ws.FileSaveRequest, path=str(own), content="mine",
                base_revision=_rev(own))
    assert own.read_text(encoding="utf-8") == "mine" and out["revision"] == _rev(own)
    assert out["redirected"] is False


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_a_save_keeps_the_files_mode(tree):
    """A document is not a secret. MUTATION: write it with the stores' 0600 default."""
    from vaf.harness import web_server as ws
    own = tree["own"]
    os.chmod(own, 0o640)
    _save(ws.save_file, ws.FileSaveRequest, path=str(own), content="mine", base_revision=_rev(own))
    assert (own.stat().st_mode & 0o777) == 0o640


def test_markdown_is_written_verbatim_unless_the_editor_says_it_sends_html(tree):
    """MUTATION: sniff the content for tags again."""
    from vaf.harness import web_server as ws
    own = tree["own"]
    raw = "| a | b |\n|---|---|\n\n<table><tr><td>kept as written</td></tr></table>\n"
    _save(ws.save_file, ws.FileSaveRequest, path=str(own), content=raw, base_revision=_rev(own))
    assert own.read_text(encoding="utf-8") == raw
    _save(ws.save_file, ws.FileSaveRequest, path=str(own), content="<h1>Title</h1><p>Body</p>",
          base_revision=_rev(own), format="html")
    assert own.read_text(encoding="utf-8").startswith("# Title")


def _letter(tree, name="letter.docx") -> tuple:
    """A Word document with a footnote mark in its second paragraph: (path, model, revision)."""
    docx = pytest.importorskip("docx")
    from docx.oxml import OxmlElement

    from vaf.harness import web_server as ws
    path = tree["own"].with_name(name)
    doc = docx.Document()
    doc.add_paragraph("Dear Alice")
    doc.add_paragraph("with a note").add_run()._element.append(OxmlElement("w:footnoteReference"))
    doc.save(path)
    loaded = asyncio.run(ws.get_file_as_docx_model(_request(TENANT), str(path)))
    assert "X-VAF-Loss" not in loaded.headers
    return path, json.loads(loaded.body), loaded.headers["X-VAF-Revision"]


def _save_letter(path, model, base, **more):
    from vaf.harness import web_server as ws
    return _save(ws.save_file_as_docx_native, ws.FileSaveDocxNativeRequest, path=str(path),
                 document=json.loads(json.dumps(model)), base_revision=base, **more)


def _type(model, text, block=0):
    model["sections"][0]["blocks"][block]["runs"][0]["text"] = text


def _texts(path) -> list:
    import docx
    return [p.text for p in docx.Document(str(path)).paragraphs]


def test_an_edited_word_document_is_saved_in_place_with_all_it_holds(tree):
    path, model, base = _letter(tree)
    before = path.read_bytes()
    out = _save_letter(path, model, base)
    assert out["redirected"] is False and out["revision"] == base and path.read_bytes() == before
    _type(model, "Dear Bob")
    out = _save_letter(path, model, base)
    assert out == {"status": "ok", "path": str(path), "revision": _rev(path), "redirected": False}
    assert _texts(path) == ["Dear Bob", "with a note"]
    assert b"footnoteReference" in zipfile.ZipFile(path).read("word/document.xml")
    # The same open editor goes on from there: its source is still the file it opened.
    _type(model, "Dear Carol")
    assert _save_letter(path, model, out["revision"])["redirected"] is False
    assert _texts(path) == ["Dear Carol", "with a note"]


def test_a_deleted_note_goes_to_one_copy_and_an_undo_brings_it_back(tree):
    path, model, base = _letter(tree)
    before = path.read_bytes()
    note = model["sections"][0]["blocks"].pop(1)
    out = _save_letter(path, model, base)
    copy = path.with_name("letter (bearbeitet).docx")
    assert out == {"status": "ok", "path": str(copy), "revision": _rev(copy), "redirected": True,
                   "lost": ["content_left_out"]}
    assert path.read_bytes() == before and _texts(copy) == ["Dear Alice"]
    # The editor works on in the copy, and the original still holds what the copy has not.
    _type(model, "Dear Bob")
    out = _save_letter(copy, model, out["revision"])
    assert out["redirected"] is False and _texts(copy) == ["Dear Bob"]
    model["sections"][0]["blocks"].append(note)
    assert _save_letter(copy, model, out["revision"])["redirected"] is False
    assert _texts(copy) == ["Dear Bob", "with a note"] and path.read_bytes() == before
    assert b"footnoteReference" in zipfile.ZipFile(copy).read("word/document.xml")
    # The copy has a name of its own in the editor's request: the original is a third file's.
    detail = _conflict(_module().save_file_as_docx_native, _module().FileSaveDocxNativeRequest,
                       path=str(path), document={**model, "sections": []}, base_revision=base)
    assert detail["code"] == "copy_exists" and detail["lost"] == ["content_left_out"]
    assert detail["path"] == str(copy) and path.read_bytes() == before and "other_file" not in detail
    # Nothing was deleted in these: the answer says that they are not this file.
    for other in ({k: v for k, v in model.items() if k != "source"}, {**model, "path": str(path.with_name("b.docx"))}):
        detail = _conflict(_module().save_file_as_docx_native, _module().FileSaveDocxNativeRequest,
                           path=str(path), document=other, base_revision=base)
        assert detail["code"] == "copy_exists" and detail["other_file"] is True
        assert path.read_bytes() == before
    # A copy the person asked for is refused for its name alone.
    detail = _conflict(_module().save_file_as_docx_native, _module().FileSaveDocxNativeRequest,
                       path=str(path), document={**model, "sections": []}, base_revision=base, as_copy=True)
    assert detail["code"] == "copy_exists" and not {"lost", "other_file"} & set(detail)
    # Undone, the save goes into the file, though the copy is there.
    _type(model, "Dear Carol")
    assert _save_letter(path, model, base)["path"] == str(path)
    assert _texts(path) == ["Dear Carol", "with a note"]


def _module():
    from vaf.harness import web_server as ws
    return ws


def test_a_word_document_changed_meanwhile_is_kept_until_the_person_decides(tree):
    path, model, base = _letter(tree)
    _type(model, "Dear Bob")
    others = tree["own"].with_name("others.docx")
    _, theirs, _ = _letter(tree, "others.docx")
    path.write_bytes(others.read_bytes() + b"")
    import docx
    changed = docx.Document(str(path))
    changed.add_paragraph("theirs")
    changed.save(str(path))
    now = path.read_bytes()
    with pytest.raises(HTTPException) as refused:
        _save_letter(path, model, base)
    assert refused.value.status_code == 409 and path.read_bytes() == now
    kept = _save_letter(path, model, base, as_copy=True)
    assert kept["redirected"] is True and _texts(kept["path"]) == ["Dear Bob", "with a note"]
    assert path.read_bytes() == now
    over = _save_letter(path, model, refused.value.detail["current_revision"])
    assert over["path"] == str(path) and _texts(path) == ["Dear Bob", "with a note"]
    for saved in (path, kept["path"]):
        assert b"footnoteReference" in zipfile.ZipFile(saved).read("word/document.xml")


def test_a_model_without_the_opened_file_never_replaces_one(tree):
    """An interface that does not send ``source`` back can write a new document. One that is
    there goes to a copy, the copy of another included: what it holds beyond the model is not
    known. MUTATION: let it write over the copy - red."""
    path, model, base = _letter(tree)
    before = path.read_bytes()
    del model["source"], model["source_revision"]
    out = _save_letter(path, model, base)
    copy = path.with_name("letter (bearbeitet).docx")
    assert out["path"] == str(copy) and out["lost"] == ["content_left_out"]
    assert path.read_bytes() == before and _texts(copy) == ["Dear Alice", "with a note"]
    _type(model, "Dear Bob")
    held = copy.read_bytes()
    second = _save_letter(copy, model, out["revision"])
    assert second["redirected"] is True and _texts(second["path"]) == ["Dear Bob", "with a note"]
    assert copy.read_bytes() == held and path.read_bytes() == before
    new = path.with_name("new.docx")
    out = _save_letter(new, {"title": "new", "sections": model["sections"]}, None)
    assert out["path"] == str(new) and out["redirected"] is False and _texts(new)[0] == "Dear Bob"


def test_a_model_of_another_file_does_not_replace_this_one(tree):
    path, model, _ = _letter(tree)
    other, _, base = _letter(tree, "other.docx")
    before = other.read_bytes()
    for named in (str(path), "/etc/hostname", "", 7, None, "\0", "//host/share/x.docx"):
        out = _save_letter(other, {**model, "path": named}, base)
        copy = Path(out["path"])
        assert out["redirected"] is True and copy.name == "other (bearbeitet).docx", named
        assert other.read_bytes() == before
        copy.unlink()


@pytest.mark.parametrize("change, code", [
    ({"source": "AAAA"}, "invalid"), ({"source": "not base64!"}, "invalid"), ({"source": 7}, "invalid"),
    ({"source_revision": "0" * 64}, "invalid"), ({"source_revision": None}, "invalid"),
    ("garbage", "invalid"), ("model", "invalid"), ("huge", "too_large")])
def test_a_source_that_is_not_the_opened_file_is_refused(tree, monkeypatch, change, code):
    import base64

    from vaf.core import office_package
    path, model, base = _letter(tree)
    before = {p: p.read_bytes() for p in path.parent.iterdir()}
    if change == "huge":
        monkeypatch.setattr(office_package, "OFFICE_OPEN_MAX_BYTES", 1_000)
        # Refused by its length, before anything decodes it.
        monkeypatch.setattr(_module().base64, "b64decode", lambda *a, **k: pytest.fail("decoded"))
    elif change == "garbage":
        change = {"source": base64.b64encode(b"PK no package").decode(),
                  "source_revision": hashlib.sha256(b"PK no package").hexdigest()}
    elif change == "model":
        change = {"sections": [{"id": "section-0", "blocks": [7]}]}
    model.update(change if isinstance(change, dict) else {})
    with pytest.raises(HTTPException) as refused:
        _save_letter(path, model, base)
    assert (refused.value.status_code, refused.value.detail["code"]) == (422, code)
    assert {p: p.read_bytes() for p in path.parent.iterdir()} == before


def test_the_server_process_parses_nothing_of_the_opened_file(tree, monkeypatch):
    """MUTATION: call `_save_word_local` in `save_word` whatever `isolated` says."""
    import docx

    from vaf.core import office_convert
    path, model, base = _letter(tree)
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "auto")
    monkeypatch.setattr("vaf.core.workbook_pool.MIN_WORKER_MEMORY_MB", 16)
    monkeypatch.setattr("vaf.core.memory_admission.host_mem_available_mb", lambda: 64_000)
    for name in ("_open_word", "_save_word_local"):
        monkeypatch.setattr(office_convert, name, lambda *a: pytest.fail("opened here"))
    monkeypatch.setattr(docx, "Document", lambda *a: pytest.fail("opened here"))
    _type(model, "Dear Bob")
    assert _save_letter(path, model, base)["redirected"] is False
    # Nor is a new document written here: a small model can name a large one.
    monkeypatch.setattr("vaf.core.docx_export.render_native_docx", lambda *a: pytest.fail("written here"))
    new = path.with_name("new.docx")
    assert _save_letter(new, {"sections": model["sections"]}, None)["path"] == str(new)
    monkeypatch.undo()
    assert _texts(new) == ["Dear Bob", "with a note"]
    assert _texts(path) == ["Dear Bob", "with a note"]


@pytest.mark.parametrize("as_copy", [False, True])
def test_a_busy_reader_writes_nothing_not_even_a_copy(tree, monkeypatch, as_copy):
    from vaf import QueueBusy, ReaderUnavailable
    from vaf.core import office_convert
    path, model, base = _letter(tree)
    before = {p: p.read_bytes() for p in path.parent.iterdir()}
    for error, code in ((QueueBusy("document", "timeout"), "reader_busy"),
                        (ReaderUnavailable("no"), "reader_unavailable")):
        def fails(*args, **kwargs):
            raise error
        monkeypatch.setattr(office_convert, "save_word", fails)
        with pytest.raises(HTTPException) as refused:
            _save_letter(path, model, base, as_copy=as_copy)
        assert (refused.value.status_code, refused.value.detail["code"]) == (503, code)
    assert {p: p.read_bytes() for p in path.parent.iterdir()} == before


def test_the_dead_html_to_docx_route_is_gone():
    assert "/api/file/save-docx" not in shared_app().openapi()["paths"]


# ── the editors ──────────────────────────────────────────────────────────────

def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_a_failed_word_load_never_becomes_an_empty_document():
    """MUTATION: adopt createEmptyNativeDocx in the load's catch again, or enable Save."""
    src = _src("web/components/NativeDocxEditor.tsx")
    load = src[src.index("const loadModel = useCallback"):src.index("useEffect(() => {\n    if (documentModel || !filePath) return;")]
    assert "createEmptyNativeDocx" not in load and "setLoadFailed(true)" in load
    assert "disabled={isSaving || loadFailed || !documentModel}" in src
    # And it is SAID, with a retry, before the spinner that would otherwise spin forever.
    failed_view = src.index("if (loadFailed && !documentModel && !isLoading)")
    assert failed_view < src.index("if (isLoading || !documentModel)")
    assert "loadFailed onReload={() => void loadModel()}" in src[failed_view:failed_view + 1200]


def test_the_code_viewer_conflict_names_the_revision_on_disk_now():
    """A second change on disk under unsaved edits kept the first one's revision, so
    "Overwrite" was refused again. MUTATION: keep any existing conflict."""
    viewer = _src("web/components/CodeViewer.tsx")
    assert "prev.currentRevision === revision" in viewer


def test_the_code_viewer_forgets_the_previous_files_revision():
    """A file handed in directly, after a server file: the save named the server file's
    revision and its conflict banner stayed. MUTATION: drop the reset on open."""
    viewer = _src("web/components/CodeViewer.tsx")
    opened = viewer[viewer.index("// Initial load + live polling"):viewer.index("if (initialContent !== undefined) {")]
    assert "revisionRef.current = null;" in opened and "setConflict(null);" in opened


def _open_in_editor(src: str) -> str:
    """The one updater `document_ready` and the workbook's Edit button open a file through."""
    body = src[src.index("function openInEditor("):]
    return body[:body.index("\n}\n")]


def test_an_agent_rewrite_keeps_a_dirty_draft():
    """MUTATION: reset the editor state on document_ready whatever it holds."""
    src = _src("web/app/page.tsx")
    ready = src[src.index("data.type === 'document_ready'"):src.index("data.type === 'editor_apply_edit'")]
    assert "openInEditor(prev, fp, data.title || fp.split(/[\\\\/]/).pop() || fp, 'agent')" in ready
    opener = _open_in_editor(src)
    assert "if (prev.filePath === fp && prev.dirty && (prev.isOpen || by === 'user')) {" in opener
    assert "return by === 'agent' ? { ...prev, externalChange: true } : { ...prev, isOpen: true };" in opener


def test_another_file_from_the_agent_waits_while_the_draft_is_unsaved():
    """The agent opening another file replaced a dirty draft without a word. It is offered in
    the editor's banner now, and the draft stays until the person says so.
    MUTATION: replace the state for another path whatever it holds."""
    src = _src("web/app/page.tsx")
    opener = _open_in_editor(src)
    assert "prev.isOpen && prev.dirty && prev.filePath && prev.filePath !== fp" in opener
    assert "pendingFile: { path: fp" in opener
    banner = _src("web/components/EditorFileBanner.tsx")
    assert "} else if (pendingFile) {" in banner and "t('openPending')" in banner
    for editor in ("web/components/DocumentEditor.tsx", "web/components/NativeDocxEditor.tsx"):
        assert "pendingFile={pendingFile}" in _src(editor), editor


def test_opening_the_same_file_again_loads_it_afresh():
    """The editor's key changes with the path or the nonce; the same path kept the old
    editor and its draft while the state said clean. MUTATION: leave the nonce as it was."""
    src = _src("web/app/page.tsx")
    opener = src[src.index("onOpenFile={(path) => setDocumentEditorState("):]
    opener = opener[:opener.index("}))}")]
    assert "loadNonce: prev.filePath === path ? (prev.loadNonce ?? 0) + 1 : 0" in opener


def test_every_editor_save_names_its_revision():
    for rel in ("web/components/DocumentEditor.tsx", "web/components/NativeDocxEditor.tsx",
                "web/components/CodeViewer.tsx"):
        src = _src(rel)
        assert "saveEditorFile(" in src and "base_revision:" in src, rel


def test_the_code_viewer_follows_a_save_into_the_copy():
    """After "keep mine as a copy" the viewer showed the original and called the edits saved:
    the next save went against the original's revision. MUTATION: drop the retarget."""
    viewer = _src("web/components/CodeViewer.tsx")
    redirect = viewer[viewer.index("if (outcome.redirected) {"):viewer.index("revisionRef.current = outcome.revision;")]
    assert "onRetarget(outcome.path)" in redirect and "setIsDirty(false)" not in redirect
    assert "onRetarget={(path) => setCodeViewerState(" in _src("web/app/page.tsx")


def test_the_document_editor_stays_unsaved_when_it_cannot_follow_the_copy():
    """A host without onRetarget: the edits are in the copy, so the draft must not read as
    saved against the original. MUTATION: mark the draft clean before the redirect check."""
    src = _src("web/components/DocumentEditor.tsx")
    save = src[src.index("setConflict(null);\n            const info: EditorFileInfo"):]
    stay = save[:save.index("savedContentRef.current = content;")]
    assert "outcome.redirected && outcome.path && !onRetarget" in stay and "return;" in stay
    assert "dirtyRef.current = false" not in stay


def test_the_word_editor_stays_unsaved_when_it_cannot_follow_the_copy():
    """The same rule in NativeDocxEditor. MUTATION: mark the model saved before the redirect
    check."""
    src = _src("web/components/NativeDocxEditor.tsx")
    save = src[src.index("const saveDocument = async"):]
    stay = save[:save.index("savedModelRef.current = documentModel;")]
    assert "outcome.redirected && outcome.path && !onRetarget" in stay and "return;" in stay
    assert "dirtyRef.current = false" not in stay


def test_each_revoke_button_names_what_it_revokes():
    """A screen reader heard "Revoke" on every row. MUTATION: label the button with the
    bare word again."""
    import json
    src = _src("web/components/settings/StandingGrantsSection.tsx")
    assert "aria-label={t('revokeItem', { name })}" in src
    assert "revoke({ tools: [name] }), name)" in src and "revoke({ dirs: [dir] }), dir)" in src
    for lang in ("en", "de", "ja", "ko", "th", "tr", "zh"):
        grants = json.loads(_src(f"web/messages/{lang}.json"))["grants"]
        assert "{name}" in grants["revokeItem"], lang


def _loop_stays_free(coro_factory):
    """Run the route while a ticker counts on the same loop: a route that blocks the loop for
    half a second lets it count nothing meanwhile."""
    async def go():
        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.05)
                ticks += 1

        t = asyncio.create_task(ticker())
        try:
            await coro_factory()
        except Exception:
            pass
        t.cancel()
        return ticks

    return asyncio.run(go())


def test_opening_and_saving_an_office_file_leave_the_event_loop_free(tree, monkeypatch):
    """The conversion and the loss report wait for the reader on every open and save; on the
    event loop that wait held every other request. MUTATION: call them directly in the
    routes."""
    import time

    from vaf.core import office_convert
    from vaf.harness import web_server as ws
    monkeypatch.setattr(office_convert, "convert",
                        lambda *a, **k: time.sleep(0.5) or office_convert.Converted(b"{}"))
    revision = hashlib.sha256(b"x").hexdigest()
    deck = tree["own"].with_name("slow.pptx")
    deck.write_bytes(b"not really a deck")
    letter = tree["own"].with_name("slow.docx")
    letter.write_bytes(b"not really a letter")
    assert _loop_stays_free(lambda: ws.get_file_as_html(_request(TENANT), str(deck))) >= 4
    assert _loop_stays_free(lambda: ws.get_file_as_docx_model(_request(TENANT), str(letter))) >= 4

    # The two saves with their real `_save_editor_file`: only the wait for the reader is slow.
    # Its answer, a busy reader, comes out as the route's 503 with nothing written.
    from vaf import QueueBusy

    def busy(*args, **kwargs):
        time.sleep(0.5)
        raise QueueBusy("document", "timeout")
    monkeypatch.setattr(office_convert, "convert", busy)
    monkeypatch.setattr(office_convert, "save_word", busy)
    before = {p: p.read_bytes() for p in letter.parent.iterdir()}
    for route, body in (
            (ws.save_file_as_docx_native, ws.FileSaveDocxNativeRequest(
                path=str(letter), document={"source": "eA==", "source_revision": revision},
                base_revision=_rev(letter))),
            (ws.save_file_as_pptx, ws.FileSaveRequest(
                path=str(deck), content="<h2>x</h2>", base_revision=_rev(deck)))):
        refused = []

        async def saving():
            try:
                await route(body, _request(TENANT, path="/api/file/save"))
            except HTTPException as e:
                refused.append((e.status_code, e.detail["code"]))
        assert _loop_stays_free(saving) >= 4, route.__name__
        assert refused == [(503, "reader_busy")]
    assert {p: p.read_bytes() for p in letter.parent.iterdir()} == before

    monkeypatch.setattr(ws, "_render_pptx", lambda html: time.sleep(0.5) or b"x")
    monkeypatch.setattr(ws, "_save_editor_file", lambda *a, **k: {"status": "ok"})
    request = ws.FileSaveRequest(path=str(deck), content="<h2>x</h2>", base_revision=None)
    assert _loop_stays_free(lambda: ws.save_file_as_pptx(
        request, _request(TENANT, path="/api/file/save"))) >= 4
    # The grid editor's save of a workbook: tests/test_xlsx_grid_save_route.py.


def test_the_grants_list_shows_only_the_accounts_it_came_from():
    """On the render where an admin switches accounts, the previous list was still drawn with
    revoke buttons that post to the new account. MUTATION: render the loaded list whatever
    endpoint it came from."""
    src = _src("web/components/settings/StandingGrantsSection.tsx")
    assert "const data = loaded && loaded.endpoint === endpoint ? loaded.grants : null;" in src
    assert "setLoaded(next ? { endpoint: requested, grants: next } : null);" in src


def test_a_save_without_a_revision_reads_as_none():
    """MUTATION: turn a missing revision into an empty string."""
    src = _src("web/lib/editorFile.ts")
    assert "revision: payload.revision ? String(payload.revision) : null," in src
    assert "revision: string | null; redirected: boolean" in src


def test_the_turkish_revoke_label_needs_no_case_ending():
    import json
    assert json.loads(_src("web/messages/tr.json"))["grants"]["revokeItem"] == "Geri al: {name}"


@pytest.mark.parametrize("rel, sent, now, mark", [
    ("web/components/DocumentEditor.tsx", "savedContentRef.current = content;",
     "contentRef.current !== content", "onDirtyChange?.(stillDirty);"),
    ("web/components/NativeDocxEditor.tsx", "savedModelRef.current = documentModel;",
     "modelRef.current !== documentModel", "onDirtyChange?.(stillDirty);"),
    ("web/components/CodeViewer.tsx", "revisionRef.current = outcome.revision;",
     "contentRef.current !== content", "setIsDirty(stillDirty);"),
])
def test_what_was_typed_while_a_save_was_out_stays_unsaved(rel, sent, now, mark):
    """A save carries the draft as it was when Save was pressed; the person may type on while
    the request is out. The editor marked the whole draft clean, so an agent rewrite of the
    file then reloaded it and the words typed meanwhile were gone. MUTATION: mark the draft
    clean after a save whatever it holds now."""
    src = _src(rel)
    after = src[src.index(sent):]
    after = after[:after.index("setSaveMessage") if "setSaveMessage" in after else 600]
    assert f"const stillDirty = {now};" in after and mark in after
    assert "onDirtyChange?.(false)" not in after and "setIsDirty(false)" not in after


def _function(src: str, head: str) -> str:
    """The body of the arrow function that starts at ``head``, up to the next one."""
    start = src.index(head)
    nxt = src.find("\n    const ", start + len(head))
    return src[start:nxt if nxt != -1 else len(src)]


def test_a_failed_save_keeps_the_draft_on_screen():
    """A save that fails (the reader busy, the server down) said "your changes are still
    here", but it set the LOAD error: that view replaces the editor, and its only button,
    "Try again", reloaded the file from disk over the draft. A save failure is a notice above
    the still-mounted editor with a retry that saves again; the load-error retry returns to a
    dirty draft instead of reloading over it. MUTATION: set the load error from the save -
    red; let the load-error "Try again" call loadDocument directly - red."""
    src = _src("web/components/DocumentEditor.tsx")
    save = _function(src, "const saveDocument = async")
    assert "setSaveError(" in save and "setError(" not in save
    assert "saveError={saveError}" in src and "onRetrySave={() => void saveDocument()}" in src
    assert "onClick={loadDocument}" not in src
    assert src.count("onClick={retryAfterError}") == 1
    retry = _function(src, "const retryAfterError = () =>")
    # The exact guard: with unsaved changes, back to the draft and nothing reloaded.
    assert ("if (dirtyRef.current) {\n            setError(null);\n            return;\n        }\n"
            "        void loadDocument();") in retry
    # And the button says so instead of "Try again".
    assert src.count("{dirtyRef.current ? tf('backToDraft') : tf('tryAgain')}") == 1
    assert src.count("{tf('notReloaded')}") == 1
    banner = _src("web/components/EditorFileBanner.tsx")
    head = "} else if (saveError) {"
    branch = banner[banner.index(head) + len(head):]
    branch = branch[:branch.index("} else if")]
    assert "t('saveFailedTitle')" in branch and "onClick: onRetrySave" in branch


def _route(src: str, decorator: str) -> str:
    start = src.index(decorator)
    end = src.find("\n@router.", start + len(decorator))
    return src[start:end if end > 0 else len(src)]


def test_a_load_shows_the_readers_sentence_as_it_comes():
    """A busy reader or one that cannot start is a 503. The routes the document editors load
    from send its sentence alone, a string like every other `detail` there, which the editors
    show as it is, so a load has no wording for it. A plain file is read without the reader. A
    status alone never decides the words: a missing extra is a 503 with its own sentence.
    MUTATION: send the object on /api/file/as-html - red; keep a load branch for the reader in
    the editor - red."""
    server = _src("vaf/harness/web_server.py")
    for decorator in ('@router.get("/api/file")', '@router.post("/api/file/save")'):
        assert "_reader_unavailable" not in _route(server, decorator), decorator
    for decorator in ('@router.get("/api/file/as-html")', '@router.get("/api/file/docx-model")'):
        assert '_reader_unavailable_detail(e)["message"]' in _route(server, decorator), decorator
    editor = _src("web/components/DocumentEditor.tsx")
    lib = _src("web/lib/editorFile.ts")
    assert "status === 503" not in editor and "status === 503" not in lib
    assert "reader_busy" not in editor and "reader_unavailable" not in editor
    assert "readerFailure" not in lib and "readerFailure" not in editor
    grid = _src("web/lib/workbookEdit.ts")
    assert "case 'reader_busy': return { ns: 'editorFile', key: 'readerBusySave' };" in grid


@pytest.mark.parametrize("rel", ["web/components/DocumentEditor.tsx",
                                 "web/components/NativeDocxEditor.tsx"])
def test_a_save_the_reader_refused_is_worded_by_its_code(rel):
    """In the person's language, from the catalogue: the changes are still here, and what to
    do. The table of codes is the grid editor's (`saveFailureKey`), whose other sentences speak
    of a workbook and are not taken; anything else keeps the server's own. The notice above the
    editor carries it, with Save again. MUTATIONS: show `outcome.error` for every code - red;
    leave the notice without the words or without its retry - red; put a failed save into the
    load error - red."""
    src = _src(rel)
    save = src[src.index("const saveDocument = async"):]
    save = save[:save.index("setIsSaving(false)")]
    assert "const failure = saveFailureKey(outcome.refusal?.code, outcome.status);" in save
    words = save[save.index("const failure = "):]
    assert "throw new Error(failure?.ns === 'editorFile' ? tf(failure.key)" in words
    assert "setSaveError(null);" in save and "setSaveError(e instanceof Error" in save
    assert "setError(" not in save.replace("setError(null);", "")
    assert "const tf = useTranslations('editorFile');" in src
    banner = src[src.rindex("<EditorFileBanner"):] if "Native" in rel else src[src.index(
        "<EditorFileBanner"):]
    banner = banner[:banner.index("/>")]
    assert "saveError={saveError}" in banner
    # Not for a document that the same save would refuse again.
    unless = "saveError === unreadable ? undefined : " if "Native" in rel else ""
    assert f"onRetrySave={{{unless}() => void saveDocument()}}" in banner
    # A load that succeeds clears it.
    load = src[src.index("const loadModel = " if "Native" in rel else "const loadDocument = "):]
    load = load[:load.index("finally")]
    assert "setSaveError(null);" in load
    # No second table of the codes.
    assert "reader_busy" not in src and "readerBusySave" not in src
    for lang in ("en", "de", "ja", "ko", "th", "tr", "zh"):
        import json
        words = json.loads(_src(f"web/messages/{lang}.json"))["editorFile"]
        assert words["readerBusySave"] and words["readerUnavailableSave"], lang


def test_the_save_notice_gives_way_to_the_file_state_notices():
    """A failed save must not hide "the file changed on disk" or "the agent opened another
    file", whose answers (Keep mine, Discard and open) the person may need while the reader
    stays down; and a load that succeeds clears an earlier save's failure. MUTATION: put the
    save notice first again - red; keep it after a successful load - red."""
    banner = _src("web/components/EditorFileBanner.tsx")
    assert banner.index("} else if (pendingFile) {") < banner.index("} else if (saveError) {")
    assert banner.index("} else if (externalChange) {") < banner.index("} else if (saveError) {")
    load = _function(_src("web/components/DocumentEditor.tsx"), "const loadDocument = async")
    assert load.index("setSaveError(null);") > load.index("setContent(text);")


def test_a_save_refused_for_the_copy_says_what_would_have_been_lost():
    """Nothing was saved, and the way back is to undo the deletion and save again. A draft that was
    not opened from the file has no such way back, so it is not told of one. Opening the copy
    discards the draft, which every such notice says, so it is never the loud button. MUTATIONS:
    the plain text for a loss, the loud button, a language without the words, the answer's
    reasons dropped on the way - red."""
    banner = _src("web/components/EditorFileBanner.tsx")
    branch = banner[banner.index("conflict?.code === 'copy_exists'"):banner.index("} else if (conflict) {")]
    assert "title = lost || conflict.otherFile ? t('saveFailedTitle')" in branch and "primary" not in branch
    assert (branch.index("body = conflict.otherFile ? t('copyExistsOtherBody', { file, copy })")
            < branch.index("lost ? t('copyExistsLostBody', { file, reasons: named(conflict.lost), copy })"))
    assert "if (conflict.otherFile && onReload) actions.push({ label: t('reload')" in branch
    assert "onOpenCopy(copy), primary: !unsaved }" in banner  # the notice about a deck
    assert "unsaved={dirtyRef.current}" in _src("web/components/DocumentEditor.tsx")
    lib = _src("web/lib/editorFile.ts")
    assert "lost: Array.isArray(d.lost) ? d.lost.map(String) : []," in lib
    assert "otherFile: d.other_file === true," in lib
    for lang in ("en", "de", "ja", "ko", "th", "tr", "zh"):
        words = json.loads(_src(f"web/messages/{lang}.json"))["editorFile"]
        assert all("{%s}" % name in words["copyExistsLostBody"] for name in ("file", "reasons", "copy")), lang
        assert words["copyExistsBody"].count("{copy}") == 1, lang
        assert all("{%s}" % name in words["copyExistsOtherBody"] for name in ("file", "copy")), lang
        assert "{reasons}" not in words["copyExistsOtherBody"], lang
    said = json.loads(_src("web/messages/en.json"))["editorFile"]
    assert all("discards your unsaved changes" in said[key] for key in ("copyExistsBody", "copyExistsLostBody", "copyExistsOtherBody"))
    assert "Undo" in said["copyExistsLostBody"] and "Undo" not in said["copyExistsOtherBody"]


def test_a_document_the_save_refuses_is_worded_for_a_document():
    """MUTATION: show the server's English sentence - red."""
    src = _src("web/components/NativeDocxEditor.tsx")
    table = re.search(r"const REFUSED_SAVE: Record<string, string> = \{(.*?)\};", src, re.S)[1]
    keys = dict(re.findall(r"(\w+): '(\w+)'", table))
    from vaf.core.office_package import OfficeFileUnreadable
    assert set(keys) >= {"too_large", "invalid", "encrypted"} and set(keys) <= set(OfficeFileUnreadable.REASONS)
    assert "const own = REFUSED_SAVE[outcome.refusal?.code ?? ''];" in src and ": own ? tf(own) :" in src
    for lang in ("en", "de", "ja", "ko", "th", "tr", "zh"):
        assert set(keys.values()) <= set(json.loads(_src(f"web/messages/{lang}.json"))["editorFile"]), lang


def test_a_document_that_cannot_be_saved_offers_to_load_it_again():
    """The same save gets the same answer. MUTATION: offer Save again for it - red."""
    src = _src("web/components/NativeDocxEditor.tsx")
    assert "const unreadable = tf('documentUnreadableSave');" in src
    assert "onRetrySave={saveError === unreadable ? undefined : () => void saveDocument()}" in src
    assert "onReloadInstead={() => void loadModel()}" in src
    banner = _src("web/components/EditorFileBanner.tsx")
    assert "else if (onReloadInstead) actions.push({ label: t('reload'), onClick: onReloadInstead });" in banner


def test_a_failed_save_is_said_under_every_notice_that_comes_first():
    """Those notices kept the failure silent, in every editor. MUTATION: leave one of the four
    out of the condition, or the line out of the notice - red."""
    banner = _src("web/components/EditorFileBanner.tsx")
    assert ("const alsoUnsaved = saveError && (loadFailed || conflict || externalChange || "
            "pendingFile) ? saveError : null;") in banner
    drawn = banner[banner.index('<div role="status"'):]
    line = drawn[drawn.index("{alsoUnsaved && ("):drawn.index("{actions.length > 0 && (")]
    assert "{t('saveFailedTitle')}" in line and "{alsoUnsaved}" in line
    for editor in ("DocumentEditor", "NativeDocxEditor", "SpreadsheetEditor", "CodeViewer"):
        assert "saveError={saveError}" in _src(f"web/components/{editor}.tsx"), editor


def test_the_code_viewer_says_a_failed_save_in_the_banner():
    """It was an English alert box. MUTATION: the alert again - red; keep the reason after a
    load, or while the next save runs - red."""
    viewer = _src("web/components/CodeViewer.tsx")
    assert "alert(" not in viewer
    save = viewer[viewer.index("const handleSave = useCallback("):viewer.index("// Ctrl+S to save")]
    assert save.index("setSaveError(null);") < save.index("await saveEditorFile(")
    assert "setSaveError(outcome.error || tv('saveError'));" in save
    load = viewer[viewer.index("const fetchContent = useCallback("):viewer.index("// Initial load + live polling")]
    assert load.index("setContent(text);") < load.index("setSaveError(null);") < load.index("} else if (revision")
    assert "onRetrySave={() => void handleSave()}" in viewer


def test_a_new_iframe_is_written_from_the_draft():
    """An error view that replaced the editor (a failed export, a failed reload) leaves a NEW
    iframe when the draft comes back. The sheet effect ran only when the content changed, so
    that iframe stayed blank, with no input listener. Every mounted iframe re-runs the effect
    and its companions (frameGen); the frame counts as new by its element, and the same
    frame is written only when the content differs from what it shows, so the re-run its own
    mount triggers and typing write nothing again. MUTATION: leave frameGen out of the
    sheet effect - red; out of the selection or the highlight effect - red; tell a new frame
    by the counter again (a double write on every mount) - red; skip the rewrite for a new
    frame - red; forget what typing put in the frame - red."""
    src = _src("web/components/DocumentEditor.tsx")
    assert src.count("ref={attachFrame}") == 1 and "ref={iframeRef}" not in src
    attach = src[src.index("const attachFrame = useCallback("):]
    attach = attach[:attach.index("}, []);")]
    assert "iframeRef.current = el;" in attach and "setFrameGen(g => g + 1)" in attach
    assert "}, [content, isOpen, updateSelectionFormat, frameGen]);" in src
    assert "}, [content, isOpen, insertedSelectionsCount, frameGen]);" in src
    assert "}, [insertedSelections, content, isOpen, frameGen]);" in src
    assert "const freshFrame = lastFrameElRef.current !== iframeRef.current;" in src
    assert "lastFrameGenRef" not in src
    assert "const rewrite = freshFrame || content !== writtenContentRef.current;" in src
    assert "if (rewrite) {\n            writtenContentRef.current = content;" in src
    capture = src[src.index("const captureContent = () => {"):]
    capture = capture[:capture.index("};")]
    assert "writtenContentRef.current = html;" in capture


def test_the_error_view_speaks_the_persons_language():
    """Both of the error view's buttons are translated: "Try again" was English in every
    language while "Back to my changes" was not. MUTATION: the English literal again - red."""
    src = _src("web/components/DocumentEditor.tsx")
    assert src.count("{dirtyRef.current ? tf('backToDraft') : tf('tryAgain')}") == 1
    assert "'Try again'" not in src and ">Try again<" not in src


def test_a_failed_reload_keeps_the_conflict_notice():
    """Reload in the conflict notice cleared the conflict before loading: a reload that failed
    then left no word that the file differs on disk. The load clears it when it succeeds.
    MUTATION: clear it in the button again - red."""
    src = _src("web/components/DocumentEditor.tsx")
    assert "onReload={() => void loadDocument()}" in src
    load = _function(src, "const loadDocument = async")
    assert load.index("setConflict(null);") > load.index("setContent(text);")


def test_the_banner_text_reads_in_the_dark_theme():
    """The dark palette folds the amber text classes it defines (600 to 800); amber-900 it
    does not, and dark brown on the dark ground was unreadable. MUTATION: amber-900 again -
    red."""
    banner = _src("web/components/EditorFileBanner.tsx")
    assert "text-amber-900" not in banner and banner.count("text-amber-800") == 2
    css = _src("web/app/globals.css")
    assert css.count("--acc-amber-800t:") >= 2


def _sheet_effect(src: str) -> str:
    head = "// Update iframe content when content changes from outside"
    return src[src.index(head):src.index("}, [content, isOpen, updateSelectionFormat, frameGen]);")]


def test_a_toolbar_command_on_a_caret_never_swallows_the_next_outside_change():
    """Bold or a font size on a collapsed caret changes nothing in the sheet: no input
    event, and React drops setContent of the same HTML, so the effect never ran to clear the
    flag "the last change came from the frame" the command had set. The agent's next change
    (replace_editor_selection, the initialContent sync) was then not written into the frame,
    and a Save sent text the person never saw. The decision is by content alone, and the
    command records what the frame shows. MUTATION: decide by a "came from the frame" flag
    again - red; leave the command's HTML unrecorded - red."""
    src = _src("web/components/DocumentEditor.tsx")
    assert "contentFromIframe" not in src
    command = src[src.index("const execEditorCommand = useCallback("):]
    command = command[:command.index("}, [updateSelectionFormat]);")]
    assert "const html = editorBodyHtml(doc);\n            writtenContentRef.current = html;" in command


def test_late_images_are_sized_on_every_run():
    """The sizing that waits for late fonts and images was scheduled only by a run that
    rewrote the sheet; the re-run a frame's own mount triggers cancelled it in its cleanup and
    wrote nothing, so a picture that loaded late left the frame too short. It is scheduled on
    every run. MUTATION: schedule it inside the rewrite again - red."""
    effect = _sheet_effect(_src("web/components/DocumentEditor.tsx"))
    rewrite = effect[effect.index("if (rewrite) {"):]
    block = rewrite[:rewrite.index("\n        }\n")]
    timers = "const lateTimers = [120, 400, 800, 1500].map((ms) => window.setTimeout(sizeIframe, ms));"
    assert timers in effect and timers not in block
    assert "doc.fonts?.ready?.then(sizeIframe)" in effect and "doc.fonts" not in block
    cleanup = effect[effect.index("return () => {"):]
    assert "lateTimers.forEach((t) => clearTimeout(t));" in cleanup


def test_the_highlight_spans_never_reach_the_document():
    """A marked passage is drawn as spans with inline styles in the frame; reading the body
    as typed copied them into the content, and a Save of an .html file kept them. The content
    is read from a copy with the spans unwrapped, and the frame keeps its decoration.
    MUTATION: read doc.body.innerHTML in captureContent again - red; unwrap the frame's own
    body instead of a copy - red; copy it inside the frame's live document - red."""
    src = _src("web/components/DocumentEditor.tsx")
    helper = src[src.index("function editorBodyHtml(doc: Document): string {"):]
    helper = helper[:helper.index("\n}\n")]
    # A copy in an inert document of its own, never in the frame's live one: there a clone
    # reloads every audio and video on each keystroke, and each unwrap step updates the live
    # Ranges the highlights left. MUTATION: cloneNode on the frame body - red.
    assert ("const copy = doc.implementation.createHTMLDocument('').importNode(doc.body, true)"
            " as HTMLElement;") in helper
    assert "cloneNode" not in helper
    assert "unwrapHighlights(copy);" in helper and "return copy.innerHTML;" in helper
    # Only the editor's own highlight spans are unwrapped: a person's own coloured spans stay.
    # MUTATION: widen the selector to every span - red.
    unwrap = src[src.index("function unwrapHighlights(root: ParentNode): void {"):]
    unwrap = unwrap[:unwrap.index("\n}\n")]
    assert "root.querySelectorAll('span[data-highlight]')" in unwrap
    capture = src[src.index("const captureContent = () => {"):]
    capture = capture[:capture.index("};")]
    assert "const html = editorBodyHtml(doc);" in capture and "doc.body.innerHTML" not in capture
    assert src.count("editorBodyHtml(doc)") == 2
    inject = src[src.index("function injectHighlightsInBody("):]
    assert "unwrapHighlights(body);" in inject[:inject.index("\n}\n")]


_VIEWER_SAVE = r"""
const ts = require(process.argv[1]);
const {save, effect, answer, meanwhile} = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const compile = (src) => ts.transpileModule(src, {compilerOptions: {target: ts.ScriptTarget.ES2020}}).outputText;
const page = {saveError: null, conflict: null, saving: false, dirty: true, retargeted: null};
const set = (key) => (v) => { page[key] = v; };
let cleanup = null;
const env = {
  filePath: '/w/a.md', content: 'text', isDirty: true, isSaving: false, conflict: null, isOpen: true,
  initialContent: undefined, openedRef: {current: 0}, revisionRef: {current: 'rev-a'}, contentRef: {current: 'text'},
  setSaveError: set('saveError'), setConflict: set('conflict'), setIsSaving: set('saving'),
  setIsDirty: set('dirty'), setSavedAt: () => {}, setLoadFailure: () => {}, setContent: () => {},
  setLastFetched: () => {}, onContentLoad: undefined, tf: (k) => k, tv: (k) => k,
  onRetarget: (path) => { page.retargeted = path; },
  fetchContent: () => { env.revisionRef.current = 'rev-b'; },
  saveEditorFile: async () => {
    // Another file is opened, or the viewer closed, while the save is out.
    if (meanwhile) { page.busyAtOpen = page.saving; cleanup(); if (meanwhile === 'open') open(); page.dirty = 'b'; }
    if (answer.down) throw new Error('unreachable');
    return answer;
  },
};
const fn = (src) => new Function(...Object.keys(env), compile('const __f = ' + src + ';') + '\nreturn __f;')(...Object.values(env));
const open = () => { cleanup = fn(effect)(); };
open(); env.revisionRef.current = 'rev-a'; page.dirty = true;
fn(save)().then(() => process.stdout.write(JSON.stringify({...page, revision: env.revisionRef.current})));
"""


def _viewer_save(answer, meanwhile=None):
    typescript = ROOT / "web" / "node_modules" / "typescript"
    if shutil.which("node") is None or not typescript.is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")
    src = _src("web/components/CodeViewer.tsx")
    save = src[src.index("const handleSave = useCallback(") + len("const handleSave = useCallback("):]
    effect = src[src.index("// Initial load + live polling"):]
    effect = effect[effect.index("useEffect(") + len("useEffect("):]
    res = subprocess.run(
        ["node", "-e", _VIEWER_SAVE, str(typescript)], capture_output=True, encoding="utf-8",
        input=json.dumps({"save": save[:save.index("\n  }, [") + 4], "answer": answer, "meanwhile": meanwhile,
                          "effect": effect[:effect.index("\n  }, [") + 4]}))
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


@pytest.mark.parametrize("answer, shown", [
    ({"ok": False, "error": "disk full"}, {"saveError": "disk full"}),
    ({"ok": False, "conflict": {"code": "conflict"}}, {"conflict": {"code": "conflict"}}),
    ({"down": True}, {"saveError": "unreachable"}),
    ({"ok": True, "revision": "rev-a2"}, {"revision": "rev-a2", "dirty": False}),
    ({"ok": True, "redirected": True, "path": "/w/a (bearbeitet).md"},
     {"retargeted": "/w/a (bearbeitet).md"}),
])
def test_the_code_viewer_takes_a_late_answer_only_for_its_file(answer, shown):
    """The viewer stays mounted from one file to the next, and its host outlives it: a save that
    is answered after another file was opened shows no failure there, gives it no revision, does
    not call it saved and does not replace it. MUTATIONS: no check after the answer - red; none
    when nothing answered - red; do not count what is opened - red."""
    here = _viewer_save(answer)
    assert here["saving"] is False and {k: here[k] for k in shown} == shown
    for meanwhile in ("open", "close"):
        late = _viewer_save(answer, meanwhile)
        assert late["saveError"] is None and late["conflict"] is None
        assert late["dirty"] == "b" and late["retargeted"] is None
        assert late["revision"] == ("rev-b" if meanwhile == "open" else "rev-a")
        # The Save button of the file opened since is not held by the other one's save.
        assert late["saving"] is (meanwhile == "close")


def test_what_the_document_editor_reports_is_for_its_file():
    """The page's editor is mounted anew for each file, so a late failure is shown nowhere, but
    its reports go to the page: a late success told another file "nothing unsaved", gave it the
    revision, or put the saved copy in its place. MUTATIONS: hand one report on unchecked - red;
    compare only the path, not the reload - red."""
    page = _src("web/app/page.tsx")
    editor = page[page.index("<DocumentEditor\n"):]
    editor = editor[:editor.index("/>")]
    reports = ("onContentChange", "onDocxModelChange", "onFileInfo", "onRetarget", "onDirtyChange",
               "onExternalChangeHandled", "onSheetDraftChange")
    for report in reports:
        assert re.search(report + r"=\{\([^)]*\) => setOpenedDocument\(", editor), report
    assert ("setDocumentEditorState(prev => (editedFile(prev) === editedFile(documentEditorState) "
            "? update(prev) : prev))") in page
    assert "`${state.filePath}\\n${state.loadNonce ?? 0}`" in page
