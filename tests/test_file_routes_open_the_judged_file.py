# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The web UI's file routes give the browser the file that was judged.

`/api/file`, the two document routes, the workbook route, the grid editor's save, the image
description and the report viewer judge a file once and read that open file
(`web_server._open_allowed_file`, `vaf.tools.filesystem.open_stored`). `/api/file` answers
from it as Starlette's `FileResponse` answers for a path, which is the oracle here, and every
answer closes it.

What lies at the path is exchanged at one fixed moment, never by timing. Every test names the
mutation that turns it red."""
import asyncio
import gc
import hashlib
import operator
import os
import random
import re
import threading
from email.utils import formatdate
from pathlib import Path
from types import SimpleNamespace

import anyio
import pytest
from fastapi import FastAPI
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import FileResponse
from starlette.testclient import TestClient

from test_checked_file_is_opened import (  # noqa: F401 - fixtures
    ALICE, MINE, OTHER, PLACES, _content, _link, _pair, _swapped_after_judging, accounts, handles)

from vaf.core.platform import Platform
from vaf.harness import web_server as ws

CHAT = "green123456"
ROUTES = {"file": "txt", "as-html word": "docx", "as-html deck": "pptx", "docx-model": "docx",
          "xlsx-model": "xlsx", "save-xlsx": "xlsx", "describe": "png"}


def _rev(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def web(accounts, monkeypatch):
    """The module's own routes behind a middleware like the real ones, signed in as Alice, and
    a vision model that says which bytes it was shown."""
    app = FastAPI()
    app.include_router(ws.router)
    who = {"username": "alice", "role": "user", "user_scope_id": ALICE}

    async def signed_in(request, call_next):
        request.state.user = dict(who)
        return await call_next(request)

    app.add_middleware(BaseHTTPMiddleware, dispatch=signed_in)
    from vaf.core import vision_infer
    seen = []
    monkeypatch.setattr(vision_infer, "vision_infer",
                        lambda images, *a, **k: seen.append(images[0]) or "a picture")
    monkeypatch.setattr(vision_infer, "_DESC_CACHE", {})
    return SimpleNamespace(client=TestClient(app), seen=seen, who=who)


def _ask(web, route: str, path: Path, base=None):
    where = {"path": str(path)}
    if route == "file":
        return web.client.get("/api/file", params=where)
    if route == "describe":
        return web.client.post("/api/image/describe", json={**where, "sessionId": CHAT})
    if route == "save-xlsx":
        return web.client.post("/api/file/save-xlsx", json={
            **where, "base_revision": base or _rev(path.read_bytes()),
            "operations": [{"op": "set_values", "start": "C3", "values": [["edited"]]}]})
    return web.client.get(f"/api/file/{route.split()[0]}", params=where)


def _files_with(folder: Path, text: str) -> list:
    return [p for p in folder.rglob("*") if p.is_file() and text.encode() in p.read_bytes()]


@pytest.mark.parametrize("route", ROUTES)
def test_an_own_file_is_shown_with_the_revision_of_its_bytes(accounts, web, route):
    """MUTATION: judge with ``lambda path: "no"`` in `_open_allowed_file` - red."""
    kind = ROUTES[route]
    path = _pair(accounts, f"f.{kind}", kind)
    before = path.read_bytes()
    answer = _ask(web, route, path)
    assert answer.status_code == 200, answer.text
    if route == "describe":
        assert answer.json()["description"] == "a picture"
        assert [image["data"] for image in web.seen] == [before]
    elif route == "save-xlsx":
        assert answer.json()["revision"] == _rev(path.read_bytes()) != _rev(before)
    else:
        assert (answer.content == before) if route == "file" else (MINE in answer.text)
        assert answer.headers[ws.REVISION_HEADER] == _rev(before)
    if route == "file":
        # MEASURED in Chromium: without it, the file changed on disk was shown as before.
        # MUTATION: leave the header out - red.
        assert answer.headers["Cache-Control"] == "no-cache"


@pytest.mark.parametrize("moment", ["decided", "judged"])
@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("route", ROUTES)
def test_what_lies_there_later_is_not_shown(accounts, handles, web, monkeypatch, route, place,
                                           moment):
    """MUTATION, one per route: give the reader or the answer ``target`` instead of the open
    file - red. Leave the scope out of the image description's call - red. Let the judge of
    `_open_allowed_file` answer "" for every path - red."""
    kind = ROUTES[route]
    path = _pair(accounts, f"f.{kind}", kind)
    mine, other = accounts
    below, base = PLACES[place].format(path.name), _rev(path.read_bytes())
    if moment == "judged":
        with _swapped_after_judging(accounts, below):
            answer = _ask(web, route, path, base)
    else:
        decide, done = ws._allowed_file_path, []

        def decided(*args, **kwargs):
            target = decide(*args, **kwargs)
            if not done:
                done.append((mine / below).rename(mine / "gone"))
                _link(mine / below, other / below)
            return target
        monkeypatch.setattr(ws, "_allowed_file_path", decided)
        answer = _ask(web, route, path, base)
        assert done
    if route == "describe":
        assert answer.json()["description"] == "" and web.seen == []
    else:
        assert (answer.status_code, answer.json()) == (404, {"detail": "File not found"})
    assert OTHER not in answer.text and "cafe1234" not in answer.text
    assert (other / "a" / "b" / path.name).read_bytes() == _content(kind, OTHER) or kind != "txt"
    assert not _files_with(other, "edited")


@pytest.mark.skipif(os.name == "nt", reason="an open file is not moved away there")
@pytest.mark.parametrize("after", ["_open_allowed_file", "_editor_headers"])
@pytest.mark.parametrize("route", [r for r in ROUTES if r not in ("describe", "save-xlsx")])
def test_the_revision_names_the_bytes_that_are_sent(accounts, web, monkeypatch, route, after):
    """The file is replaced after it was opened, or after its revision was taken. MUTATION: hash
    or read ``target`` instead of the open file - red."""
    kind = ROUTES[route]
    path = _pair(accounts, f"f.{kind}", kind)
    before, real = path.read_bytes(), getattr(ws, after)

    def then_replaced(*args):
        found = real(*args)
        path.rename(path.with_name("gone"))
        path.write_bytes(_content(kind, "LATERTEXT"))
        return found
    monkeypatch.setattr(ws, after, then_replaced)
    answer = _ask(web, route, path)
    assert answer.status_code == 200, answer.text
    assert answer.headers[ws.REVISION_HEADER] == _rev(before)
    assert MINE in answer.text and "LATERTEXT" not in answer.text


@pytest.mark.skipif(os.name == "nt", reason="an open file is not moved away there")
def test_a_grid_save_goes_over_no_newer_file(accounts, web, monkeypatch):
    """The workbook is replaced while its edits are applied: the save is refused, and the new
    file stays. MUTATION: write with the revision the disk has now - red."""
    from vaf.core import workbook_edit
    path = _pair(accounts, "f.xlsx", "xlsx")
    later, real = _content("xlsx", "LATERTEXT"), workbook_edit.edit_workbook

    def replaced(source, *args, **kwargs):
        path.rename(path.with_name("gone"))
        path.write_bytes(later)
        return real(source, *args, **kwargs)
    monkeypatch.setattr(workbook_edit, "edit_workbook", replaced)
    answer = _ask(web, "save-xlsx", path)
    assert answer.status_code == 409 and answer.json()["detail"]["code"] == "conflict"
    assert answer.json()["detail"]["current_revision"] == _rev(later)
    assert path.read_bytes() == later


def test_a_grid_save_names_the_revision_of_the_whole_file(accounts, web, monkeypatch):
    """The workbook is written over in place while its edits are applied. MUTATION: hash the open
    file from where its reader left it (no ``fh.seek(0)`` in `_revision_of_open`) - red."""
    from vaf.core import workbook_edit
    path = _pair(accounts, "f.xlsx", "xlsx")
    later, real = _content("xlsx", "LATERTEXT"), workbook_edit.edit_workbook

    def written_over(source, *args, **kwargs):
        path.write_bytes(later)
        edit = real(source, *args, **kwargs)
        source.read()
        return edit
    monkeypatch.setattr(workbook_edit, "edit_workbook", written_over)
    answer = _ask(web, "save-xlsx", path)
    assert answer.status_code == 409 and answer.json()["detail"]["code"] == "conflict"
    assert answer.json()["detail"]["current_revision"] == _rev(later)
    assert path.read_bytes() == later


def test_a_picture_is_described_for_the_role_of_the_caller(accounts, web):
    """A second administrator, who reads every account's project folder, asks for the picture of
    one; without that role the same account gets none. MUTATION: ``user_role=None`` in the image
    description's call - red."""
    _pair(accounts, "f.png", "png")
    theirs = accounts[1] / "a" / "b" / "f.png"
    web.who.update(username="carol", role="admin",
                   user_scope_id="cafe5678-0000-0000-0000-000000000000")
    answer = _ask(web, "describe", theirs)
    assert (answer.status_code, answer.json()["description"]) == (200, "a picture")
    assert [image["data"] for image in web.seen] == [theirs.read_bytes()]
    web.seen.clear()
    web.who.update(role="user")
    assert _ask(web, "describe", theirs).status_code == 403 and web.seen == []


