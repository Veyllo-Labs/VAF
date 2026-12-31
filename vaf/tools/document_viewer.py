# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Two tools for the Web UI document panel:

- document_viewer: Open a document in the Document Viewer (Anhänge list). The file content
  is read and shown in the right-hand attachments list so the user and agent can refer to it.

- document_editor: Open a document in the Document Editor (single-file editor). The file
  opens in the right-hand editor so the user can view and edit it.
"""
import base64
import mimetypes
import os
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname

from vaf.core.config import Config
from vaf.core.work_folder import declared_work_folder
from vaf.tools.base import BaseTool


def _path_from_string(path_str: str) -> Path:
    """Accept a path or file:// URL and return a resolved Path (cross-platform), a relative one
    read against the folder this turn works in."""
    s = (path_str or "").strip()
    if s.lower().startswith("file://"):
        parsed = urlparse(s)
        s = url2pathname(parsed.path)
    return Path(declared_work_folder(), s).resolve()


def _sent_edit_answer(replaced: str, new_text: str, session_id: str) -> str:
    """What an editor tool tells the model once it published its edit: the edit was sent, not
    applied (only a web interface with the chat open applies it), and a credential of this
    chat in the new text reaches the editor masked, as in every copy an observer of the chat
    is given (`forget_secrets.hide`), so the person sees the mask and not the text."""
    answer = (f"Sent the edit to the Document Editor of this chat. It replaces {replaced} "
              "while the chat is open in VAF's web interface; other interfaces show nothing.")
    try:
        from vaf.core.forget_secrets import hide
        masked = hide(new_text, session_id) != new_text
    except Exception:
        masked = False
    if masked:
        answer += (" The new text holds a credential of this chat, so the editor shows it "
                   "masked ([redacted] or the stored credential's name), not as written.")
    return answer


class DocumentViewerTool(BaseTool):
    """
    Open a document in the Document Viewer panel (Anhänge list).
    Use when the user wants to "attach" or "add" a document to the chat so both
    user and agent can see its content in the right panel (list of documents).
    """


    identity_kwargs = ("user_scope_id", "user_role")
    file_access = "read"
    name = "document_viewer"
    category    = "documents"
    permission_level = "read"
    side_effect_class = "none"
    description = """Open a document in the Document Viewer (Anhänge list) so its content is visible in the right panel.
