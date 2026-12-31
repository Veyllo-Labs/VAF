# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The batched document-learn job: whole documents, batch by batch, honestly.

One learn run over a 1000-page PDF is ~1000 sequential LLM calls - it can never
fit one bounded tool call, and the old shape (extract everything, cap silently
at 200 pages / 40 sections, one giant DB transaction, report success) learned
3.9% of the document and told nobody. This module is the replacement:

- **Batches of `learn_batch_pages` pages** (default 10). Each batch extracts its
  page range only (`extract_pdf_markdown(first_page=..., max_pages=...)` streams
  and closes pages, so peak memory is batch-sized), ingests with a globally
  monotonic `section_offset`, commits in ITS OWN transaction (`get_db` per
  batch - a crash loses at most one batch, not 780 rolled-back sections), and
  records itself in the LearnLedger AFTER the commit.
- **Resume is idempotent.** A new run over the same (doc_tag, user) loads the
  ledger, refuses on a source-checksum mismatch (unless `force_relearn`),
  soft-deletes any crash orphans past the ledger's cut line
  (`delete_document_sections`), and continues at the first batch not recorded
  as done.
- **Progress is data**: `set_run_progress(done, total)` rides the child's
  heartbeat to the IPC record (the TUI TasksLine renders it for free), and a
  `learn_state` frame goes to the Web UI via the subprocess-capable
  StatePublisher lane. Frame keys are ints and plain strings ONLY, and none of
  SubAgentStreamUpdate's typed field names - `progress` there is Optional[int],
  and a string in it is a silent ValidationError that kills the run's whole
  bridge stream.
- **Every remaining limit is NAMED.** A firing `learn_max_sections` cap ends
  the run with status `capped` and a message carrying the key and the resume
  hint; pages with no extractable text are listed, not silently absorbed.

Two lanes share `_learn_batches`:
- the child process (`run_learn_job`, dispatched as `learn_agent`), where the
  120s tool budget does not exist and cancellation is a flag file;
- the sync in-process fallback in learn_document (`max_batches=1`): one honest
  batch per call inside the tool budget, cancellation via
  `bounded_run.cancel_requested`. Repeated calls genuinely finish a document.

The document is judged at every read, for the account it is learned for: the job
installs that account's file jail (the tool's own call has it already) and each
read goes through `vaf.tools.filesystem.open_stored`, which opens the file it
judged. `learn_scope` is the one reading of whose document it is.

NAMED BOUNDARY: the document is opened once for the checksum and the page count
and once per batch, not held for the whole job: Windows deletes no open file, and
a chat or a document that is removed must go. A document its account replaces
during a job is read as it is then; every batch is judged again.
NAMED BOUNDARY: the account and the role are those the job started with.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from vaf.core.helper_answer import helper_answer
from vaf.core.learn_ledger import LearnBatch, LearnLedger, file_sha256

# Cancel flag files: one writer (the WS cancel handler), one reader (the job).
# Deliberately NOT a field on the IPC task record - the heartbeat rewrites that
# record every 3 seconds and its guard degrades to an unlocked read-modify-write
# under contention, so a second writer there is the lost-update failure mode.
_CANCEL_DIR = ("subagent_queue", "learn_cancel")


def learn_scope(raw, role=None):
    """The account a document is learned for, as the UUID it is stored under, or None for no
    account (``None`` or ``""``: the unscoped machine owner). The owner's configured scope may
    be no UUID; that is None as well. Any other value that is no UUID is ``ValueError``, so
    nothing is stored for an account nobody can name. So is no account with a ``role`` that is
    not an administrator's: no account reads as the machine owner, and that role says it is
    somebody else.

    For what is stored only: the file jail and the child take the scope as it came, because
    `is_admin_identity` compares the owner's as text."""
    from vaf.core.config import get_local_admin_scope_id, is_admin_identity
    from vaf.core.identity_binding import parse_user_scope
    refusal = "Nothing was learned: the account this document would be stored for is not valid."
    if raw is None or raw == "":
        if str(role or "").strip() and not is_admin_identity(role, None):
            raise ValueError(refusal)
        return None
    try:
        return parse_user_scope(raw)
    except ValueError:
        if str(raw) == get_local_admin_scope_id():
            return None
        raise ValueError(refusal) from None