def test_the_served_folders_are_compared_as_folders(accounts, monkeypatch):
    """The judge is asked about the path as the kernel spells it, which on a disk that ignores
    letter case need not be the spelling of the configured folder. MUTATION: compare by text
    (no ``path_in_folder``) - red."""
    path = _pair(accounts, "f.txt")
    elsewhere = accounts[0].parent.parent.parent / "Papers"
    _link(elsewhere, path.parents[4])
    monkeypatch.setattr(Platform, "served_file_roots", staticmethod(lambda: [elsewhere]))
    owner = SimpleNamespace(state=SimpleNamespace(user=None))
    with ws._open_allowed_file(path, owner) as fh:
        assert fh.read() == MINE.encode()


@pytest.mark.parametrize("moment", ["announced", "judged", "opened"])
@pytest.mark.parametrize("place", PLACES)
def test_a_report_is_shown_only_from_its_own_account(accounts, monkeypatch, place, moment):
    """MUTATION: read the report with ``p.read_bytes()``, or without `user_jail` - red."""
    path, shown = _pair(accounts, "report.md"), []

    async def contents(docs, **kwargs):
        shown.extend(docs)
        return []
    monkeypatch.setattr(ws, "process_files_to_sidebar_list", contents)
    monkeypatch.setattr(ws, "session_mgr", SimpleNamespace(
        load=lambda sid: SimpleNamespace(metadata={"user_scope_id": ALICE})))

    def show():
        asyncio.run(ws._open_report_in_viewer(CHAT, str(path), None))
    import base64
    show()
    assert [base64.b64decode(doc["data"]) for doc in shown] == [MINE.encode()]
    shown.clear()
    mine, other = accounts
    below = PLACES[place].format(path.name)

    def exchange():
        (mine / below).rename(mine / "gone")
        _link(mine / below, other / below)
    if moment == "judged":
        with _swapped_after_judging(accounts, below):
            show()
    elif moment == "announced":
        exchange()
        show()
    elif os.name == "nt":
        pytest.skip("an open file is not moved away there")
    else:
        from vaf.tools import filesystem
        real = filesystem.open_stored

        def then_exchanged(where):
            fh = real(where)
            exchange()
            return fh
        monkeypatch.setattr(filesystem, "open_stored", then_exchanged)
        show()
        assert [base64.b64decode(doc["data"]) for doc in shown] == [MINE.encode()]
        return
    assert shown == []