Use when the user asks to "attach", "add to chat", or "show me the content" of a file in the document list.
Pass the full file path. The document appears in the right-hand Document Viewer (attachments list)."""

    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Full path to the file to open in the Document Viewer (e.g. C:\\Users\\...\\report.pdf).",
            }
        },
        "required": ["path"],
    }

    def run(self, **kwargs) -> str:
        path_str = kwargs.get("path") or ""
        if not path_str or not path_str.strip():
            return "Error: path is required."

        path = _path_from_string(path_str)

        # The access decision, ONCE, before anything is read or even probed.
        #
        # It used to be made twice and honoured neither time. `LibrarianTool._read_file`
        # checks and returns "[ERROR] ..." as a STRING, so a refusal was never a control-flow
        # event - execution carried on and opened the same path raw a few lines below, putting
        # the bytes into `new_doc["data"]` and from there into the session and the Web UI. For
        # a blocked file the panel therefore showed the refusal in `content` while `data`
        # carried the real thing. That defeated the STATIC blocks too (`.ssh`, `.env`,
        # `id_rsa`, `~/.vaf`), so it applied to the machine owner and not only to tenants.
        #
        # `walk_allowed` asks `is_safe_path`, the single authority: it answers the static
        # blocks AND the per-user jail (`_librarian_jail_ok`), so entering the jail here and
        # asking once covers both. What it judged is an ENTRY, and the raw bytes below are
        # opened from that entry - checking one string and reading another is the other half
        # of how this class of bug happens.
        #
        # Read mode, and no `user_role`: this tool declares only `user_scope_id`, so a second
        # administrator is jailed to their own tree here. That is restrictive, never
        # permissive, and widening access is not something to bundle into a fix for a leak.
        from vaf.core.path_jail import PathEscape
        from vaf.tools.filesystem import is_missing, walk_allowed

        # The jail is already installed - declared as file_access above, applied around run()
        # by BaseTool on every lane. What stays here is the DECISION. Existence is told only
        # AFTER the path is allowed: answering "not found" for a blocked path still tells the
        # caller whether it exists.
        try:
            entry = walk_allowed(str(path)).start()
            if not entry.is_file:
                return (f"Error: {'File not found' if is_missing(entry) else 'Not a file'}: "
                        f"{entry.path}")
        except PathEscape as e:
            return f"[ERROR] {e}"

        return self._open_in_viewer(entry, user_scope_id=kwargs.get("user_scope_id"))

    def _open_in_viewer(self, entry, *, user_scope_id: str | None = None) -> str:
        """Everything after the access decision, about the judged ``entry`` it was made on.
        Split out so the guard above cannot be stepped past by a later edit that adds a branch.

        The scope travels as a PARAMETER. Reading it from a `kwargs` that no longer exists
        in this scope was the mistake the split introduced, and the call below sits inside
        an `except Exception: pass` - so the NameError would have been swallowed and
        attachment indexing would have stopped SILENTLY instead of failing. Ruff's
        undefined-name gate caught it; no test did."""

        try:
            from vaf.core.agent_events import publish
            from vaf.core.attachment_list import as_stored, document_id, with_ids
            from vaf.core.subagent_ipc import get_current_session_id
            from vaf.core.path_jail import PathEscape, describe_error
            from vaf.core.session import SessionManager, attachments_on_disk, discard_attachments
            from vaf.tools.librarian import LibrarianTool
        except ImportError as e:
            return f"Error: Could not load dependencies: {e}"

        session_id = get_current_session_id()
        if not session_id:
            return "Error: No active session (Document Viewer is only available in the Web UI with an active chat session)."

        try:
            path = Path(entry.path)
            librarian = LibrarianTool()
            # Judges the path again for itself; the raw bytes below come from this entry.
            content = librarian._read_file(path, enable_chunking=True, queue_key=user_scope_id)
        except Exception as e:
            return f"Error: Could not read file: {e}"

        name = path.name
        # No document without its bytes: the text above was read from the path once more, so a
        # refusal here can mean it is another file's.
        try:
            with entry.open() as f:
                raw = f.read()
        except (PathEscape, OSError) as e:
            return f"Error: Could not read file: {describe_error(e)}"
        # The file, not its name, is what can be open already.
        new_doc = {"id": document_id(os.path.realpath(path)), "name": name, "content": content,
                   "path": str(path), "data": base64.b64encode(raw).decode("ascii")}
        mime_type, _ = mimetypes.guess_type(str(path))
        if mime_type:
            new_doc["mimeType"] = mime_type

        written = []
        try:
            session_mgr = SessionManager()
            # On a chat's first turn the file does not exist yet: it is created here, owned
            # by the account the tool runs for, or the account is refused its own new chat.
            session = session_mgr.load_or_new(session_id, user_scope_id=user_scope_id,
                                              name=f"Session {session_id}")
            if not getattr(session, "runtime_state", None):
                session.runtime_state = {}
            sidebar = with_ids(session.runtime_state.get("sidebar_documents"))
            if any(d["id"] == new_doc["id"] or d.get("path") == new_doc["path"] for d in sidebar):
                return f'Document "{name}" is already open in the Document Viewer (Anhänge).'
            # The bytes go to the chat's viewers once. The chat keeps the path, from which an
            # interface that opens it later loads the file (`GET /api/file`, `/as-pdf`).
            others, written = attachments_on_disk(sidebar, session_id, user_scope_id)
            session.runtime_state["sidebar_documents"] = [*others, as_stored(new_doc)]
            session_mgr.save(session, sync_state=False)
        except Exception as e:
            discard_attachments(written)
            return f"Error: Could not save to session: {e}"

        if bool(Config.get("attachment_rag_enabled", False)):
            try:
                from vaf.memory.attachment_rag import index_session_attachments_sync
                index_session_attachments_sync(
                    session_id=session_id,
                    user_scope_id=user_scope_id,
                    documents=[*others, new_doc],
                )
            except Exception:
                pass

        # The chat's attachment list as stored, the new document with its bytes; the event's
        # copy is masked, the stored one not.
        publish(None, "sidebar_documents_set", {
            "contents": [*map(as_stored, others), new_doc]}, session_id=session_id)

        return f"Document \"{name}\" has been opened in the Document Viewer (Anhänge). The user can see it in the right panel."


class DocumentEditorTool(BaseTool):
    """
    Open a document in the Document Editor panel (single-file editor).
    Use when the user asks to "open" or "edit" a document in the editor.
    """


    identity_kwargs = ("user_role", "user_scope_id")
    name = "document_editor"
    category    = "documents"
    permission_level = "read"
    side_effect_class = "none"
    description = """Open a document in the Document Editor panel so the user can view and edit it.
