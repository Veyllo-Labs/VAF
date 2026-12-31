# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""update_workflow and delete_workflow act only on the user's own workflow files. Without one,
the id of a built-in template is refused as before (`invalid_command`, the built-in file is not
touched), and an id that names neither, such as a workflow deleted in another tab, answers
`not_found` instead of being called a built-in. Through a real `/ws` connection of an admin
(both commands are admin-only), on a scratch home.
"""
import json
import threading
from pathlib import Path

import pytest

from vaf.workflows import templates

BUILTIN = "code_review"
STEPS = [{"id": "a", "type": "llm", "prompt": "one"}, {"id": "b", "type": "llm", "prompt": "two"}]


def _ws(monkeypatch, frames):
    """Send `frames` ([(frame, reply_type), ...]) over one admin connection; the replies."""
    import jwt
    from starlette.testclient import TestClient

    import vaf.auth.crypto as crypto
    import vaf.harness.web_server as web_server
    from server_app import shared_app

    async def stands(*_a, **_kw):
        return True

    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    monkeypatch.setattr(web_server, "token_account_stands", stands)
    token = jwt.encode({"type": "access", "is_2fa_verified": True,
                        "sub": "1", "user_scope_id": "ab12cd34-0000-4000-8000-0000000000aa",
                        "username": "alice", "role": "admin"}, "s" * 32, algorithm="HS256")
    box = {"replies": []}
    with TestClient(shared_app(), client=("127.0.0.1", 40003)).websocket_connect(
            f"/ws?token={token}") as ws:

        def pump():
            try:
                for frame, want in frames:
                    ws.send_text(json.dumps(frame))
                    for _ in range(200):
                        msg = ws.receive_json()
                        if msg.get("type") in (want, "workflow_error"):
                            box["replies"].append(msg)
                            break
            except Exception as e:  # noqa: BLE001 - reported by the assert below
                box["error"] = e

        reader = threading.Thread(target=pump, daemon=True)
        reader.start()
        reader.join(30)
    assert len(box["replies"]) == len(frames), f"missing replies ({box.get('error')!r})"
    return box["replies"]


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / ".vaf" / "workflows").mkdir(parents=True)
    return tmp_path / ".vaf" / "workflows"


def _update(workflow_id):
    return ({"type": "update_workflow", "workflow_id": workflow_id, "name": "Mine",
             "steps": STEPS}, "workflow_updated")


def _delete(workflow_id):
    return ({"type": "delete_workflow", "workflow_id": workflow_id}, "workflow_deleted")


def test_the_builtin_lookup_names_only_builtin_templates():
    """An id is compared with the names that are there: a Windows drive name and an over-long id
    are no built-ins and raise nothing. MUTATIONS: answer True for every id; join the id to the
    folder and ask whether the file is there - red."""
    assert (templates.BUILTIN_WORKFLOWS_DIR / f"{BUILTIN}.py").is_file()
    assert templates.is_builtin_workflow(BUILTIN) is True
    for name in ("never_existed", "__init__", "", ".", "..", "../code_review", "a/b", "a\\b",
                 "../x", "D:code_review", "a" * 300, "./code_review", "code_review.py", "a\0b"):
        assert templates.is_builtin_workflow(name) is False, name


def test_a_builtin_stays_protected_and_a_missing_workflow_is_not_found(home, monkeypatch):
    """A built-in id: `invalid_command`, its file unchanged and no user file written. An id
    that names nothing: `not_found`. A user workflow deleted once and then deleted again (the
    other tab): `workflow_deleted`, then `not_found`. MUTATION: drop the built-in check (every
    missing id `not_found`) - red; raise InvalidCommand for every missing id again - red."""
    builtin_file = templates.BUILTIN_WORKFLOWS_DIR / f"{BUILTIN}.py"
    before = builtin_file.read_bytes()
    templates.write_workflow_file(str(home / "mine.py"),
                                  {"name": "Mine", "description": "", "triggers": [], "steps": STEPS},
                                  ["User-created workflow"])
    replies = _ws(monkeypatch, [_update(BUILTIN), _delete(BUILTIN), _update("never_existed"),
                                _delete("never_existed"), _delete("mine"), _delete("mine")])
    codes = [(r["type"], r.get("code")) for r in replies]
    assert codes == [("workflow_error", "invalid_command"), ("workflow_error", "invalid_command"),
                     ("workflow_error", "not_found"), ("workflow_error", "not_found"),
                     ("workflow_deleted", None), ("workflow_error", "not_found")], codes
    assert "is a built-in workflow" in replies[0]["error"]
    assert replies[2]["error"] == "Workflow 'never_existed' does not exist."
    assert builtin_file.read_bytes() == before
    assert not (home / f"{BUILTIN}.py").exists()
    assert not (home / "mine.py").exists()


@pytest.mark.parametrize("workflow_id", ["con", "nul", "com1", "a" * 260])
def test_a_new_workflow_needs_an_id_that_is_a_file_everywhere(home, monkeypatch, workflow_id):
    """`con.py` is a device on Windows. MUTATION: drop `portable_entry_name` from
    `create_workflow` - red."""
    reply, = _ws(monkeypatch, [({"type": "create_workflow", "workflow_id": workflow_id, "name": "Mine",
                                 "steps": STEPS}, "workflow_created")])
    assert (reply["type"], reply["code"]) == ("workflow_error", "invalid_command")
    assert list(home.iterdir()) == []