@pytest.mark.parametrize("gone", ["before", "meanwhile", "another account's"])
def test_a_report_without_its_chat_is_not_shown(accounts, monkeypatch, tmp_path, gone):
    """The chat is deleted before the report is ready or while its preview is made, and a page is
    still on it; or by then the id is another account's chat. MUTATION: go on without an account
    when the first load fails - red ("before"). Go on with an empty chat when the second one
    fails - red ("meanwhile"). Do not compare the owners - red ("another account's")."""
    from vaf.core.session import SessionManager
    path, chats = _pair(accounts, "report.md"), SessionManager(storage_dir=str(tmp_path / "chats"))
    monkeypatch.setattr(ws, "session_mgr", chats)
    monkeypatch.setattr(ws, "_spawn_attachment_index", lambda *a, **k: None)
    made, got = [], []

    async def contents(docs, **kwargs):
        made.extend(docs)
        if gone != "before" and len(made) == 2:
            chats.delete(CHAT)
            if gone != "meanwhile":
                chat_of("cafe1234-0000-0000-0000-000000000000")
        return [{"name": "report.md", "content": MINE}]
    monkeypatch.setattr(ws, "process_files_to_sidebar_list", contents)

    class _Page:
        async def send_text(self, text):
            got.append(text)
    page = _Page()
    monkeypatch.setattr(ws.manager, "active_connections", [page])
    monkeypatch.setattr(ws.manager, "connection_sessions", {page: CHAT})

    def chat_of(account):
        chat = chats.new(name="Report", user_scope_id=account)
        chat.id = CHAT
        chats.save(chat, sync_state=False)
    chat_of(ALICE)

    def show():
        asyncio.run(ws._open_report_in_viewer(CHAT, str(path), None))
    show()
    assert len(made) == 1 and any(MINE in text for text in got)
    got.clear()
    if gone == "before":
        chats.delete(CHAT)
    show()
    assert got == [] and len(made) == (1 if gone == "before" else 2)
    if gone == "another account's":
        assert not (chats.load(CHAT).runtime_state or {}).get("sidebar_documents")
    else:
        assert not list((tmp_path / "chats").rglob(f"*{CHAT}*"))