Use when the user asks to "open", "show in editor", or "edit" a document.
Pass the full file path. The document opens in the right-hand Document Editor (single-file editor).
An Excel workbook (.xlsx, .xlsm) opens in the spreadsheet editor; to change it yourself use edit_spreadsheet."""

    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Full path to the file to open in the Document Editor (e.g. C:\\Users\\...\\report.docx).",
            }
        },
        "required": ["path"],
    }

    # NO access check here that decides what is served, and that is deliberate rather than an
    # oversight. This tool never reads the file - it hands a path to the Web UI, which fetches
    # it through `GET /api/file`, and THAT is where the decision is made: four allowed roots
    # (documents, downloads, the data dir, the VAF output dir) with a 403 otherwise, plus the
    # caller's own file jail (`jail_allows`) on top.
    #
    # The one thing this tool tells by itself is whether the path exists. So it asks the same
    # `jail_allows` first and answers alike for a file that is there and one that is not.
    #
    # What that means for anyone editing the endpoint: this tool's safety lives in
    # `vaf/harness/web_server.py`, in a file nobody would connect to it. Widening that
    # allowlist - `Platform.home()` above all - turns this from harmless into a leak.
    # Pinned by tests/test_api_file_allowed_roots.py, which exists for that reason.
    def run(self, **kwargs) -> str:
        path_str = kwargs.get("path") or ""
        if not path_str or not path_str.strip():
            return "Error: path is required."

        path = _path_from_string(path_str)
        from vaf.tools.filesystem import jail_allows
        if not jail_allows(path, user_scope_id=kwargs.get("user_scope_id"),
                           user_role=kwargs.get("user_role"), mode="read"):
            return "Error: this path is outside your own data, so it was not opened."
        if not path.exists():
            return f"Error: File not found: {path}"
        if not path.is_file():
            return f"Error: Not a file: {path}"

        from vaf.core.agent_events import announce_document
        from vaf.core.subagent_ipc import get_current_session_id

        session_id = get_current_session_id()
        if not session_id:
            return "Error: No active session (Document Editor is only available in the Web UI with an active chat session)."

        # Never raises: the document is announced to whoever listens (VAF's web interface
        # opens it; a terminal shows nothing).
        announce_document(session_id, str(path), title=path.name)

        # Reports what this tool DID, not what came of it. The fetch can still be
        # refused by /api/file, nobody may have the chat open, and claiming success for
        # something that cannot happen is a false statement in the model's context - the
        # same shape as a cosmetic refusal, one level up, in the conversation instead of
        # the filesystem.
        if path.suffix.lower() in (".xlsx", ".xlsm"):
            # The web UI routes a workbook to its grid editor, where the person edits cells;
            # the unsaved edits there are not shown to the agent.
            return (f'Announced "{path.name}" to this chat. VAF\'s web interface can open it '
                    "in the spreadsheet editor, where the user edits its cells, while the chat "
                    "is open there and if the file lies where the web interface may read it; "
                    "other interfaces show nothing.")
        return (f'Announced "{path.name}" to this chat. VAF\'s web interface can open it in '
                "the Document Editor while the chat is open there and if the file lies where "
                "the web interface may read it; other interfaces show nothing.")


class ReplaceEditorSelectionTool(BaseTool):
    """
    Replace the text of a marked selection in the Document Editor.
    Use when the user has marked a region (e.g. placeholder) and asked you to fill or edit it.
    selection_index is 0-based: 0 = first marked region, 1 = second, etc.
    """


    identity_kwargs = ("user_scope_id",)
    name = "replace_editor_selection"
    category    = "documents"
    permission_level = "write"
    side_effect_class = "reversible"
    description = """Replace the text at a marked selection in the Document Editor.
