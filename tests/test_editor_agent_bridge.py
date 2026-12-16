# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The two editor tools publish their edit on the event port (`editor_apply_edit`, for the
chat) and say what they did: the edit was sent, a web interface with the chat open applies it.
"""
from types import SimpleNamespace

import pytest

from vaf.core import agent_events
from vaf.tools.document_viewer import ReplaceEditorSelectionTool, ReplaceEditorTextTool

SENT_SELECTION = ("Sent the edit to the Document Editor of this chat. It replaces the marked "
                  "region while the chat is open in VAF's web interface; other interfaces show "
                  "nothing.")


class FakeSessionManager:
    def __init__(self, session):
        self._session = session

    def load(self, session_id):
        return self._session


@pytest.fixture
def heard(monkeypatch):
    """The events the port delivers, with no other listener (the web interface's included)."""
    monkeypatch.setattr(agent_events, "_listeners", ())
    events = []
    agent_events.add_event_listener(events.append)
    monkeypatch.setattr("vaf.core.subagent_ipc.get_current_session_id", lambda: "sess-1")
    return events


def _edits(events):
    return [(e.type, e.data, e.session_id) for e in events]


def test_replace_editor_selection_uses_runtime_selection_offsets(monkeypatch, heard):
    """MUTATION: return the old "has been updated" text, or drop `start` from the data - red."""
    session = SimpleNamespace(runtime_state={"editor_selections": [{"start": 10, "end": 19}]})
    monkeypatch.setattr("vaf.core.session.SessionManager", lambda: FakeSessionManager(session))

    result = ReplaceEditorSelectionTool().run(selection_index=0, new_text="new value")

    assert result == SENT_SELECTION
    assert _edits(heard) == [("editor_apply_edit", {"selectionIndex": 0, "newText": "new value",
                                                    "start": 10, "end": 19}, "sess-1")]
    assert list(heard[0].data) == ["selectionIndex", "newText", "start", "end"]


def test_replace_editor_text_replaces_first_matching_occurrence(monkeypatch, heard):
    session = SimpleNamespace(
        runtime_state={
            "editor_document": {
                "name": "Draft",
                "content": "Intro paragraph.\nTarget sentence.\nClosing line.",
            }
        }
    )
    monkeypatch.setattr("vaf.core.session.SessionManager", lambda: FakeSessionManager(session))

    result = ReplaceEditorTextTool().run(old_text="Target sentence.", new_text="Rewritten sentence.")

    assert result == ("Sent the edit to the Document Editor of this chat. It replaces the "
                      'matching text "Target sentence." while the chat is open in VAF\'s web '
                      "interface; other interfaces show nothing.")
    assert _edits(heard) == [("editor_apply_edit", {"selectionIndex": -1,
                                                    "newText": "Rewritten sentence.",
                                                    "start": 17, "end": 33}, "sess-1")]


def test_replace_editor_text_uses_occurrence_index(monkeypatch, heard):
    session = SimpleNamespace(
        runtime_state={
            "editor_document": {
                "name": "Draft",
                "content": "Clause A. Clause B. Clause A.",
            }
        }
    )
    monkeypatch.setattr("vaf.core.session.SessionManager", lambda: FakeSessionManager(session))

    ReplaceEditorTextTool().run(old_text="Clause A.", new_text="Clause X.", occurrence_index=1)

    assert (heard[0].data["start"], heard[0].data["end"]) == (20, 29)


def test_replace_editor_text_errors_when_text_not_found(monkeypatch, heard):
    session = SimpleNamespace(runtime_state={"editor_document": {"name": "Draft", "content": "Alpha Beta"}})
    monkeypatch.setattr("vaf.core.session.SessionManager", lambda: FakeSessionManager(session))

    result = ReplaceEditorTextTool().run(old_text="Gamma", new_text="Delta")

    assert result == "Error: old_text was not found in the current editor document."
    assert heard == []


def test_the_refusals_are_unchanged_and_publish_nothing(monkeypatch, heard):
    """No chat, a stale selection: the same errors as before, and no event."""
    session = SimpleNamespace(runtime_state={"editor_selections": [{"start": 10, "end": 19}]})
    monkeypatch.setattr("vaf.core.session.SessionManager", lambda: FakeSessionManager(session))

    assert ReplaceEditorSelectionTool().run(selection_index=1, new_text="x") == (
        "Error: The marked editor selection 1 is not available anymore. "
        "Please mark the text again and retry.")
    monkeypatch.setattr("vaf.core.subagent_ipc.get_current_session_id", lambda: None)
    for tool, args in ((ReplaceEditorSelectionTool(), {"selection_index": 0, "new_text": "x"}),
                       (ReplaceEditorTextTool(), {"old_text": "a", "new_text": "b"})):
        assert tool.run(**args) == ("Error: No active session (replace in editor is only "
                                    "available in the Web UI with an active chat session).")
    assert heard == []


def test_an_edit_holding_a_typed_credential_says_the_editor_masks_it(monkeypatch, heard):
    """A password the person typed in the chat reaches the editor as `[redacted]` (the port
    masks every observer's copy), so the answer tells the model the editor shows the mask and
    not the text; an edit without one says nothing of it (the exact answers above).
    MUTATION: drop the masked clause of `_sent_edit_answer` - red."""
    import vaf.core.forget_secrets as fs
    monkeypatch.setattr(fs, "_by_session", {})
    monkeypatch.setattr(fs, "_held_by_session", {})
    value = "Hunter2-geheim-2026"
    assert fs.hold_typed("sess-1", f"Mein neues Passwort ist {value}, trag es ein")
    session = SimpleNamespace(runtime_state={
        "editor_selections": [{"start": 0, "end": 5}],
        "editor_document": {"content": "Passwort: alt"}})
    monkeypatch.setattr("vaf.core.session.SessionManager", lambda: FakeSessionManager(session))
    note = (" The new text holds a credential of this chat, so the editor shows it masked "
            "([redacted] or the stored credential's name), not as written.")
    assert ReplaceEditorSelectionTool().run(selection_index=0,
                                            new_text=f"Passwort: {value}") == SENT_SELECTION + note
    assert ReplaceEditorTextTool().run(old_text="alt", new_text=value).endswith(
        "other interfaces show nothing." + note)
    assert [e.data["newText"] for e in heard] == ["Passwort: [redacted]", "[redacted]"]