def cancel_flag_path(task_id: str) -> Path:
    from vaf.core.platform import Platform
    d = Path(Platform.vaf_dir()).joinpath(*_CANCEL_DIR)
    d.mkdir(parents=True, exist_ok=True)
    return d / str(task_id)


@dataclass
class LearnJobSpec:
    """The machine-readable job spec (travels as the task's stored
    text, `SubAgentIPC.store_task_payload`). Identity (scope/role/session)
    crosses in the child ENV, the coder pattern."""
    path: str
    document_title: Optional[str] = None
    doc_tag: str = ""
    resume: bool = True
    force_relearn: bool = False
    # The memory lane the sections land in: the owner's long-term lane, or the Front
    # Office knowledge (`vaf.memory.lanes.FRONT_OFFICE_SOURCE`) a contact's turn reads.
    source: str = "learn_document"
    # Who wrote the request the learning was started on, when that was another agent
    # (BaseTool identity key "request_origin"): every stored row carries it as
    # `metadata.origin`, so it is read back fenced (vaf/core/agent_origin.py).
    request_origin: Optional[str] = None
    # The `id` of the chat attachment this learns, when it was started for one: the
    # learn_state frames name it, because two attachments can have one name and the
    # frames' `docName` is a title, not the file name.
    document_id: str = ""

    def to_json(self) -> str:
        return json.dumps({
            "path": self.path, "document_title": self.document_title,
            "doc_tag": self.doc_tag, "resume": bool(self.resume),
            "force_relearn": bool(self.force_relearn), "source": self.source,
            "request_origin": self.request_origin, "document_id": self.document_id,
        })

    @classmethod
    def from_json(cls, raw: str) -> "LearnJobSpec":
        d = json.loads(raw)
        return cls(path=str(d.get("path") or ""),
                   document_title=d.get("document_title"),
                   doc_tag=str(d.get("doc_tag") or ""),
                   resume=bool(d.get("resume", True)),
                   force_relearn=bool(d.get("force_relearn", False)),
                   source=str(d.get("source") or "learn_document"),
                   request_origin=(str(d["request_origin"]) if d.get("request_origin") else None),
                   document_id=str(d.get("document_id") or ""))


@dataclass
class LearnOutcome:
    """What one _learn_batches run achieved - the honest numbers the completion
    message is built from."""
    status: str                  # complete | partial | stopped | capped | failed | refused
    doc_tag: str = ""
    doc_title: str = ""
    total_pages: int = 0
    pages_learned: int = 0
    sections_stored: int = 0     # ledger.section_count after the run
    batches_done: int = 0
    batches_total: int = 0
    empty_page_ranges: List[List[int]] = field(default_factory=list)
    sections_skipped_toc: int = 0
    error: str = ""

    def message(self) -> str:
        """The completion text. Explicit numbers: the runner drain feeds this
        through a model turn, so the facts must survive a relay. The call that goes on with
        an unfinished document is for the model alone (`helper_answer`)."""
        t = self.doc_title or self.doc_tag
        if self.status == "refused":
            return self.error
        if self.status == "failed":
            if not self.batches_total:
                where = "before the first batch"
            elif self.batches_done < self.batches_total:
                where = f"at batch {self.batches_done + 1} of {self.batches_total}"
            else:
                where = ("while finishing, after its only batch" if self.batches_total == 1
                         else f"while finishing, after all {self.batches_total} batches")
            base = f'Learning "{t}" failed {where}: {self.error}'
            resume = f'resume with learn_document(path="{self._path_hint}").'
            if not self.sections_stored:
                return helper_answer(base, (f" {resume}", ""))
            return helper_answer(
                f"{base} {self.sections_stored} section(s) covering ~{self.pages_learned} "
                "page(s) are already stored and will be kept", (f" - {resume}", "."))
        parts = [f'Learned "{t}" into long-term memory:']
        if self.status == "complete":
            parts.append(f"{self.pages_learned} of {self.total_pages} page(s),")
        else:
            parts.append(f"{self.pages_learned} of {self.total_pages} page(s) so far,")
        parts.append(f"{self.sections_stored} section(s), stored under tag {self.doc_tag}.")
        if self.empty_page_ranges:
            ranges = ", ".join(f"{a}-{b}" if a != b else str(a)
                               for a, b in self.empty_page_ranges)
            parts.append(f"Pages {ranges} had no extractable text.")
        if self.sections_skipped_toc:
            parts.append(f"Skipped {self.sections_skipped_toc} "
                         "table-of-contents section(s).")
        if self.status == "capped":
            return helper_answer(
                " ".join(parts), " Stopped at the configured limit learn_max_sections",
                (" - raise the key "
                 f'or re-run learn_document(path="{self._path_hint}") after raising it '
                 "to continue where it stopped.", ". Raise it to learn the rest."))
        elif self.status == "stopped":
            return helper_answer(
                " ".join(parts),
                f" Stopped by you at batch {self.batches_done} of {self.batches_total}",
                (f' - resume with learn_document(path="{self._path_hint}").', "."))
        return " ".join(parts)

    _path_hint: str = ""