Use when the user has marked a region in the editor (e.g. a placeholder like [NAME] or a sentence) and asked you to fill or edit it.
selection_index: 0 = first marked region, 1 = second, etc. (order matches the chips shown in the prompt).
new_text: the exact text to put in place of the marked region."""

    parameters = {
        "type": "object",
        "properties": {
            "selection_index": {
                "type": "integer",
                "description": "Zero-based index of the marked selection (0 = first, 1 = second, ...).",
            },
            "new_text": {
                "type": "string",
                "description": "The text to replace the marked region with.",
            },
        },
        "required": ["selection_index", "new_text"],
    }

    def run(self, **kwargs) -> str:
        selection_index = kwargs.get("selection_index", 0)
        new_text = kwargs.get("new_text") or ""
        try:
            from vaf.core.agent_events import publish
            from vaf.core.subagent_ipc import get_current_session_id
            from vaf.core.session import SessionManager
        except ImportError as e:
            return f"Error: Could not load dependencies: {e}"

        session_id = get_current_session_id()
        if not session_id:
            return "Error: No active session (replace in editor is only available in the Web UI with an active chat session)."

        if selection_index < 0:
            return "Error: selection_index must be >= 0."

        start, end = None, None
        try:
            session_mgr = SessionManager()
            session = session_mgr.load(session_id)
            selections = (getattr(session, "runtime_state", None) or {}).get("editor_selections") or []
            if 0 <= selection_index < len(selections):
                s = selections[selection_index]
                if isinstance(s, dict):
                    start = s.get("start")
                    end = s.get("end")
        except Exception:
            pass

        if not isinstance(start, int) or not isinstance(end, int) or end < start:
            return (
                f"Error: The marked editor selection {selection_index} is not available anymore. "
                "Please mark the text again and retry."
            )

        publish(None, "editor_apply_edit", {"selectionIndex": selection_index,
                                            "newText": new_text, "start": start, "end": end},
                session_id=session_id)

        # What was done is a message to the chat, not the edit itself: only a web interface
        # with this chat open applies it.
        return _sent_edit_answer("the marked region", new_text, session_id)


class ReplaceEditorTextTool(BaseTool):
    """
    Replace an exact text range in the open Document Editor without requiring a marked selection.
    Use when the user refers to a specific sentence/paragraph in the open document but has not
    marked it manually in the editor.
    """

    name = "replace_editor_text"
    category    = "documents"
    permission_level = "write"
    side_effect_class = "reversible"
    description = """Replace an exact text snippet in the open Document Editor without requiring a marked selection.
Use when the user asks to rewrite or replace a specific sentence/paragraph in the currently open editor document.
old_text must be an exact snippet from the current editor document. If it appears multiple times, use occurrence_index to choose which match to replace."""

    parameters = {
        "type": "object",
        "properties": {
            "old_text": {
                "type": "string",
                "description": "Exact text snippet to replace in the open editor document.",
            },
            "new_text": {
                "type": "string",
                "description": "Replacement text.",
            },
            "occurrence_index": {
                "type": "integer",
                "description": "Zero-based occurrence index when old_text appears multiple times. Default: 0.",
            },
        },
        "required": ["old_text", "new_text"],
    }

    def run(self, **kwargs) -> str:
        old_text = (kwargs.get("old_text") or "").strip()
        new_text = kwargs.get("new_text") or ""
        occurrence_index = kwargs.get("occurrence_index", 0)

        try:
            from vaf.core.agent_events import publish
            from vaf.core.subagent_ipc import get_current_session_id
            from vaf.core.session import SessionManager
        except ImportError as e:
            return f"Error: Could not load dependencies: {e}"

        session_id = get_current_session_id()
        if not session_id:
            return "Error: No active session (replace in editor is only available in the Web UI with an active chat session)."

        if not old_text:
            return "Error: old_text is required."
        if occurrence_index < 0:
            return "Error: occurrence_index must be >= 0."

        try:
            session_mgr = SessionManager()
            session = session_mgr.load(session_id)
            runtime_state = getattr(session, "runtime_state", None) or {}
            editor_doc = runtime_state.get("editor_document") or {}
            editor_content = editor_doc.get("content") or ""
        except Exception as e:
            return f"Error: Could not load current editor document: {e}"

        if not editor_content:
            return "Error: No current Document Editor content is available for this session."

        matches = []
        search_start = 0
        while True:
            index = editor_content.find(old_text, search_start)
            if index < 0:
                break
            matches.append(index)
            search_start = index + max(len(old_text), 1)

        if not matches:
            return "Error: old_text was not found in the current editor document."

        if occurrence_index >= len(matches):
            return f"Error: occurrence_index {occurrence_index} is out of range. Found {len(matches)} matching occurrence(s)."

        start = matches[occurrence_index]
        end = start + len(old_text)

        publish(None, "editor_apply_edit", {"selectionIndex": -1, "newText": new_text,
                                            "start": start, "end": end},
                session_id=session_id)

        preview = old_text if len(old_text) <= 120 else old_text[:117] + "..."
        return _sent_edit_answer(f'the matching text "{preview}"', new_text, session_id)
