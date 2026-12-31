# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
learn_attached_knowledge: persist knowledge from ephemeral attachment lane
into long-term memory (type=knowledge).
"""

from __future__ import annotations

import re
from typing import Any, List, Tuple

from vaf.tools.base import BaseTool
from vaf.memory.attachment_rag import read_session_attachments_sync
from vaf.tools.learn_document import _normalize_doc_tag, _clean_title

_PAGE_MARKER_RE = re.compile(r"^---\s*Page\s+(\d+)\s*---\s*$", re.MULTILINE)
_MAX_PAGE_CHARS = 4000  # per-page content cap sent to the vector store


def _split_by_pages(content: str) -> List[Tuple[int, str]]:
    matches = list(_PAGE_MARKER_RE.finditer(content))
    if len(matches) < 2:
        return []
    pages: List[Tuple[int, str]] = []
    for i, m in enumerate(matches):
        page_num = int(m.group(1))
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(content)
        text = content[start:end].strip()
        if text:
            if len(text) > _MAX_PAGE_CHARS:
                text = text[:_MAX_PAGE_CHARS].rstrip() + "\n... [truncated]"
            pages.append((page_num, text))
    return pages



def _drive_transfer(make_transfer) -> "int | str":
    """Run the transfer coroutine ``make_transfer()`` from sync code, exactly once: the number
    of memories created, or the error text for the caller.

    Whether a loop already runs is asked BEFORE the transfer starts. Catching the RuntimeError
    of ``asyncio.run`` to find out would also catch one the transfer raised itself (the
    database layer, the memory guard) after it had stored some documents, and run it a second
    time: duplicate memories from an irreversible tool. Inside a running loop the transfer
    gets a loop of its own on a worker in this call's context (``run_on_worker``), so its
    model calls keep the caller's lane, account and background run.
    """
    import asyncio
    import concurrent.futures as _cf
    try:
        asyncio.get_running_loop()
        in_loop = True
    except RuntimeError:
        in_loop = False
    try:
        if not in_loop:
            return int(asyncio.run(make_transfer()) or 0)
        from vaf.core.bounded_run import run_on_worker
        try:
            return int(run_on_worker(lambda: asyncio.run(make_transfer()), timeout=30,
                                     label="learn-attached") or 0)
        except _cf.TimeoutError:
            return "Error: Timed out while transferring attachment knowledge."
    except Exception as e:
        return f"Error: Failed to transfer attachment knowledge: {e}"


class LearnAttachedKnowledgeTool(BaseTool):
    name = "learn_attached_knowledge"
    category    = "memory"
    identity_kwargs = ("user_scope_id", "user_role", "session_id", "request_origin")
    permission_level = "write"
    side_effect_class = "irreversible"
    description = (
        "Persist knowledge from currently attached Web UI documents into long-term memory. "
        "This requires explicit confirmation via confirm_learn=true. "
        "Use when the user says to remember/learn knowledge from current attachments for future chats."
    )
    parameters = {
        "type": "object",
        "properties": {
            "confirm_learn": {"type": "boolean", "description": "Must be true to confirm long-term learning from attached documents."},
            "title": {"type": "string", "description": "Optional title prefix for created knowledge memories."},
            "tags": {"type": "array", "items": {"type": "string"}, "description": "Optional additional tags for created memories."},
            "max_items": {"type": "integer", "description": "Maximum number of attachment-derived memories to create (default 3, max 10)."},
        },
        "required": ["confirm_learn"],
    }

    def run(self, **kwargs) -> str:
        confirm_learn = bool(kwargs.get("confirm_learn", False))
        if not confirm_learn:
            return (
                "Blocked: learning attachment knowledge into long-term memory requires explicit confirmation. "
                "Ask the user for confirmation, then call learn_attached_knowledge(confirm_learn=true)."
            )

        session_id = (kwargs.get("session_id") or "").strip()
        if not session_id:
            try:
                from vaf.core.subagent_ipc import get_current_session_id
                session_id = (get_current_session_id() or "").strip()
            except Exception:
                session_id = ""

        if not session_id:
            return "Error: No active session found. This tool needs a current Web UI session with attached documents."

        from vaf.tools.learn_job import learn_scope
        try:
            user_scope_id = learn_scope(kwargs.get("user_scope_id"), kwargs.get("user_role"))
        except ValueError as e:
            return f"Error: {e}"

        # Who asked, when it was another agent: every memory made here carries it.
        request_origin = kwargs.get("request_origin") or None

        max_items = int(kwargs.get("max_items", 3) or 3)
        max_items = max(1, min(10, max_items))
        title_prefix = (kwargs.get("title") or "Attachment knowledge").strip()
        tags: List[str] = [str(t).strip().lower() for t in (kwargs.get("tags") or []) if str(t).strip()]
        tags = list(dict.fromkeys(tags))[:10]

        # PREFERRED: attachments persisted with a REAL file path delegate to the
        # SAME batched learn job as learn_document. The sidebar `content` is the
        # librarian's PREVIEW (first 50 pages, capped characters) - structurally
        # the wrong input for learning a large document; the persisted file is
        # the whole document, and the job learns all of it with progress,
        # resume, and honest reporting.
        entries = []
        _persisted = []
        try:
            from vaf.core.session import SessionManager
            _session = SessionManager().load(session_id)
            _docs = (getattr(_session, "runtime_state", None) or {}).get("sidebar_documents") or []
            import os as _os
            for _d in _docs[:max_items]:
                _name = str((_d or {}).get("name") or "Attachment")
                _path = str((_d or {}).get("path") or "")
                _content = str((_d or {}).get("content") or "").strip()
                if _path and _os.path.isfile(_path):
                    _persisted.append({"name": _name, "path": _path})
                elif _content:
                    entries.append({"attachment_name": _name, "content": _content})
        except Exception:
            entries = []
            _persisted = []

        if _persisted:
            from vaf.tools.learn_document import LearnDocumentTool
            replies = []
            for _pd in _persisted:
                replies.append(LearnDocumentTool().run(
                    path=_pd["path"],
                    document_title=_clean_title(_pd["name"]),
                    # The account as it came: learn_document judges the file for it.
                    user_scope_id=kwargs.get("user_scope_id"),
                    user_role=kwargs.get("user_role"),
                    session_id=session_id,
                    request_origin=request_origin,
                    _agent=kwargs.get("_agent"),
                ))
            if not entries:
                return "\n".join(replies)
            # Pathless remainder: preview-learn below, delegated replies ride along.
            _delegated_msgs = replies
        else:
            _delegated_msgs = []
        if not entries:
            # Fallback to the attachment lane (full docs in safe mode; section rows in vector mode).
            entries = read_session_attachments_sync(session_id=session_id, user_scope_id=user_scope_id, limit=max_items)
        if not entries:
            return "No attached-document knowledge found for the current session."

        agent = kwargs.get("_agent")
        generate_fn = None
        if agent is not None:
            if hasattr(agent, "_generate_for_document_extraction"):
                generate_fn = agent._generate_for_document_extraction
            elif hasattr(agent, "_generate_for_compaction"):
                def generate_fn(prompt: str) -> str:
                    return agent._generate_for_compaction(prompt)

        def _emit_cursor(phase: str, **kw) -> None:
            from vaf.core.agent_events import publish
            publish(None, "cursor_animation", {"phase": phase, **kw}, session_id=session_id)

        # Animate the whole learning duration: the document analysis below is the slow part, so emit
        # one "start" up front (and "end" at the very end). The front-end walks all rendered PDF pages
        # on a 2s loop; total is a best-effort fallback (the front-end prefers the real page count).
        _anim_total = 1
        for _e in entries[:max_items]:
            _ep = _split_by_pages(str(_e.get("content") or ""))
            _anim_total = max(_anim_total, len(_ep) if _ep else 1)
        _emit_cursor("start", total=_anim_total)

        from vaf.memory.database import get_db
        from vaf.tools.learn_document import ingest_document_knowledge

        async def _transfer() -> int:
            created = 0
            async with get_db(user_scope_id=str(user_scope_id) if user_scope_id else None) as db:
                for idx, entry in enumerate(entries[:max_items], 1):
                    att_name = str(entry.get("attachment_name") or f"Attachment {idx}")
                    content = str(entry.get("content") or "").strip()
                    if not content:
                        continue
                    res = await ingest_document_knowledge(
                        db,
                        content_markdown=content,
                        doc_title=_clean_title(att_name),
                        doc_tag=_normalize_doc_tag(_clean_title(att_name)),
                        source="attachment_transfer",
                        mem_type="document",
                        generate_fn=generate_fn,
                        user_scope_id=user_scope_id,
                        extra_tags=tags,
                        attachment_name=att_name,
                        session_id=session_id,
                        request_origin=request_origin,
                    )
                    created += int(res.get("created", 0))
            _emit_cursor("end")
            return created

        created_count = _drive_transfer(_transfer)
        if isinstance(created_count, str):
            return created_count

        prefix = ("\n".join(_delegated_msgs) + "\n") if _delegated_msgs else ""
        if created_count <= 0:
            return prefix + "No knowledge memories were created (attachments may be empty or unavailable)."
        return prefix + (
            f"Learned {created_count} knowledge memor"
            f"{'y' if created_count == 1 else 'ies'} from the attachment PREVIEW "
            f"(the stored extract, which covers at most the first pages of a large "
            f"document) - these attachments carry no persisted file; re-attach them "
            f"to learn them fully."
        )