# -- /api/file answers as Starlette does -------------------------------------------------------

def _scope(headers: dict, method="GET", **more) -> dict:
    return {"type": "http", "method": method, "path": "/api/file", "query_string": b"",
            "headers": [(k.encode(), v.encode("latin-1")) for k, v in headers.items()], **more}


async def _nothing():
    await asyncio.sleep(3600)


def _answer(response, scope) -> tuple:
    """(status, headers, the pieces of the body), with a multipart boundary of its own replaced."""
    sent = []

    async def send(message):
        sent.append(message)
    asyncio.run(response(scope, _nothing, send))
    start, *body = sent
    assert start["type"] == "http.response.start"
    assert {m["type"] for m in body} == {"http.response.body"}
    assert not body[-1].get("more_body")
    headers, pieces = start["headers"], [m["body"] for m in body]
    boundary = re.search(rb"boundary=([0-9a-f]+)", dict(headers).get(b"content-type", b""))
    if boundary:
        headers = [(k, v.replace(boundary[1], b"B")) for k, v in headers]
        pieces = [p.replace(boundary[1], b"B") for p in pieces]
    return start["status"], headers, pieces


def _both(path: Path, scope) -> tuple:
    how = {"media_type": "video/mp4", "filename": "ein Clip ü.mp4", "headers": {"X-A": "b"}}
    return (_answer(ws._OpenFileResponse(open(path, "rb"), **how), dict(scope)),
            _answer(FileResponse(path, stat_result=os.stat(path), **how), dict(scope)))