async def find_completed_learn(content_sha256: str, user_scope_id, source: Optional[str] = None):
    """The durable already-learned lookup, keyed on CONTENT.

    The ledger dies on completion (the document_index root is the durable
    record), so re-learn protection must ask the root: same checksum + status
    complete means this exact document is already in long-term memory - even
    under a different filename (every upload persists under a fresh
    timestamped name, so a path or tag comparison would miss the duplicate).
    Returns {doc_title, doc_tag, sections, total_pages} or None. `source` names one lane;
    without it the lookup covers the owner's own lanes and leaves the Front Office
    knowledge out: the same file learned for the owner and for the Front Office are two
    documents, not a duplicate.
    """
    from sqlalchemy import and_, select
    from vaf.memory.database import get_db
    from vaf.memory.models import Memory

    conditions = [
        Memory.is_deleted == False,  # noqa: E712
        Memory.meta["type"].as_string() == "document_index",
        Memory.meta["content_sha256"].as_string() == content_sha256,
        Memory.meta["learn_status"].as_string() == "complete",
    ]
    from sqlalchemy import or_
    from vaf.memory.lanes import FRONT_OFFICE_SOURCE
    if source:
        conditions.append(Memory.meta["source"].as_string() == source)
    else:
        conditions.append(or_(Memory.meta["source"].as_string().is_(None),
                              Memory.meta["source"].as_string() != FRONT_OFFICE_SOURCE))
    if user_scope_id is not None:
        conditions.append(Memory.user_scope_id == user_scope_id)
    async with get_db(user_scope_id=user_scope_id) as db:
        root = (await db.execute(select(Memory).where(and_(*conditions)))).scalars().first()
        if root is None:
            return None
        meta = dict(root.meta or {})
    return {
        "doc_title": str(meta.get("title") or ""),
        "doc_tag": str(meta.get("doc_tag") or ""),
        "sections": int(meta.get("page_count") or 0),
        "total_pages": int(meta.get("total_pages") or 0),
    }


def _probe_document(fh, is_pdf: bool) -> int:
    """The pages of the open document. A PDF probe reads ZERO pages (max_pages=0
    slices empty) but still reports the true total."""
    if not is_pdf:
        return 1
    from vaf.core.pdf_extract import extract_pdf_markdown
    res = extract_pdf_markdown(fh, max_pages=0, ocr_fallback=False,
                               cancel=lambda: False)
    return int(res.get("total_pages") or 0)


def _extract_batch(fh, first_page: int, pages: int, is_pdf: bool,
                   cancel: Callable[[], bool]):
    """(markdown, ocr_unavailable_reason) for one batch's page range of the open document."""
    if is_pdf:
        from vaf.core.pdf_extract import extract_pdf_markdown
        res = extract_pdf_markdown(fh, max_pages=pages, ocr_fallback=True,
                                   first_page=first_page, cancel=cancel)
        return res.get("markdown") or "", res.get("ocr_unavailable_reason") or ""
    return io.TextIOWrapper(fh, encoding="utf-8", errors="replace").read(), ""


