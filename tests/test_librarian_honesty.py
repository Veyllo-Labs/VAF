# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Librarian honesty on deletion tasks (incident 2026-07-13 09:16-09:18).

The librarian has NO delete capability, yet four delete/verify tasks were each
"answered" with canned Documents statistics in ~1s: the fs-map fast path
keyword-matched 'document' inside the PATH '/home/user/Documents/...'. The
canned answer neither did nor refused anything, which fueled the caller's
escalating retries. Fixtures below are the four REAL task payloads.
"""
import pytest

from vaf.core.fs_map import FilesystemMap
from vaf.tools.librarian import LibrarianTool, _is_destruction_request

# The four real payloads from ~/.vaf/subagent_queue/task_payloads/ (paths as delivered).
PAYLOAD_DELETE_DE = (
    "Lösche die Datei /home/user/Documents/VAF_Projects/ab12cd34/green123456/Workflow/wetter_berlin.html"
)
PAYLOAD_DELETE_EN = (
    "Delete the file at this exact path: /home/user/Documents/VAF_Projects/ab12cd34/green123456/"
    "Workflow/wetter_berlin.html -- remove it permanently. Do NOT list directories, do NOT read "
    "anything. Just delete that specific file."
)
PAYLOAD_DELETE_RM = (
    "DELETE the file at /home/user/Documents/VAF_Projects/ab12cd34/green123456/Workflow/"
    "wetter_berlin.html -- remove it permanently with rm or unlink. Do NOT list directories, "
    "do NOT read the file. Just DELETE it."
)
PAYLOAD_VERIFY = (
    "Confirm whether the file /home/user/Documents/VAF_Projects/ab12cd34/green123456/Workflow/"
    "wetter_berlin.html still exists. Answer YES if it exists, NO if deleted."
)


# ── destructive-intent detection ──────────────────────────────────────────────

def test_real_delete_payloads_are_detected():
    assert _is_destruction_request(PAYLOAD_DELETE_DE)
    assert _is_destruction_request(PAYLOAD_DELETE_EN)
    assert _is_destruction_request(PAYLOAD_DELETE_RM)


def test_verification_and_benign_tasks_pass():
    # The real existence-check payload mentions "deleted" but in a sentence
    # without a target - it must NOT be refused (legitimate verification).
    assert not _is_destruction_request(PAYLOAD_VERIFY)
    assert not _is_destruction_request("Liste die Dateien im Ordner Documents auf")
    assert not _is_destruction_request("Read the report about data removal policies")
    assert not _is_destruction_request("How big is my Downloads folder?")


def test_refusal_is_honest_and_not_retry_bait():
    lib = LibrarianTool.__new__(LibrarianTool)

    # The fast path now dispatches through a caller. Hand it one that records, so this also
    # pins that a refusal short-circuits BEFORE anything runs - a refusal that executes first
    # and declines afterwards would read identically from the outside.
    class _NeverCalled:
        used = False

        def execute(self, name, args=None):
            _NeverCalled.used = True
            return ""

    out = LibrarianTool._try_direct_execution(lib, PAYLOAD_DELETE_DE, _NeverCalled())
    assert _NeverCalled.used is False, "the refusal ran a tool before refusing"
    assert out is not None
    assert "cannot delete" in out.lower()
    assert "Nothing was deleted" in out
    assert "do not re-delegate" in out.lower()
    # A refusal is a failure: a workflow step or an automation must not report it as done. It
    # says for good what it cannot do, so nothing in it invites a retry.
    assert out.startswith("Error: I cannot delete")
    from vaf.core.helper_answer import person_text
    assert "main agent" in out and "delegate" not in person_text(out)
    assert "try again" not in out.lower()
    assert "Filesystem Map Answer" not in out     # the incident's canned answer


# ── fs-map fast path: intent words, not path substrings ──────────────────────

def _map_with_docs():
    m = FilesystemMap.__new__(FilesystemMap)
    m.map = {"locations": {
        "documents": {"file_types": {"pdf": 3, "txt": 3, "docx": 0}, "total_files": 16},
        "downloads": {"total_files": 5},
        "videos": {"total_files": 2},
    }}
    return m


def test_paths_and_filenames_never_trigger_folder_stats():
    m = _map_with_docs()
    # The incident class: a PATH containing /Documents/ or a filename mention.
    assert m.query_fast(PAYLOAD_VERIFY) is None
    assert m.query_fast("Open /home/user/Documents/report.html") is None
    assert m.query_fast("Was steht in bericht.pdf?") is None
    # 'mov' must not match 'remove', 'doc' must not match 'docker'.
    assert m.query_fast("remove the entry from the list") is None
    assert m.query_fast("start the docker container") is None


def test_genuine_folder_questions_still_fast_answer():
    m = _map_with_docs()
    out = m.query_fast("How many documents do I have?")
    assert out and "3 PDFs" in out
    assert m.query_fast("Wie viele Dateien sind in Downloads?")
    assert m.query_fast("how many videos are there?")


def test_tool_description_forbids_delete_delegation():
    assert "CANNOT delete" in LibrarianTool.description


# ── answers that say the work was not done ───────────────────────────────────

@pytest.mark.parametrize("task", ["rename the file {missing} to {other}",
                                  "rename file gone7q.pdf to new7q.pdf"])
def test_a_rename_of_a_missing_file_is_a_failure(tmp_path, monkeypatch, task):
    """Both ways to name the file. A workflow step or an automation reads the answer's opening.
    MUTATION: open either answer without "Error:"."""
    from vaf.core.tool_dispatch import tool_call_failed
    import vaf.tools.librarian as librarian
    monkeypatch.setattr(librarian, "is_safe_path", lambda p: (True, p), raising=False)
    monkeypatch.setattr(LibrarianTool, "_extract_path", lambda self, text: tmp_path)
    task = task.format(missing=(tmp_path / "gone7q.pdf").as_posix(),
                       other=(tmp_path / "new7q.pdf").as_posix())
    out = LibrarianTool()._try_direct_execution(task, None)
    assert out.startswith("Error: The file you want to rename does not exist"), out
    assert "gone7q.pdf" in out and tool_call_failed(None, out, content_carrying=True)


def test_a_person_reads_the_error_reports_without_the_advice_to_the_model():
    """MUTATION: return either report as one text."""
    from vaf.core.helper_answer import person_text

    class _Response:
        status_code, text = 500, ""

        def json(self):
            return {"error": {"message": "boom7q", "type": "server"}}
    librarian = LibrarianTool()
    for out in (librarian._format_error_response(_Response(), "count files", [], []),
                librarian._format_connection_error("boom7q", "count files")):
        assert "Main Agent" in out
        shown = person_text(out)
        assert "boom7q" in shown and "count files" in shown
        assert "Main Agent" not in shown and "Available Tools" not in shown, shown