def _range(rng, size: int, etag: str, modified: str) -> dict:
    def number():
        return rng.choice([0, 1, size - 1, size, size + 1, size // 2, rng.randrange(0, 250_000)])

    def one():
        a, b = max(number(), 0), max(number(), 0)
        return rng.choice([f"{a}-{b}", f"{min(a, b)}-{max(a, b)}", f"{a}-", f"-{b}", "-", "",
                           f" {min(a, b)} - {max(a, b)} ", "x-3", "7"])
    unit = rng.choice(["bytes="] * 8 + ["Bytes =", "items=", "bytes "])
    headers = {"range": unit + ",".join(one() for _ in range(rng.choice([1, 1, 1, 2, 3, 6])))}
    if rng.random() < 0.4:
        headers["if-range"] = rng.choice([etag, modified, '"other"', formatdate(1, usegmt=True)])
    return headers


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_answers_are_those_of_a_file_response(tmp_path, method):
    """500 seeded ``Range`` and ``If-Range`` headers: status, headers and every piece of the
    body. MUTATION: leave out the ``os.lseek`` of `_OpenFile` - red."""
    rng, seen = random.Random(936), set()
    files = []
    for size in (0, 1, 1000, 65536, 65537, 200_000):
        path = tmp_path / str(size)
        path.write_bytes(rng.randbytes(size))
        whole = _answer(FileResponse(path, stat_result=os.stat(path)), _scope({}))
        found = {k.decode(): v.decode() for k, v in whole[1]}
        files.append((path, size, found["etag"], found["last-modified"]))
        ours, theirs = _both(path, _scope({}, method))
        assert ours == theirs
    for _ in range(500 if method == "GET" else 100):
        path, size, etag, modified = rng.choice(files)
        headers = _range(rng, size, etag, modified)
        ours, theirs = _both(path, _scope(headers, method))
        assert ours == theirs, (size, headers)
        seen.add(ours[0])
    assert seen == {200, 206, 400, 416}


def test_a_large_file_goes_out_in_small_pieces(tmp_path):
    """Also behind a server that would send a file by its path, and on a position left by the
    revision. MUTATION: read the file whole - red; pass ``http.response.pathsend`` on - red."""
    path = tmp_path / "f.bin"
    path.write_bytes(os.urandom(3 * 1024 * 1024 + 5))
    fh = open(path, "rb")
    fh.seek(77)
    status, _headers, pieces = _answer(ws._OpenFileResponse(fh, media_type="a/b"), _scope(
        {}, extensions={"http.response.pathsend": {}, "other": {}}))
    assert status == 200 and max(map(len, pieces)) <= 64 * 1024
    assert b"".join(pieces) == path.read_bytes()


# -- and every answer closes the file ----------------------------------------------------------

def _descriptors():
    where = next((d for d in ("/proc/self/fd", "/dev/fd") if os.path.isdir(d)), None)
    if where is None:
        pytest.skip("this host does not list its open files")
    gc.collect()
    return len(os.listdir(where))


class _Gone(Exception):
    pass


def _until(response, scope, how: str) -> None:
    """The answer to a client that goes away after the first piece of the body."""
    async def run():
        pieces = []

        async def send(message):
            if message["type"] == "http.response.body":
                pieces.append(message)
                if how == "send fails":
                    raise _Gone()
                if how == "scope cancelled":
                    group.cancel_scope.cancel()
                    await anyio.sleep(0)
                await asyncio.sleep(3600)
        if how == "scope cancelled":
            async with anyio.create_task_group() as group:
                group.start_soon(response, scope, _nothing, send)
        else:
            task = asyncio.ensure_future(response(scope, _nothing, send))
            while not pieces and not task.done():
                await asyncio.sleep(0.001)
            if how == "task cancelled":
                task.cancel()
            with pytest.raises(_Gone if how == "send fails" else asyncio.CancelledError):
                await task
    asyncio.run(run())


@pytest.mark.parametrize("asked", [{}, {"range": "bytes=70000-"}, {"range": "bytes=0-9,90000-"}],
                         ids=["whole", "range", "ranges"])
@pytest.mark.parametrize("how", ["send fails", "scope cancelled", "task cancelled"])
def test_a_client_that_goes_away_leaves_no_file_open(tmp_path, monkeypatch, how, asked):
    """The copies that were read are closed by the answer, not by the garbage collector.
    MUTATION: call Starlette's answer without closing the file behind it - red;
    `_OpenFileResponse._open_file` without its shield, or without closing its copy - red."""
    real, copies = anyio.open_file, []

    async def open_file(*args, **kwargs):
        copies.append(await real(*args, **kwargs))
        return copies[-1]
    monkeypatch.setattr(anyio, "open_file", open_file)
    path = tmp_path / "f.bin"
    path.write_bytes(bytes(400_000))
    asyncio.run(anyio.to_thread.run_sync(int))
    before = _descriptors()
    held = [open(path, "rb") for _ in range(20)]
    for fh in held:
        _until(ws._OpenFileResponse(fh, media_type="a/b"), _scope(asked), how)
    assert all(fh.closed for fh in held) and len(copies) == len(held)
    if hasattr(FileResponse, "_open_file"):     # an older Starlette opens and closes by itself
        assert all(copy.wrapped.closed for copy in copies)
    copies.clear()
    assert _descriptors() <= before


def _open_asking_twice(file, *args, **kwargs):
    """Python's ``open`` as on Windows: the number is asked for once more, before, to see
    whether it is a console."""
    if hasattr(file, "__index__"):
        operator.index(file)
    return open(file, *args, **kwargs)


@pytest.mark.parametrize("asked", [{}, {"range": "bytes=70000-"}, {"range": "bytes=0-9,90000-"}],
                         ids=["whole", "range", "ranges"])
def test_an_open_that_asks_twice_leaves_no_file_open(tmp_path, monkeypatch, asked):
    """On Windows a file that is still open cannot be removed. MUTATION: a new descriptor for
    every question - red."""
    import anyio._core._fileio as fileio
    monkeypatch.setattr(fileio, "open", _open_asking_twice, raising=False)
    path = tmp_path / "f.bin"
    path.write_bytes(os.urandom(100_000))
    real, copies = os.dup, []
    monkeypatch.setattr(os, "dup", lambda fd: copies.append(real(fd)) or copies[-1])
    ours, theirs = _both(path, _scope(asked))
    assert ours == theirs
    assert len(copies) == 1
    with pytest.raises(OSError):
        os.fstat(copies[0])
    path.unlink()


def test_a_number_that_names_another_file_by_now_is_not_handed_out(tmp_path):
    """`open` closed the descriptor, and the next file opened got its number. MUTATION: hand
    out a number without asking which file it is open on - red."""
    path, later = tmp_path / "f.txt", tmp_path / "later.txt"
    path.write_text(MINE)
    later.write_text(OTHER)
    with open(path, "rb") as fh:
        answer = ws._OpenFileResponse(fh, media_type="a/b")
        number = operator.index(answer.path)
        other = os.open(later, os.O_RDONLY)
        os.dup2(other, number)                  # closes ours; the number is the other file's
        os.close(other)
        try:
            with open(answer.path, "rb") as copy:
                assert copy.fileno() != number
                assert copy.read() == MINE.encode()
        finally:
            os.close(number)


@pytest.mark.parametrize("opens", [open, _open_asking_twice], ids=["asks", "asks twice"])
def test_an_answer_that_ends_waits_for_a_thread_that_opens_its_file(tmp_path, monkeypatch, opens):
    """The answer ends between the question for the file's number and the copy of that number,
    and another file is opened then. MUTATION: `_OpenFile` without its lock, or an answer that
    closes the file past it - red."""
    path, later = tmp_path / "f.txt", tmp_path / "later.txt"
    path.write_text(MINE)
    later.write_text(OTHER)
    fh = open(path, "rb")
    answer, real, opened = ws._OpenFileResponse(fh, media_type="a/b"), os.dup, []

    async def send(message):
        pass
    ends = threading.Thread(target=lambda: asyncio.run(
        answer(_scope({}, method="HEAD"), _nothing, send)))

    def dup(number):
        if not opened:
            ends.start()
            ends.join(0.5)
            opened.append(open(later, "rb"))
        return real(number)
    monkeypatch.setattr(os, "dup", dup)
    try:
        with opens(answer.path, "rb") as copy:
            assert copy.read() == MINE.encode()
        ends.join(10)
        assert not ends.is_alive() and fh.closed
        with pytest.raises(ValueError, match="closed file"):
            answer.path.__index__()
    finally:
        for other in opened:
            other.close()


def test_no_answer_leaves_a_file_open(accounts, web, monkeypatch):
    """Every route with a good and a damaged file, and `/api/file` with every kind of range.
    MUTATION: leave out the ``with`` of any route or of the answer - red."""
    real, held = ws._open_allowed_file, []
    monkeypatch.setattr(ws, "_open_allowed_file",
                        lambda *a, **k: held.append(real(*a, **k)) or held[-1])
    answers = set()
    for route, kind in ROUTES.items():
        path = _pair(accounts, f"f.{kind}", kind)
        answers.add(_ask(web, route, path).status_code)
        path.write_bytes(b"damaged")
        answers.add(_ask(web, route, path).status_code)
    path = _pair(accounts, "f.txt")
    for asked in ("bytes=0-1", "bytes=0-1,4-5", "bytes=999-", "nonsense"):
        answers.add(web.client.get("/api/file", params={"path": str(path)},
                                   headers={"range": asked}).status_code)
    assert answers == {200, 206, 400, 416, 422, 500}
    assert len(held) == 16 and all(fh.closed for fh in held)