async def _collect_section_titles(db, doc_tag: str, user_scope_id) -> List[str]:
    """The stored section context summaries (meta.title) for doc_tag - the
    finalize summary is built from THESE so it covers batches of earlier runs
    too (their in-memory contexts are gone after a resume)."""
    from sqlalchemy import select, and_
    from vaf.memory.models import Memory
    conditions = [
        Memory.is_deleted == False,  # noqa: E712
        Memory.meta["doc_tag"].as_string() == doc_tag,
        Memory.meta["type"].as_string() != "document_index",
    ]
    if user_scope_id is not None:
        conditions.append(Memory.user_scope_id == user_scope_id)
    rows = (await db.execute(select(Memory).where(and_(*conditions)))).scalars().all()
    titles = []
    for m in rows:
        t = (m.meta or {}).get("title")
        if t:
            titles.append(str(t))
    return titles


def _count(outcome: LearnOutcome, ledger: LearnLedger) -> None:
    """What the ledger holds now, into the outcome: batches of earlier runs included."""
    done = [b for b in ledger.batches if b.status == "done"]
    outcome.total_pages = ledger.total_pages
    outcome.batches_done = len(done)
    outcome.batches_total = ledger.total_batches
    outcome.sections_stored = ledger.section_count
    outcome.pages_learned = sum(b.pages for b in done)
    outcome.empty_page_ranges = [list(r) for r in ledger.empty_page_ranges]
    outcome.sections_skipped_toc = ledger.toc_skipped


def _learn_batches(
    spec: LearnJobSpec,
    *,
    generate_fn: Callable[[str], str],
    user_scope_id,
    session_id: Optional[str],
    progress_cb: Optional[Callable[[int, int], None]] = None,
    cancel_cb: Optional[Callable[[], bool]] = None,
    max_batches: Optional[int] = None,
    open_document: Optional[Callable[[Path], Any]] = None,
) -> LearnOutcome:
    """Run (or continue) one document's batched learn. Shared by the child and
    the sync one-batch fallback; never raises - failures become the outcome.

    `open_document` gives the document as an open binary file, asked at every read; the
    default is `open_stored`, which judges the path for the file jail in force. The caller
    installs that jail: a second one in here would not know the role and lock out an
    administrator whose scope is not the owner's.

    ONE event loop for the WHOLE job (this wrapper's single asyncio.run), so
    the job keeps one connection pool instead of reconnecting per batch (on the
    main thread; the daemon-thread lane has an engine without a pool). When
    this ran one asyncio.run per batch, batch 1 committed and batch 2 died on
    the cached engine of the first loop ("got Future attached to a different
    loop", first live run); the main-thread engine now follows the running loop
    (vaf/memory/database.py), so that failure is gone, but a new loop per batch
    would still mean a new pool per batch. Per-batch COMMITS are unaffected:
    they come from the per-batch get_db context, not from the loop.
    """
    return asyncio.run(_learn_batches_async(
        spec,
        generate_fn=generate_fn,
        user_scope_id=user_scope_id,
        session_id=session_id,
        progress_cb=progress_cb,
        cancel_cb=cancel_cb,
        max_batches=max_batches,
        open_document=open_document,
    ))


async def _learn_batches_async(
    spec: LearnJobSpec,
    *,
    generate_fn: Callable[[str], str],
    user_scope_id,
    session_id: Optional[str],
    progress_cb: Optional[Callable[[int, int], None]] = None,
    cancel_cb: Optional[Callable[[], bool]] = None,
    max_batches: Optional[int] = None,
    open_document: Optional[Callable[[Path], Any]] = None,
) -> LearnOutcome:
    from vaf.core.config import Config
    from vaf.core.path_jail import PathEscape
    from vaf.tools.learn_document import (
        _clean_title,
        _normalize_doc_tag,
        ingest_document_knowledge,
    )

    if open_document is None:
        from vaf.tools.filesystem import open_stored as open_document

    path = Path(spec.path)
    is_pdf = path.suffix.lower() == ".pdf"
    cancel = cancel_cb or (lambda: False)
    progress = progress_cb or (lambda done, total: None)
    doc_title = _clean_title(spec.document_title or path.stem or "document")
    doc_tag = spec.doc_tag or _normalize_doc_tag(doc_title)

    outcome = LearnOutcome(status="failed", doc_tag=doc_tag, doc_title=doc_title)
    outcome._path_hint = str(path)
    ledger = None
    try:
        # Before the ledger and before force_relearn removes anything: a refused document
        # changes nothing of what is stored.
        try:
            with open_document(path) as fh:
                sha = file_sha256(fh)
                total_pages = _probe_document(fh, is_pdf)
        except PathEscape as e:
            outcome.status = "refused"
            outcome.error = f'"{doc_title}" was not learned: {e}'
            return outcome
        if total_pages <= 0:
            outcome.error = "the document has no pages"
            return outcome
        batch_pages = max(2, min(100, int(Config.get("learn_batch_pages", 10) or 10)))
        if not is_pdf:
            batch_pages = 1  # txt/md: one batch, whole file
        total_batches = max(1, (total_pages + batch_pages - 1) // batch_pages)
        max_sections = int(Config.get("learn_max_sections", 0) or 0)

        # ── Ledger: fresh, resume, or refuse ────────────────────────────────
        ledger = LearnLedger.load(doc_tag, str(user_scope_id or ""),
                                  to_write=True) if spec.resume else None
        if ledger and ledger.content_sha256 != sha:
            if not spec.force_relearn:
                outcome.status = "refused"
                outcome.error = (
                    f'The file at {path} changed since it was last learned '
                    f"(checksum mismatch). Pass force_relearn=true to relearn it "
                    f"from scratch, or keep the stored knowledge as it is.")
                return outcome
            ledger = None
        if spec.force_relearn:
            # Relearn from scratch: soft-delete the old sections + root, fresh ledger.
            from vaf.memory.database import get_db
            from vaf.memory.rag import RagPipeline
            async with get_db(user_scope_id=user_scope_id) as db:
                await RagPipeline(db).delete_by_tag(doc_tag, soft=True,
                                                    user_scope_id=user_scope_id)
            if ledger:
                ledger.delete()
            ledger = None
        if ledger is None and not spec.force_relearn:
            # No run in flight: refuse a byte-identical document that is
            # already fully learned (the button and the tool both land here).
            # Best-effort: if the lookup cannot answer (DB down), the learn
            # proceeds and the ingest path reports the real problem honestly
            # - failing HERE would wear the lookup's error as the outcome.
            try:
                from vaf.memory.lanes import FRONT_OFFICE_SOURCE
                if (spec.source or "learn_document") == FRONT_OFFICE_SOURCE:
                    done = await find_completed_learn(sha, user_scope_id, source=FRONT_OFFICE_SOURCE)
                else:
                    done = await find_completed_learn(sha, user_scope_id)
            except Exception:
                done = None
            if done:
                outcome.status = "refused"
                t = done["doc_title"] or doc_title
                outcome.error = (
                    f'"{t}" is already learned: {done["total_pages"]} page(s), '
                    f'{done["sections"]} section(s), stored under tag '
                    f'{done["doc_tag"] or doc_tag}. The content checksum matches '
                    f"the stored document. Pass force_relearn=true to learn it "
                    f"again from scratch.")
                return outcome
        if ledger is None:
            ledger = LearnLedger(
                doc_tag=doc_tag, source_path=str(path), content_sha256=sha,
                user_scope_id=str(user_scope_id or ""), session_id=str(session_id or ""),
                total_pages=total_pages, batch_pages=batch_pages,
                total_batches=total_batches)
            ledger.save()
        else:
            # Close the write-after-commit window: sections past the cut line are
            # crash orphans of a batch whose ledger write never happened.
            from vaf.memory.database import get_db
            from vaf.memory.rag import RagPipeline
            async with get_db(user_scope_id=user_scope_id) as db:
                await RagPipeline(db).delete_document_sections(
                    doc_tag, from_section_index=ledger.section_count,
                    user_scope_id=user_scope_id)
            # A resumed job is RUNNING again: the previous run's terminal
            # status must not survive it (live run: the learn-status endpoint
            # reported "failed" for half an hour of healthy batching).
            ledger.status = "running"
            ledger.last_error = None
            ledger.save()

        done_set = ledger.done_batch_indices()

        # ── The batch loop ──────────────────────────────────────────────────
        ran = 0
        for b in range(ledger.total_batches):
            if b in done_set:
                continue
            if cancel():
                ledger.status = "stopped"
                ledger.save()
                outcome.status = "stopped"
                break
            if max_sections and ledger.section_count >= max_sections:
                ledger.status = "capped"
                ledger.save()
                outcome.status = "capped"
                break
            if max_batches is not None and ran >= max_batches:
                outcome.status = "partial"
                break
            first = b * ledger.batch_pages + 1
            pages = min(ledger.batch_pages, ledger.total_pages - first + 1)
            progress(len(done_set), ledger.total_batches)
            with open_document(path) as fh:
                md, _ocr_reason = _extract_batch(fh, first, pages, is_pdf, cancel)

            async def _ingest_one(markdown: str):
                from vaf.memory.database import get_db
                async with get_db(user_scope_id=user_scope_id) as db:
                    return await ingest_document_knowledge(
                        db,
                        content_markdown=markdown,
                        doc_title=doc_title,
                        doc_tag=doc_tag,
                        source=spec.source or "learn_document",
                        request_origin=spec.request_origin,
                        mem_type="document",
                        generate_fn=generate_fn,
                        user_scope_id=user_scope_id,
                        session_id=session_id,
                        section_offset=ledger.section_count,
                        update_root=False,
                    )
                # commit happens at the context exit above - THIS batch is durable now

            created = 0
            if (md or "").strip():
                res = (await _ingest_one(md)) or {}
                created = int(res.get("created") or 0)
                ledger.toc_skipped += int(res.get("sections_skipped_toc") or 0)
            if created == 0:
                ledger.empty_page_ranges.append([first, first + pages - 1])
            ledger.record_batch(LearnBatch(
                index=b, first_page=first, pages=pages,
                section_start=ledger.section_count, sections=created))
            done_set.add(b)
            ran += 1
            progress(len(done_set), ledger.total_batches)
        else:
            outcome.status = "complete"

        # ── Finalize / report ──────────────────────────────────────────────
        _count(outcome, ledger)

        if outcome.status == "complete":
            await _finalize_root(
                doc_tag=doc_tag, doc_title=doc_title, ledger=ledger,
                generate_fn=generate_fn, user_scope_id=user_scope_id,
                source=spec.source or "learn_document", origin=spec.request_origin)
            ledger.status = "complete"
            ledger.save()
            ledger.delete()  # the document_index root is the durable record
            # The graph cache never learns about ingests (only HTTP routes
            # invalidate it) - without this, the finished document appears in
            # the graph up to 5 minutes late and "Refresh" seems dead.
            try:
                from vaf.memory.cache import get_cache
                await get_cache().invalidate_graph()
            except Exception:
                pass  # cache is an accelerator; TTL expires a stale entry
        return outcome
    except Exception as e:  # never raises - the outcome carries the failure
        outcome.status = "failed"
        outcome.error = f"{e.__class__.__name__}: {e}"
        if ledger is not None:
            _count(outcome, ledger)
            try:
                ledger.status = "failed"
                ledger.last_error = outcome.error
                ledger.save()
            except Exception:
                pass
        return outcome


async def _finalize_root(*, doc_tag: str, doc_title: str, ledger: LearnLedger,
                         generate_fn, user_scope_id, source: str = "learn_document",
                         origin: Optional[str] = None) -> None:
    """ONE document_index root upsert for the whole job. Built from the STORED
    section titles so it is correct after a resume, and stamped with the
    coverage facts the UI's learn-status reads."""
    from sqlalchemy import select, and_
    from vaf.core.user_time import user_now
    from vaf.memory.database import get_db
    from vaf.memory.models import Memory
    from vaf.memory.rag import RagPipeline
    from vaf.tools.learn_document import _summarize_doc_from_contexts

    async with get_db(user_scope_id=user_scope_id) as db:
        titles = await _collect_section_titles(db, doc_tag, user_scope_id)
        doc_summary, doc_tags = _summarize_doc_from_contexts(titles, doc_title, generate_fn)
        learned_pages = sum(b.pages for b in ledger.batches if b.status == "done")
        stamp = {
            "page_count": ledger.section_count,
            "learned_pages": learned_pages,
            "total_pages": ledger.total_pages,
            "learn_status": "complete" if learned_pages >= ledger.total_pages else "partial",
            "source_path": ledger.source_path,
            "content_sha256": ledger.content_sha256,
            "learned_at": user_now().isoformat(timespec="seconds"),
        }
        if origin:
            stamp["origin"] = str(origin)
        conditions = [
            Memory.is_deleted == False,  # noqa: E712
            Memory.meta["type"].as_string() == "document_index",
            Memory.meta["doc_tag"].as_string() == doc_tag,
        ]
        if user_scope_id is not None:
            conditions.append(Memory.user_scope_id == user_scope_id)
        existing = (await db.execute(select(Memory).where(and_(*conditions)))).scalar_one_or_none()
        if existing is not None:
            meta = dict(existing.meta or {})
            meta.update(stamp)
            if doc_summary:
                meta["doc_summary"] = doc_summary
            existing.meta = meta
        else:
            content = f"Document index: {doc_title}."
            if doc_summary:
                content += f" {doc_summary}"
            content += f" Contains {ledger.section_count} section(s) of knowledge from a document."
            meta = {"type": "document_index", "source": source,
                    "title": doc_title, "doc_tag": doc_tag,
                    "tags": list(dict.fromkeys([doc_tag, "knowledge"] + doc_tags)),
                    **stamp}
            if doc_summary:
                meta["doc_summary"] = doc_summary
            from vaf.memory.lanes import FRONT_OFFICE_SOURCE
            lane_kw = {"keep_namespace": True} if source == FRONT_OFFICE_SOURCE else {}
            await RagPipeline(db).ingest(content=content, metadata=meta,
                                         user_scope_id=user_scope_id, auto_connect=False, **lane_kw)


def _child_generate_fn() -> Callable[[str], str]:
    """One-shot LLM calls in the child: the framework completion primitive, no
    Agent construction. VAF_PROVIDER is passed EXPLICITLY - complete() resolves
    Config's provider, not the child-env override."""
    from vaf.core.completion import complete
    from vaf.core.config import Config

    provider = (os.environ.get("VAF_PROVIDER") or "").strip() or None
    max_tokens = int(Config.get("memory_document_extraction_max_tokens", 1200) or 1200)
    max_tokens = max(400, min(max_tokens, 4000))

    def _gen(prompt: str) -> str:
        return complete(prompt, provider=provider, max_tokens=max_tokens,
                        temperature=0.2, caller="learn_agent") or ""
    return _gen


def run_learn_job(spec_json: str) -> str:
    """Child entry (dispatched as `learn_agent`). Never raises: the returned
    string is the completion message the drain delivers exactly once."""
    try:
        spec = LearnJobSpec.from_json(spec_json)
    except Exception:
        # A bare path is an acceptable degenerate spec (manual CLI runs).
        spec = LearnJobSpec(path=str(spec_json or "").strip())
    if not spec.path:
        return "Error: learn job spec carries no path."

    from vaf.core.progress import StatePublisher, resolve_ui_session_id, set_run_progress

    task_id = (os.environ.get("VAF_TASK_ID") or "").strip()
    # Identity crosses the fork as DATA (VAF_USER_SCOPE_ID / VAF_USER_ROLE), the coder pattern.
    scope, role = os.environ.get("VAF_USER_SCOPE_ID"), os.environ.get("VAF_USER_ROLE")
    try:
        user_scope_id = learn_scope(scope, role)
    except ValueError as e:
        return f"Error: {e}"
    session_id = resolve_ui_session_id() or None
    flag = cancel_flag_path(task_id) if task_id else None
    publisher = StatePublisher("learn_state", min_interval=0.5, dedupe=True)
    # The DISPLAY title, never the persisted basename: the on-disk name carries
    # a timestamp+uuid uniqueness prefix that means nothing to the user (live
    # feedback: the banner read "1786...c6b8..._Study.pdf").
    doc_name = (spec.document_title or "").strip() or Path(spec.path).name

    def _cancel() -> bool:
        return bool(flag is not None and flag.exists())

    def _progress(done: int, total: int) -> None:
        set_run_progress(done, total)  # -> heartbeat -> IPC record -> TUI TasksLine
        # Ints and plain strings ONLY, and none of SubAgentStreamUpdate's typed
        # field names (its `progress` is Optional[int]; a string there is a
        # silent ValidationError that kills the run's whole bridge stream).
        publisher.publish(
            {"docId": spec.document_id, "docName": doc_name, "batch": int(done), "batchesTotal": int(total),
             "phase": "learning"},
            session_id=session_id or "")

    try:
        from vaf.tools.filesystem import user_jail
        with user_jail(scope, role, mode="read"):
            outcome = _learn_batches(
                spec,
                generate_fn=_child_generate_fn(),
                user_scope_id=user_scope_id,
                session_id=session_id,
                progress_cb=_progress,
                cancel_cb=_cancel,
            )
        publisher.publish(
            {"docId": spec.document_id, "docName": doc_name, "docTag": outcome.doc_tag,
             "batch": int(outcome.batches_done), "batchesTotal": int(outcome.batches_total),
             "phase": "done" if outcome.status == "complete" else outcome.status},
            session_id=session_id or "", force=True)
        return outcome.message()
    finally:
        if flag is not None:
            try:
                flag.unlink(missing_ok=True)
            except Exception:
                pass


# ── In-process background learn ─────────────────────────────────────────────
#
# The learn button in a chat spawns a learn_agent child whose result reaches the chat
# through the runner drain. A learn started from Settings belongs to no chat, so it runs
# on a daemon thread of this process instead: `_learn_batches` owns one event loop for the
# whole job, and vaf/memory/database.py hands a thread with its own loop a throwaway
# NullPool engine, which is exactly the case this is. Progress is the ledger
# (`GET /api/memory/learn-status/<doc_tag>` reads it), the completion is the root's stamp.

_BACKGROUND_LEARNS: Dict[str, Dict[str, Any]] = {}
_BACKGROUND_LOCK = threading.Lock()


def _background_key(doc_tag: str, user_scope_id) -> str:
    return f"{str(user_scope_id or '')}:{doc_tag}"


def background_learn_running(doc_tag: str, user_scope_id) -> bool:
    with _BACKGROUND_LOCK:
        entry = _BACKGROUND_LEARNS.get(_background_key(doc_tag, user_scope_id))
    return bool(entry and entry["thread"].is_alive())


def cancel_background_learn(doc_tag: str, user_scope_id) -> bool:
    """Ask a running background learn to stop at its next batch boundary."""
    with _BACKGROUND_LOCK:
        entry = _BACKGROUND_LEARNS.get(_background_key(doc_tag, user_scope_id))
    if not entry or not entry["thread"].is_alive():
        return False
    entry["cancel"].set()
    return True


def start_background_learn(spec: LearnJobSpec, *, user_scope_id,
                           on_done: Optional[Callable[[LearnOutcome], None]] = None) -> bool:
    """Run one document's batched learn on a daemon thread. False when the same document
    (tag and scope) is already being learned; never raises, the outcome carries failures.

    For a file VAF wrote below its own data folder, never for a path from outside: the
    document is opened as it is, because that folder is closed to the file tools' rule."""
    key = _background_key(spec.doc_tag, user_scope_id)
    cancel = threading.Event()
    with _BACKGROUND_LOCK:
        live = _BACKGROUND_LEARNS.get(key)
        if live and live["thread"].is_alive():
            return False

        def _run() -> None:
            # A plain thread on purpose: the learn outlives the request that started it and
            # belongs to no turn or background run, so it takes nothing from that context. Its
            # model calls are booked to the account it learns for; without the label they
            # went to the machine owner (a thread starts with no account).
            from vaf.core.cost import usage_context
            try:
                with usage_context(scope=user_scope_id):
                    outcome = _learn_batches(
                        spec, generate_fn=_child_generate_fn(), user_scope_id=user_scope_id,
                        session_id=None, cancel_cb=cancel.is_set,
                        open_document=lambda p: open(p, "rb"))
            except Exception as e:  # _learn_batches never raises; belt and braces for the thread
                outcome = LearnOutcome(status="failed", doc_tag=spec.doc_tag,
                                       doc_title=spec.document_title or "", error=str(e))
            if on_done is not None:
                try:
                    on_done(outcome)
                except Exception:
                    pass

        thread = threading.Thread(target=_run, name=f"vaf-learn-{spec.doc_tag}", daemon=True)
        _BACKGROUND_LEARNS[key] = {"thread": thread, "cancel": cancel}
        thread.start()
    return True
