# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
RAG (Retrieval-Augmented Generation) pipeline for VAF Memory System.

Provides:
- Memory ingestion (encrypt, chunk, embed, store)
- Semantic search with pgvector
- Context building for LLM queries
- Streaming responses via VAF providers
"""

import asyncio
import os
import threading
from typing import List, Optional, Dict, Any, AsyncGenerator, Sequence, Tuple
from uuid import UUID, uuid4
from datetime import datetime
from dataclasses import dataclass
from sqlalchemy import Integer, select, and_, or_, func, text, delete, update, cast
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from vaf.memory.models import Memory, Chunk, Connection, EMBEDDING_DIM
from vaf.memory.crypto import (get_crypto, MemoryCrypto, encrypt_field,
                               decrypt_field, encrypt_file_bytes)
from vaf.memory.embeddings import get_embedding_service, get_chunker, EmbeddingService, TextChunker
from vaf.memory.graph import GraphManager
from vaf.memory.database import get_db
from vaf.core.completion import strip_think_blocks
from vaf.core.config import Config
from vaf.core.log_helper import append_domain_log
from vaf.memory.tag_links import expand_tags_with_links
import logging
import re
from vaf.core.cost import usage_lane
from pathlib import Path

logger = logging.getLogger(__name__)
# The lane predicates live in vaf/memory/lanes.py (graph.py applies them too and cannot
# import this module); the constant is re-exported here for its existing importers.
from vaf.memory.lanes import (  # noqa: E402
    ATTACHMENT_EPHEMERAL_SOURCE, ChatNamespace, chat_source, clean_label, in_chat_lane,
    in_front_office_lane, is_chat_source, is_front_office_source, not_attachment_lane,
    not_chat_lane, not_front_office_lane, pin_namespace,
)

# Memory types whose content is DOCUMENT text, not something about the person. A learned PDF
# contributes hundreds of chunks; the facts about a user are a handful, so on any similarity search
# the document mass wins by volume alone. Measured on a real store 2026-08-30: 704 chunks, of which
# 475 (67.5%) are document-derived - and the three queries the product actually runs for personal
# facts came back 14/20, 17/20 and 14/20 document chunks. Two of the four "REAL MEMORIES about the
# user" handed to a background run were PDF text, and the same is true of the `known_facts` block in
# every system prompt.
#
# Written by vaf/tools/learn_job.py (`document`), learn_attached_knowledge.py (`document`) and
# learn_document.py (`document_index`), plus the attachment lanes in vaf/memory/attachment_rag.py.
_DOCUMENT_MEMORY_TYPES = ("document", "document_index", "attachment_section", "attachment_ephemeral")


def _not_document_memory():
    """SQL condition: this memory is not learned document text.

    One expression, used by BOTH lanes of the hybrid search - the fusion is only as clean as its
    worse half. Untyped memories pass: the store predates the type field."""
    return or_(
        Memory.meta["type"].astext.is_(None),
        Memory.meta["type"].astext.notin_(_DOCUMENT_MEMORY_TYPES),
    )
_ingest_profile_lock = threading.Lock()
_ingest_profile_seq = 0


def _next_ingest_profile_id() -> int:
    global _ingest_profile_seq
    with _ingest_profile_lock:
        _ingest_profile_seq += 1
        return _ingest_profile_seq


def _ingest_profile_enabled() -> bool:
    return bool(Config.get("memory_ingest_profile_enabled", False))


def _rss_mb() -> float:
    try:
        import os
        import psutil

        return float(psutil.Process(os.getpid()).memory_info().rss / 1024 / 1024)
    except Exception:
        return -1.0


def _log_ingest_profile(profile_id: int, stage: str, **fields: Any) -> None:
    if not _ingest_profile_enabled():
        return
    extras = " ".join(f"{k}={v}" for k, v in fields.items())
    append_domain_log("rag", f"INGEST_PROFILE id={profile_id} stage={stage} rss_mb={_rss_mb():.2f} {extras}".strip())


def _memory_summary_text(content: str, tags) -> str:
    """The canonical text behind a memory-level embedding: content head + tags.

    Single source for every writer of Memory.embedding (ingest, update,
    re-embed jobs). Divergent formulas silently split the memory-level vector
    space: the update path used title+tags for a while, which embedded a
    deliberately content-free label instead of the fact itself.
    """
    return f"{(content or '')[:256]} {' '.join(tags or [])}"


def _tokenize_lexical_query(query: str) -> List[str]:
    # Umlauts/ß included: without them "können" tokenized to "k"+"nnen" and
    # German names like "Müller" were unfindable.
    return [t for t in re.findall(r"[a-zA-Z0-9_äöüÄÖÜß]+", (query or "").lower()) if len(t) >= 2]


_lexical_stopwords_cache: Optional[set] = None


def _lexical_stopwords() -> set:
    """Function words (all vocab-book languages combined) that must not
    dilute the lexical score. Live incident: "Kannst du dich noch an Kai
    erinnern?" scored the Kai chunks 1/7 tokens = 0.11 while a bare "Kai"
    query scored 1.0 - the filler words drowned the one signal word. The
    lists live in the vocabulary book (key "stopwords") so other consumers
    can share them. Fail-open: on any error the filter is empty.
    """
    global _lexical_stopwords_cache
    if _lexical_stopwords_cache is None:
        words: set = set()
        try:
            from vaf.core import vocab
            for lang in vocab.available_languages("stopwords"):
                words.update(w.strip().lower() for w in vocab.phrasings("stopwords", lang) if w.strip())
        except Exception:
            words = set()
        _lexical_stopwords_cache = words
    return _lexical_stopwords_cache


def _content_tokens(query_tokens: List[str]) -> List[str]:
    """Query tokens minus stopwords - unless that would empty the query
    (a pure function-word query keeps its tokens rather than matching
    nothing)."""
    filtered = [t for t in query_tokens if t not in _lexical_stopwords()]
    return filtered if filtered else query_tokens


def _lexical_score_query_to_text(query_tokens: List[str], text: str) -> float:
    if not text:
        return 0.0
    text_l = text.lower()
    text_tokens = set(_tokenize_lexical_query(text_l))
    q_set = set(query_tokens)
    if not q_set:
        return 0.0
    overlap = len(text_tokens & q_set) / len(q_set)
    phrase = " ".join(query_tokens)
    exact = 1.0 if phrase and phrase in text_l else 0.0
    return min(1.0, (0.75 * overlap) + (0.25 * exact))


def _rrf_merge_sources(
    vector_sources: List["RagSource"],
    lexical_sources: List["RagSource"],
    *,
    top_k: int,
    rrf_k: int = 60,
) -> List["RagSource"]:
    scores: Dict[str, float] = {}
    payload: Dict[str, RagSource] = {}

    for rank, src in enumerate(vector_sources, start=1):
        key = f"{src.memory_id}:{src.chunk_id}"
        scores[key] = scores.get(key, 0.0) + (1.0 / (rrf_k + rank))
        payload.setdefault(key, src)

    for rank, src in enumerate(lexical_sources, start=1):
        key = f"{src.memory_id}:{src.chunk_id}"
        scores[key] = scores.get(key, 0.0) + (1.0 / (rrf_k + rank))
        payload.setdefault(key, src)

    merged = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[: max(1, int(top_k or 5))]
    out: List[RagSource] = []
    for key, _rrf_score in merged:
        src = payload[key]
        out.append(
            RagSource(
                memory_id=src.memory_id,
                chunk_id=src.chunk_id,
                text=src.text,
                score=src.score,  # original cosine similarity (vector) or lexical score, not RRF rank score
                metadata=src.metadata,
            )
        )
    return out


@dataclass
class RagSource:
    """A source memory/chunk used in RAG retrieval."""
    memory_id: str
    chunk_id: str
    text: str
    score: float  # Similarity score (0-1)
    metadata: Dict[str, Any]


@dataclass
class RagResult:
    """Result of a RAG query."""
    answer: str
    sources: List[RagSource]
    context_tokens: int
    query_embedding: List[float]


class RagPipeline:
    """
    Main RAG pipeline for memory retrieval and generation.
    
    Workflow:
    1. Ingest: encrypt → chunk → embed → store → auto-connect
    2. Query: embed → search → decrypt → context → LLM → stream
    """
    
    def __init__(
        self,
        db: AsyncSession,
        crypto: Optional[MemoryCrypto] = None,
        embedding_service: Optional[EmbeddingService] = None,
        chunker: Optional[TextChunker] = None
    ):
        """
        Initialize RAG pipeline.
        
        Args:
            db: Async database session
            crypto: Encryption handler (default from singleton)
            embedding_service: Embedding service (default from singleton)
            chunker: Text chunker (default from config)
        """
        self.db = db
        self.crypto = crypto or get_crypto()
        self.embeddings = embedding_service or get_embedding_service()
        self.chunker = chunker or get_chunker()
        self.graph = GraphManager(db)
    
    async def ingest(
        self,
        content: str,
        metadata: Optional[Dict[str, Any]] = None,
        parent_id: Optional[UUID] = None,
        auto_connect: bool = True,
        user_scope_id: Optional[UUID] = None,
        keep_namespace: bool = False,
    ) -> Memory:
        """
        Ingest content into the memory system.
        
        Steps:
        1. Encrypt full content
        2. Chunk text for RAG retrieval
        3. Embed chunks
        4. Store memory and chunks
        5. Auto-connect to similar memories
        
        Args:
            content: Text content to store
            metadata: Optional metadata (title, tags, type, etc.)
            parent_id: Optional parent memory for tree hierarchy
            auto_connect: Whether to auto-connect to similar memories
            user_scope_id: Optional user scope for multi-tenancy
            
        Returns:
            Created Memory object
        """
        profile_id = _next_ingest_profile_id() if _ingest_profile_enabled() else 0
        _log_ingest_profile(profile_id, "baseline", content_len=len(content or ""))

        if not content or not content.strip():
            raise ValueError("Cannot ingest empty content")
        
        metadata = metadata or {}
        # The lane is set HERE and nowhere else. Only the compaction of a messenger chat
        # writes a namespace's keys; every other writer (POST /api/memory forwards a
        # free-form metadata dict) has them stripped, or a request body could plant a
        # row that no owner-side search can ever return.
        if not keep_namespace:
            metadata = pin_namespace({}, metadata)

        # Set default title if not provided. NEVER derive it from content:
        # meta is stored unencrypted, and for short fact memories a
        # content-derived title WAS the whole fact in plaintext.
        if "title" not in metadata:
            metadata["title"] = f"Memory {datetime.utcnow().strftime('%Y-%m-%d %H:%M')}"

        # Normalize tags and expand with linked tags (tag A↔B: memories get both)
        if "tags" in metadata and isinstance(metadata["tags"], list):
            raw = [t.strip().lower() for t in metadata["tags"] if t and t.strip()]
            metadata["tags"] = expand_tags_with_links(raw, user_scope_id)

        # No content preview in meta: it was an unencrypted copy of the
        # content with zero consumers (display previews are derived from the
        # DECRYPTED parent at read time where needed).

        metadata["type"] = metadata.get("type", "note")
        metadata["created_at"] = datetime.utcnow().isoformat()
        
        # 1. Encrypt content
        encrypted_content, nonce = self.crypto.encrypt(content)
        _log_ingest_profile(profile_id, "after_encrypt")
        
        # 2. Create memory embedding. From CONTENT (head) + tags now: the
        # title is no longer content-derived, so a title-based embedding
        # would be meaningless for graph similarity. (Embeddings are always
        # plaintext-derived - the chunk embeddings already encode the full
        # content, so this adds no new exposure.)
        # The prefix is passed unconditionally: EmbeddingService applies it
        # only for models that need it (the E5 family), so this is the single
        # place that knows WHICH side of the asymmetry this text is on, not
        # whether the active model cares.
        summary = _memory_summary_text(content, metadata.get("tags", []))
        memory_embedding = await self.embeddings.embed(summary, prefix="passage")
        _log_ingest_profile(profile_id, "after_memory_embedding")
        
        # 3. Create memory record
        memory = Memory(
            id=uuid4(),
            encrypted_content=encrypted_content,
            nonce=nonce,
            meta=metadata, # Fixed: was metadata=metadata, but model uses 'meta'
            embedding=memory_embedding,
            embedding_model=self.embeddings.model_name,
            parent_id=parent_id,
            user_scope_id=user_scope_id
        )
        self.db.add(memory)
        await self.db.flush()
        _log_ingest_profile(profile_id, "after_memory_flush")
        
        # 4. Chunk and embed
        _log_ingest_profile(profile_id, "before_chunking")
        chunks_data = self.chunker.chunk(content)
        _log_ingest_profile(profile_id, "after_chunking", chunks=len(chunks_data))
        
        if chunks_data:
            chunk_texts = [c["text"] for c in chunks_data]
            _log_ingest_profile(profile_id, "before_chunk_embedding_batch", chunk_texts=len(chunk_texts))
            chunk_embeddings = await self.embeddings.embed_batch(chunk_texts, prefix="passage")
            _log_ingest_profile(profile_id, "after_chunk_embedding_batch", embeddings=len(chunk_embeddings))
            
            for chunk_data, embedding in zip(chunks_data, chunk_embeddings):
                chunk = Chunk(
                    id=uuid4(),
                    memory_id=memory.id,
                    # Encrypted at rest (embedding was computed from the
                    # plaintext above); readers go through decrypt_field.
                    text=encrypt_field(chunk_data["text"]),
                    embedding=embedding,
                    embedding_model=self.embeddings.model_name,
                    chunk_index=chunk_data["index"],
                    start_char=chunk_data["start_char"],
                    end_char=chunk_data["end_char"],
                    # RLS on chunks is fail-closed WITH CHECK: an unstamped
                    # insert would be rejected for the app role.
                    user_scope_id=user_scope_id,
                )
                self.db.add(chunk)

        await self.db.flush()
        _log_ingest_profile(profile_id, "after_chunk_flush")
        
        # 5. Auto-connect to similar memories (scoped!)
        if auto_connect:
            # TODO: Update graph manager to respect scope
            await self.graph.auto_connect_memory(memory)
            _log_ingest_profile(profile_id, "after_auto_connect")
        
        logger.info(f"Ingested memory {memory.id} with {len(chunks_data)} chunks (Scope: {user_scope_id})")
        _log_ingest_profile(profile_id, "before_return", memory_id=memory.id, chunks=len(chunks_data))
        
        return memory
    
    async def delete_memories_by_source_scope(
        self,
        source: str,
        user_scope_id: Optional[UUID] = None
    ) -> int:
        """
        Delete memories that match the given source (in meta) and user_scope_id.
        Used to replace memories by source and scope (delete old, then re-ingest from elsewhere if needed).
        """
        filters = [Memory.meta["source"].astext == source]
        if user_scope_id is not None:
            filters.append(Memory.user_scope_id == user_scope_id)
        else:
            filters.append(Memory.user_scope_id.is_(None))
        stmt = delete(Memory).where(and_(*filters))
        result = await self.db.execute(stmt)
        await self.db.flush()
        return result.rowcount if hasattr(result, "rowcount") else 0

    async def clear_chat_namespace(self, chat_key: str, user_scope_id: Optional[UUID]) -> int:
        """Delete every memory learned in one messenger chat. Hard, on purpose: this is the
        right to be forgotten for a person who is not the account owner, and a soft delete
        would keep their facts on disk. Chunks and connections go with the database's
        ON DELETE CASCADE. Fails closed: without a scope nothing is deleted, because the
        wrapped delete reads a None scope as `user_scope_id IS NULL`, which is the legacy
        rows and not "every scope"."""
        key = (chat_key or "").strip()
        if user_scope_id is None or not key:
            return 0
        return await self.delete_memories_by_source_scope(chat_source(key), user_scope_id)

    async def search(
        self,
        query: str,
        k: int = 5,
        threshold: float = 0.3,  # Lowered from 0.5 to allow more matches
        metadata_filter: Optional[Dict[str, Any]] = None,
        user_scope_id: Optional[UUID] = None,
        hybrid: Optional[bool] = None,
        exclude_documents: bool = False,
        chat_key: Optional[str] = None,
        front_office: bool = False,
    ) -> List[RagSource]:
        """
        Search for relevant memories using vector similarity.

        front_office: search the Front Office knowledge lane (`source = front_office`)
        and nothing else; an ordinary lookup leaves that lane out the way it leaves the
        chat namespaces out (vaf/memory/lanes.py), in both lanes of the hybrid search.

        Args:
            query: Search query
            k: Number of results to return
            threshold: Minimum similarity threshold (0-1)
            metadata_filter: Optional metadata filter
            user_scope_id: Optional user scope filter
            hybrid: None follows the memory_hybrid_enabled config (the normal
                retrieval path). Pass False for a pure vector search whose
                scores stay COSINE similarities - the hybrid fusion returns
                rank-based RRF values, which no similarity threshold can read.
                The memory_save duplicate check is the consumer this exists for.
            exclude_documents: keep learned DOCUMENT text out, for a caller asking
                about the PERSON. Applied in SQL, not after the fetch: the existing
                `metadata_filter` runs in Python over rows the database already
                ranked, so filtering there would return FEWER results rather than
                better ones - out of 20 candidates dominated by document chunks it
                would hand back the 3 personal ones it happened to include. In SQL
                the vector search ranks WITHIN the personal memories instead.
                An UNTYPED memory is kept: this store predates the type field, and
                excluding what it cannot classify would silently drop old facts.
                Off by default, so every existing caller is byte-identical.
            chat_key: the lane switch for what the agent learned inside ONE messenger
                chat (`source = chat/<session id>`, see vaf/memory/lanes.py). None, the
                default for every existing caller, keeps EVERY chat namespace out of both
                lanes; a key restricts both lanes to exactly that namespace. Applied in
                SQL for the same recall reason as `exclude_documents`. It is a parameter
                and is never read out of `metadata_filter`: that dict arrives unfiltered
                from three public routes, and a namespace that a request body could open
                by guessing a session id would not be a namespace.

        Returns:
            List of RagSource objects
        """
        # Remove the marked reasoning from the query to avoid recursive RAG loops; an
        # unclosed opener (streaming/partial thought) cuts to the end.
        query = strip_think_blocks(query or "")

        if not query:
            return []

        # Cap query length to avoid huge encoder allocations (e.g. model passing full thinking)
        from vaf.memory.embeddings import MAX_EMBED_INPUT_CHARS
        if len(query) > MAX_EMBED_INPUT_CHARS:
            query = query[:MAX_EMBED_INPUT_CHARS].rstrip()
        # Prefix is applied by EmbeddingService only for models that need it
        # (E5 family); for others it is a no-op.
        query_embedding = await self.embeddings.embed(query, prefix="query")

        # Debug logging
        logger.info(f"RAG search: query='{query[:50]}...', user_scope_id={user_scope_id}, threshold={threshold}")
        
        # Convert threshold to distance (cosine distance = 1 - similarity)
        max_distance = 1.0 - threshold
        
        # Build query
        filters = [
            Memory.is_deleted == False,
            Chunk.embedding.cosine_distance(query_embedding) < max_distance
        ]

        # Keep long-term lane separate from ephemeral attachment lane by default.
        # Explicit attachment lookups can still include source=attachment_ephemeral via metadata_filter.
        wants_attachment_lane = bool(
            metadata_filter and str(metadata_filter.get("source", "")).strip().lower() == ATTACHMENT_EPHEMERAL_SOURCE
        )
        if not wants_attachment_lane:
            filters.append(not_attachment_lane())
        # A chat namespace is invisible to every ordinary lookup and is the ONLY thing a
        # caller that names one sees; both lanes carry the predicate, in SQL.
        if chat_key:
            filters.append(in_chat_lane(chat_key))
        elif front_office:
            filters.append(in_front_office_lane())
        else:
            filters.append(not_chat_lane())
            filters.append(not_front_office_lane())
        if exclude_documents:
            filters.append(_not_document_memory())

        # USER ISOLATION: the scope is mandatory and this fails CLOSED. An empty scope must never be
        # treated as "search ALL memories (no filter)", which would return one user's chunks/tags to
        # another. Refuse instead. A deliberate shared/global corpus must be modelled
        # with an explicit sentinel scope + opt-in flag, never an implicit unscoped query.
        if not user_scope_id:
            logger.warning("RagPipeline.search called without user_scope_id - returning no results (fail-closed isolation)")
            return []
        filters.append(Memory.user_scope_id == user_scope_id)

        # Candidate depth: with hybrid fusion on, the vector lane must feed
        # RRF the SAME depth as the lexical lane (max(k*4, 20), the lexical_k
        # default below). It fed only k=5 while lexical fed 20, so a correct
        # chunk at vector rank 6-15 never even reached the fusion. Measured
        # 2026-08-19 (26 golden questions, offline replay of this pipeline):
        # symmetric 20/20 lifts multilingual-e5-small from hit@1 12/26 to
        # 18/26 together with the scan-cap lift - e5 ranks tight fact
        # clusters within a narrow similarity band, so the damage
        # concentrated there.
        hybrid_enabled = bool(Config.get("memory_hybrid_enabled")) if hybrid is None else bool(hybrid)
        vector_fetch = max(k * 4, 20) if hybrid_enabled else k
        stmt = select(
            Chunk,
            Chunk.embedding.cosine_distance(query_embedding).label("distance"),
            Memory
        ).join(Memory, Chunk.memory_id == Memory.id).where(
            and_(*filters)
        ).order_by("distance").limit(vector_fetch)
        
        result = await self.db.execute(stmt)
        rows = result.all()
        
        sources = []
        seen_memories = set()
        
        for chunk, distance, memory in rows:
            # Apply metadata filter
            if metadata_filter:
                skip = False
                for key, value in metadata_filter.items():
                    mem_value = memory.meta.get(key) if memory.meta else None
                    if isinstance(value, list):
                        if not mem_value or not any(v in mem_value for v in value):
                            skip = True
                            break
                    elif mem_value != value:
                        skip = True
                        break
                if skip:
                    continue
            
            score = 1.0 - distance

            source = RagSource(
                memory_id=str(memory.id),
                chunk_id=str(chunk.id),
                text=decrypt_field(chunk.text),
                score=score,
                metadata=memory.meta or {}
            )
            sources.append(source)
            seen_memories.add(str(memory.id))
        
        logger.info(f"Search found {len(sources)} relevant chunks from {len(seen_memories)} memories")

        # Debug: Log to file (consolidated in rag.log)
        q_preview = (query[:100] + "…") if len(query) > 100 else query
        append_domain_log("rag", f"SEARCH query={q_preview!r} user_scope_id={user_scope_id} results={len(sources)} chunks from {len(seen_memories)} memories")
        if sources:
            top = " ".join(f"{s.score:.0%}" for s in sources[:3])
            append_domain_log("rag", f"SEARCH top_scores={top}")

        # Optional hybrid retrieval for long-term RAG:
        # combine vector ranking with lexical ranking on the same Chunk store via RRF.
        # (hybrid_enabled was decided above - it also widened the vector fetch.)
        if not hybrid_enabled:
            return sources

        lexical_k = int(Config.get("memory_hybrid_lexical_k", max(k * 4, 20)) or max(k * 4, 20))
        lexical_k = max(k, min(120, lexical_k))
        lexical_scan = int(Config.get("memory_hybrid_lexical_scan_limit", 400) or 400)
        lexical_scan = max(lexical_k, min(2000, lexical_scan))
        rrf_k = int(Config.get("memory_hybrid_rrf_k", 60) or 60)
        rrf_k = max(1, min(500, rrf_k))
        lexical_min_score = float(Config.get("memory_hybrid_lexical_min_score", 0.0) or 0.0)
        lexical_min_score = max(0.0, min(1.0, lexical_min_score))
        query_tokens = _content_tokens(_tokenize_lexical_query(query))

        lexical_filters = [Memory.is_deleted == False]
        if exclude_documents:
            # The fusion is only as clean as its worse half: without this the lexical lane feeds
            # document chunks straight back into the RRF the vector lane just excluded them from.
            lexical_filters.append(_not_document_memory())
        if not wants_attachment_lane:
            lexical_filters.append(not_attachment_lane())
        if chat_key:
            lexical_filters.append(in_chat_lane(chat_key))
        elif front_office:
            lexical_filters.append(in_front_office_lane())
        else:
            lexical_filters.append(not_chat_lane())
            lexical_filters.append(not_front_office_lane())
        # Scope is guaranteed here (the vector lane above already fails closed on an empty scope), but
        # filter unconditionally so the lexical lane can never widen past the caller's scope.
        lexical_filters.append(Memory.user_scope_id == user_scope_id)

        # NOTE: no SQL pre-filter on Chunk.text anymore - the text is
        # encrypted at rest, so ilike cannot match. The lane always scored
        # app-side anyway; the scan limit below is the cost cap, and rows are
        # decrypted just-in-time before scoring.

        lex_stmt = (
            select(Chunk, Memory)
            .join(Memory, Chunk.memory_id == Memory.id)
            .where(and_(*lexical_filters))
            .limit(lexical_scan)
        )
        lex_rows = (await self.db.execute(lex_stmt)).all()
        lexical_debug_enabled = bool(Config.get("debug_logs_enabled", True))
        if lexical_debug_enabled:
            append_domain_log(
                "rag",
                (
                    f"SEARCH_HYBRID_LEXICAL_DEBUG stage=rows query_tokens={len(query_tokens)} "
                    f"user_scope_id={user_scope_id} pre_score_rows={len(lex_rows)} "
                    f"scan_limit={lexical_scan} lexical_min_score={lexical_min_score:.3f}"
                ),
            )
        lexical_sources: List[RagSource] = []
        lexical_scored: List[float] = []
        for chunk, memory in lex_rows:
            if metadata_filter:
                skip = False
                for key, value in metadata_filter.items():
                    mem_value = memory.meta.get(key) if memory.meta else None
                    if isinstance(value, list):
                        if not mem_value or not any(v in mem_value for v in value):
                            skip = True
                            break
                    elif mem_value != value:
                        skip = True
                        break
                if skip:
                    continue
            _plain = decrypt_field(chunk.text) or ""
            lscore = _lexical_score_query_to_text(query_tokens, _plain)
            lexical_scored.append(float(lscore))
            if lscore < lexical_min_score:
                continue
            lexical_sources.append(
                RagSource(
                    memory_id=str(memory.id),
                    chunk_id=str(chunk.id),
                    text=_plain,
                    score=float(lscore),
                    metadata=memory.meta or {},
                )
            )
        if lexical_debug_enabled:
            top_scored = sorted(lexical_scored, reverse=True)[:5]
            top_scored_str = ",".join(f"{s:.3f}" for s in top_scored) if top_scored else "none"
            append_domain_log(
                "rag",
                (
                    f"SEARCH_HYBRID_LEXICAL_DEBUG stage=scored scored_rows={len(lexical_scored)} "
                    f"kept_after_min_score={len(lexical_sources)} top_scores={top_scored_str}"
                ),
            )
        lexical_sources.sort(key=lambda s: s.score, reverse=True)
        lexical_sources = lexical_sources[:lexical_k]

        fused = _rrf_merge_sources(sources, lexical_sources, top_k=k, rrf_k=rrf_k)
        if fused:
            vector_keys = {f"{s.memory_id}:{s.chunk_id}" for s in sources}
            lexical_keys = {f"{s.memory_id}:{s.chunk_id}" for s in lexical_sources}
            both = 0
            vector_only = 0
            lexical_only = 0
            for s in fused:
                key = f"{s.memory_id}:{s.chunk_id}"
                if key in vector_keys and key in lexical_keys:
                    both += 1
                elif key in vector_keys:
                    vector_only += 1
                elif key in lexical_keys:
                    lexical_only += 1
            append_domain_log(
                "rag",
                (
                    f"SEARCH_HYBRID_FUSION topk={len(fused)} both={both} vector_only={vector_only} "
                    f"lexical_only={lexical_only} vector_candidates={len(sources)} lexical_candidates={len(lexical_sources)}"
                ),
            )
            return fused

        return sources
    
    async def query(
        self,
        query: str,
        k: int = 5,
        system_prompt: Optional[str] = None,
        metadata_filter: Optional[Dict[str, Any]] = None,
        user_scope_id: Optional[UUID] = None
    ) -> RagResult:
        """Perform RAG query with scoping."""
        # Search for relevant chunks
        sources = await self.search(query, k=k, metadata_filter=metadata_filter, user_scope_id=user_scope_id)
        
        if not sources:
            return RagResult(
                answer="I couldn't find any relevant memories to answer your question.",
                sources=[],
                context_tokens=0,
                query_embedding=await self.embeddings.embed(query, prefix="query"),
            )
        
        # Build context
        context_parts = []
        for i, source in enumerate(sources):
            context_parts.append(f"[Source {i+1}] (Relevance: {source.score:.0%})\n"
                                 f"{_readable_memory_text(source)}")
        
        context = "\n\n---\n\n".join(context_parts)
        context_tokens = self.chunker.estimate_tokens(context)
        
        default_system = """You are a helpful assistant with access to a memory database. 
Answer the user's question based on the provided context from relevant memories.
If the context doesn't contain enough information to answer, say so.
Always cite which source(s) you used in your answer."""
        
        full_prompt = f"""{system_prompt or default_system}

## Relevant Context from Memory:

{context}

## User Question:
{query}

## Instructions:
- Answer based on the provided context
- Cite sources using [Source N] notation
- If uncertain, acknowledge it"""
        
        answer = await self._generate_answer(full_prompt)
        
        return RagResult(
            answer=answer,
            sources=sources,
            context_tokens=context_tokens,
            query_embedding=await self.embeddings.embed(query, prefix="query"),
        )
    
    async def query_stream(
        self,
        query: str,
        k: int = 5,
        system_prompt: Optional[str] = None,
        metadata_filter: Optional[Dict[str, Any]] = None,
        user_scope_id: Optional[UUID] = None
    ) -> AsyncGenerator[Tuple[str, Optional[List[RagSource]]], None]:
        """Perform RAG query with streaming response and scoping."""
        sources = await self.search(query, k=k, metadata_filter=metadata_filter, user_scope_id=user_scope_id)
        
        if not sources:
            yield ("I couldn't find any relevant memories to answer your question.", sources)
            return
        
        context_parts = []
        for i, source in enumerate(sources):
            context_parts.append(f"[Source {i+1}] (Relevance: {source.score:.0%})\n"
                                 f"{_readable_memory_text(source)}")
        
        context = "\n\n---\n\n".join(context_parts)
        
        default_system = """You are a helpful assistant with access to a memory database. 
Answer the user's question based on the provided context from relevant memories.
Always cite which source(s) you used."""
        
        full_prompt = f"""{system_prompt or default_system}

## Context:
{context}

## Question:
{query}"""
        
        first_chunk = True
        async for token in self._stream_answer(full_prompt):
            if first_chunk:
                yield (token, sources)
                first_chunk = False
            else:
                yield (token, None)
    
    async def _generate_answer(self, prompt: str) -> str:
        """Generate answer using the shared one-shot primitive.

        The hand-rolled collector this replaces dug a dict shape the backend never
        yields and concatenated error sentinels INTO the answer; the primitive returns
        None on a backend error, so the error prefix below finally fires instead of a
        poisoned answer being stored.
        """
        try:
            def get_response():
                from vaf.core.completion import complete
                return complete(prompt, max_tokens=1024, temperature=0.3,
                                caller="memory:rag-answer")

            # to_thread, not run_in_executor: it runs the call in a copy of this context,
            # so the answer keeps the caller's lane, account and background run.
            response = await asyncio.to_thread(get_response)
            return response or "Error generating answer: no response from the model backend"
        except Exception as e:
            logger.error(f"Error generating answer: {e}")
            return f"Error generating answer: {str(e)}"
    
    @usage_lane("memory")
    async def _stream_answer(self, prompt: str) -> AsyncGenerator[str, None]:
        """Stream answer tokens using VAF's API backend.

        chat_completion_stream yields STRINGS (it is a stream=True alias); the previous
        code called .get() on them and crashed on the first chunk, so every streamed
        answer was an error string. Filters share the one-shot primitive's predicates -
        no second copy. No think-tag handling here on purpose: a chunk-spanning strip is
        a stateful machine (the voice lane owns one) and out of scope for this stream.
        """
        try:
            from vaf.core.api_backend import APIBackendManager
            from vaf.core.completion import is_metadata_frame

            provider = Config.get("provider", "local")
            backend = APIBackendManager(provider)

            for chunk in backend.chat_completion_stream(
                messages=[{"role": "user", "content": prompt}],
                temperature=0.3,
                max_tokens=1024
            ):
                if not isinstance(chunk, str) or not chunk:
                    continue
                if "[API Error from" in chunk:
                    logger.error(f"Stream backend error: {chunk[:200]}")
                    yield "Error: model backend unavailable"
                    return
                if is_metadata_frame(chunk):
                    continue
                yield chunk
        except Exception as e:
            logger.error(f"Error streaming answer: {e}")
            yield f"Error: {str(e)}"
    
    async def get_memory(
        self, memory_id: UUID, decrypt: bool = True, user_scope_id: Optional[UUID] = None
    ) -> Optional[Dict[str, Any]]:
        """
        Get a memory by ID.

        Args:
            memory_id: Memory UUID
            decrypt: Whether to decrypt content
            user_scope_id: If set, only return the memory if it belongs to this user

        Returns:
            Memory dict with optional decrypted content
        """
        conditions = [Memory.id == memory_id]
        if user_scope_id is not None:
            conditions.append(Memory.user_scope_id == user_scope_id)

        result = await self.db.execute(
            select(Memory)
            .where(and_(*conditions))
            .options(selectinload(Memory.chunks))
        )
        memory = result.scalar_one_or_none()
        
        if not memory:
            return None
        
        data = memory.to_dict()
        
        if decrypt:
            try:
                data["content"] = self.crypto.decrypt(memory.encrypted_content, memory.nonce)
            except Exception as e:
                logger.error(f"Failed to decrypt memory {memory_id}: {e}")
                data["content"] = "[Decryption failed]"
        
        return data

    async def get_chunk_count(self, memory_id: UUID) -> int:
        """Return chunk count for a memory without touching relationship (async-safe)."""
        result = await self.db.execute(
            select(func.count()).select_from(Chunk).where(Chunk.memory_id == memory_id)
        )
        return result.scalar() or 0

    async def update_memory(
        self,
        memory_id: UUID,
        content: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        user_scope_id: Optional[UUID] = None
    ) -> Memory:
        """
        Update a memory's content and/or metadata.

        Args:
            memory_id: Memory UUID
            content: New content (re-encrypted, re-chunked)
            metadata: New metadata (merged with existing)
            user_scope_id: If set, only update the memory if it belongs to this user

        Returns:
            Updated Memory object
        """
        conditions = [Memory.id == memory_id]
        if user_scope_id is not None:
            conditions.append(Memory.user_scope_id == user_scope_id)

        result = await self.db.execute(
            select(Memory).where(and_(*conditions))
        )
        memory = result.scalar_one_or_none()

        if not memory:
            raise ValueError(f"Memory {memory_id} not found")

        if metadata:
            # Normalize tags and expand with linked tags
            if "tags" in metadata and isinstance(metadata["tags"], list):
                raw = [t.strip().lower() for t in metadata["tags"] if t and t.strip()]
                metadata["tags"] = expand_tags_with_links(raw, memory.user_scope_id)
            # The lane is set at ingest and an update cannot move a memory across it.
            before = dict(memory.meta or {})
            memory.meta = pin_namespace(before, {**before, **metadata})
        
        if content:
            # Re-encrypt content
            encrypted_content, nonce = self.crypto.encrypt(content)
            memory.encrypted_content = encrypted_content
            memory.nonce = nonce
            
            # No meta.preview write: it was an UNENCRYPTED copy of the content
            # head, removed everywhere as an at-rest leak (migration v3 drops
            # it) - re-adding it here would regress that fix on every update.
            if not memory.meta:
                memory.meta = {}

            # Delete old chunks
            await self.db.execute(
                Chunk.__table__.delete().where(Chunk.memory_id == memory_id)
            )
            
            # Re-chunk and embed
            chunks_data = self.chunker.chunk(content)
            if chunks_data:
                chunk_texts = [c["text"] for c in chunks_data]
                chunk_embeddings = await self.embeddings.embed_batch(chunk_texts, prefix="passage")
                for chunk_data, embedding in zip(chunks_data, chunk_embeddings):
                    chunk = Chunk(
                        id=uuid4(),
                        memory_id=memory.id,
                        text=encrypt_field(chunk_data["text"]),
                        embedding=embedding,
                        embedding_model=self.embeddings.model_name,
                        chunk_index=chunk_data["index"],
                        start_char=chunk_data["start_char"],
                        end_char=chunk_data["end_char"],
                        user_scope_id=memory.user_scope_id,
                    )
                    self.db.add(chunk)
            # Update memory embedding with the canonical formula (content head
            # + tags, same as ingest). This path embedded title+tags for a
            # while, but titles are deliberately content-free labels, so that
            # vector carried no signal about the fact it indexed.
            meta = memory.meta or {}
            summary = _memory_summary_text(content, meta.get("tags", []))
            memory.embedding = await self.embeddings.embed(summary, prefix="passage")
            memory.embedding_model = self.embeddings.model_name
        
        memory.updated_at = datetime.utcnow()
        await self.db.flush()
        
        logger.info(f"Updated memory {memory_id}")
        
        return memory
    
    async def delete_memory(
        self, memory_id: UUID, soft: bool = True, user_scope_id: Optional[UUID] = None
    ) -> bool:
        """
        Delete a memory.

        Args:
            memory_id: Memory UUID
            soft: If True, soft delete (set is_deleted flag)
            user_scope_id: If set, only delete the memory if it belongs to this user

        Returns:
            True if deleted, False if not found
        """
        conditions = [Memory.id == memory_id]
        if user_scope_id is not None:
            conditions.append(Memory.user_scope_id == user_scope_id)

        result = await self.db.execute(
            select(Memory).where(and_(*conditions))
        )
        memory = result.scalar_one_or_none()
        
        if not memory:
            return False
        
        if soft:
            memory.is_deleted = True
        else:
            await self.db.delete(memory)
        
        logger.info(f"Deleted memory {memory_id} (soft={soft})")

        return True

    async def delete_by_tag(
        self,
        tag: str,
        soft: bool = True,
        user_scope_id: Optional[UUID] = None,
    ) -> int:
        """
        Delete all non-deleted memories that carry the given tag.

        Uses PostgreSQL JSONB array containment (@>) to find memories whose
        meta->'tags' array includes the given tag value.

        Returns:
            Count of memories deleted / marked deleted.
        """
        conditions = [
            Memory.is_deleted == False,  # noqa: E712
            Memory.meta.contains({"tags": [tag]}),
        ]
        if user_scope_id is not None:
            conditions.append(Memory.user_scope_id == user_scope_id)

        result = await self.db.execute(select(Memory).where(and_(*conditions)))
        memories = result.scalars().all()

        count = 0
        for memory in memories:
            if soft:
                memory.is_deleted = True
            else:
                await self.db.delete(memory)
            count += 1

        logger.info(f"delete_by_tag tag={tag!r} soft={soft} count={count}")
        return count

    async def delete_document_sections(
        self,
        doc_tag: str,
        from_section_index: int,
        user_scope_id: Optional[UUID] = None,
        soft: bool = True,
    ) -> int:
        """
        Delete the SECTIONS of one learned document from `from_section_index` on.

        Exists for the batched learn job's resume: the ledger records progress
        AFTER each batch's commit, so a crash between commit and ledger write
        leaves committed-but-unledgered sections. Ingest has no dedup (every
        ingest mints a fresh UUID), so re-running that batch would duplicate
        them - this deletes exactly those orphans (section_index >= the
        ledger's count) before the batch re-runs, which is what makes resume
        idempotent rather than merely approximate. The document_index root
        carries no section_index and is never touched.

        Returns:
            Count of section memories deleted / marked deleted.
        """
        conditions = [
            Memory.is_deleted == False,  # noqa: E712
            Memory.meta["doc_tag"].astext == doc_tag,
            Memory.meta["section_index"].astext.cast(Integer) >= int(from_section_index),
        ]
        if user_scope_id is not None:
            conditions.append(Memory.user_scope_id == user_scope_id)

        result = await self.db.execute(select(Memory).where(and_(*conditions)))
        memories = result.scalars().all()

        count = 0
        for memory in memories:
            if soft:
                memory.is_deleted = True
            else:
                await self.db.delete(memory)
            count += 1

        logger.info(
            f"delete_document_sections doc_tag={doc_tag!r} "
            f"from={from_section_index} soft={soft} count={count}"
        )
        return count

    # --- Memory tidying: near-duplicates, merges, tag spellings --------------------------------
    # The write half (merge, retag) is reached only through the `memory_tidy` tool, which only a
    # chat agent loads (a person is in front of it; never a background run, an automation or an
    # agent without a run kind) and which the reply to a tidy offer may run only on a clear yes.
    # Never unattended, because there is no version history, a soft-deleted row has no
    # restore surface, and on an anisotropic embedding model a high cosine cannot tell "likes blue"
    # from "likes green" (Thinking-Mode.md, "Semantic de-duplication"). So every primitive here is
    # bound to ONE scope and to the general lane, refuses a missing scope, and keeps the trail a
    # later restore would need (`merged_from` / `merged_into`).

    @staticmethod
    def _tidy_rows():
        """SQL: the rows tidying may touch, the ONE eligibility rule of `find_near_duplicates`,
        `tag_counts`, `retag` and (as `tidy_refusal`) `merge_memories`. Live general-lane memories
        that are no document text and not another agent's: not the attachment lane, no chat
        namespace, not the Front Office knowledge, no document type, no `doc_tag` (a learned
        document's section is a record of its source, and its tag is what deletes the document as
        one unit), no `origin` (stored on another agent's request; its text is that request's)."""
        return and_(
            Memory.is_deleted == False,  # noqa: E712
            not_attachment_lane(),
            not_chat_lane(),
            not_front_office_lane(),
            _not_document_memory(),
            or_(Memory.meta["doc_tag"].astext.is_(None), Memory.meta["doc_tag"].astext == ""),
            or_(Memory.meta["origin"].astext.is_(None), Memory.meta["origin"].astext == ""),
        )

    @staticmethod
    def tidy_refusal(meta: Optional[Dict[str, Any]], is_deleted: bool = False) -> Optional[str]:
        """Why a memory may NOT be merged, or None. The same rows `_tidy_rows` leaves out, plus a
        memory stored on another agent's request (`origin`): its text is that request's, and a
        merge would fold it into one of the user's own."""
        meta = meta or {}
        if is_deleted:
            return "it is already deleted"
        # The rule `_tidy_rows` applies in SQL: a value counts as present unless it is missing
        # (`None`) or exactly the empty string, so a whitespace-only one refuses as well, and so does
        # any other JSON value (`false`, `0`, `[]`, `{}`: their `->>` text is not ''). Fail closed.
        def _present(key):
            return meta.get(key) not in (None, "")
        if _present("doc_tag") or str(meta.get("type") or "") in _DOCUMENT_MEMORY_TYPES:
            return "it is a section of a learned document"
        source = meta.get("source")
        if source == ATTACHMENT_EPHEMERAL_SOURCE:
            return "it belongs to the ephemeral attachment lane"
        if is_chat_source(source):
            return "it was learned inside a messenger chat with a contact"
        if is_front_office_source(source):
            return "it is Front Office knowledge"
        if _present("origin"):
            return "it was stored on another agent's request"
        return None

    async def find_near_duplicates(
        self,
        user_scope_id: Optional[UUID],
        min_similarity: float,
        limit: int = 10,
        candidate_cap: int = 1000,
    ) -> List[Dict[str, Any]]:
        """Pairs of memories of ONE scope whose memory-level vectors are at least `min_similarity`
        apart in cosine, `[{a, b, similarity}]`, most similar first, `a < b`.

        A pgvector self-join over the newest `candidate_cap` tidy-able rows (`_tidy_rows`) of the
        scope, comparing only vectors of the same embedding model: about
        candidate_cap^2/2 distances, measured at 1.16 s for a 868-row table, so a run's cost stays
        bounded however large the store grows. The graph's `connections` table is no source for
        this: on a real store none of the 30 pairs at 0.95 or above had an edge there. Fails
        CLOSED: a missing scope raises, it never means "every scope"."""
        if user_scope_id is None:
            raise ValueError("find_near_duplicates needs a user scope")
        from sqlalchemy.orm import aliased
        cand = (
            select(Memory.id.label("id"), Memory.embedding.label("embedding"),
                   Memory.embedding_model.label("model"))
            .where(and_(
                Memory.user_scope_id == user_scope_id,
                Memory.embedding.isnot(None),
                self._tidy_rows(),
            ))
            .order_by(Memory.created_at.desc())
            .limit(max(2, int(candidate_cap)))
        ).subquery("tidy_candidates")
        a = aliased(cand, name="a")
        b = aliased(cand, name="b")
        distance = a.c.embedding.cosine_distance(b.c.embedding)
        stmt = (
            select(a.c.id.label("a_id"), b.c.id.label("b_id"), (1 - distance).label("similarity"))
            .select_from(a)
            .join(b, and_(a.c.id < b.c.id, a.c.model == b.c.model))
            .where(distance <= 1.0 - float(min_similarity))
            .order_by(distance)
            .limit(max(1, int(limit)))
        )
        result = await self.db.execute(stmt)
        return [{"a": str(r.a_id), "b": str(r.b_id), "similarity": float(r.similarity)}
                for r in result.all()]

    async def tag_counts(self, user_scope_id: Optional[UUID]) -> Dict[str, int]:
        """How many tidy-able memories of ONE scope carry each tag. A missing scope raises."""
        if user_scope_id is None:
            raise ValueError("tag_counts needs a user scope")
        result = await self.db.execute(
            select(Memory.meta["tags"]).where(and_(Memory.user_scope_id == user_scope_id, self._tidy_rows())))
        counts: Dict[str, int] = {}
        for (tags,) in result.all():
            for t in (tags if isinstance(tags, list) else []):
                t = str(t or "").strip().lower()
                if t:
                    counts[t] = counts.get(t, 0) + 1
        return counts

    async def _reembed_memory_level(self, memory: Memory) -> None:
        """Recompute the memory-level vector with the canonical formula (content head + tags)
        after the tags changed. The chunk vectors embed the content alone and stay as they are."""
        content = self.crypto.decrypt(memory.encrypted_content, memory.nonce)
        summary = _memory_summary_text(content, (memory.meta or {}).get("tags", []))
        memory.embedding = await self.embeddings.embed(summary, prefix="passage")
        memory.embedding_model = self.embeddings.model_name

    async def merge_memories(
        self,
        keep_id: UUID,
        drop_ids: List[UUID],
        user_scope_id: Optional[UUID],
        content: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Fold `drop_ids` into `keep_id`. Every id must belong to the scope (a foreign id reads as
        not found), and none may be refused by `tidy_refusal`; nothing is written unless all pass.

        The keeper gets the union of the tags and `merged_from` (the dropped ids); with `content`
        its text is rewritten as `update_memory` rewrites it, without it the text stays and only
        the memory-level vector follows the new tags. Each dropped row gets `merged_into` and is
        SOFT-deleted, so a restore stays possible. Raises ValueError on any refusal."""
        if user_scope_id is None:
            raise ValueError("merge_memories needs a user scope")
        keep_id = UUID(str(keep_id))
        drops = list(dict.fromkeys(UUID(str(d)) for d in (drop_ids or [])))
        if not drops:
            raise ValueError("nothing to merge: no memory to drop was named")
        if keep_id in drops:
            raise ValueError("a memory cannot be merged into itself")
        wanted = [keep_id] + drops
        result = await self.db.execute(
            select(Memory).where(and_(Memory.id.in_(wanted), Memory.user_scope_id == user_scope_id)))
        found = {m.id: m for m in result.scalars().all()}
        for mid in wanted:
            m = found.get(mid)
            if m is None:
                raise ValueError(f"Memory {mid} not found")
            why = self.tidy_refusal(m.meta, bool(m.is_deleted))
            if why:
                raise ValueError(f"Memory {mid} cannot be merged: {why}")

        keeper = found[keep_id]
        tags: List[str] = []
        for m in [keeper] + [found[d] for d in drops]:
            for t in (m.meta or {}).get("tags") or []:
                t = str(t or "").strip().lower()
                if t and t not in tags:
                    tags.append(t)
        tags = expand_tags_with_links(tags, user_scope_id)
        before = dict(keeper.meta or {})
        merged_from = [str(x) for x in (before.get("merged_from") or [])]
        merged_from += [str(d) for d in drops if str(d) not in merged_from]
        keeper.meta = pin_namespace(before, {**before, "tags": tags, "merged_from": merged_from})
        rewritten = bool((content or "").strip())
        if rewritten:
            await self.update_memory(keep_id, content=content.strip(), user_scope_id=user_scope_id)
        else:
            await self._reembed_memory_level(keeper)
            keeper.updated_at = datetime.utcnow()
        for d in drops:
            m = found[d]
            m.meta = {**(m.meta or {}), "merged_into": str(keep_id)}
            m.is_deleted = True
            m.updated_at = datetime.utcnow()
        await self.db.flush()
        logger.info("Merged %d memories into %s (scope %s)", len(drops), keep_id, user_scope_id)
        return {"kept": str(keep_id), "dropped": [str(d) for d in drops], "tags": tags,
                "content_rewritten": rewritten}

    async def retag(self, user_scope_id: Optional[UUID], from_tag: str, to_tag: str) -> int:
        """Replace `from_tag` with `to_tag` on the tidy-able memories of ONE scope; returns how
        many changed. Metadata only: tags are normalised as `update_memory` normalises them, and the
        memory-level vector is recomputed because its text is content head plus tags. Per scope."""
        if user_scope_id is None:
            raise ValueError("retag needs a user scope")
        src = str(from_tag or "").strip().lower()
        dst = str(to_tag or "").strip().lower()
        if not src or not dst:
            raise ValueError("retag needs a tag to replace and a tag to replace it with")
        if src == dst:
            raise ValueError("the two tags are the same")
        # Matched case-insensitively, as `tag_counts` counts: stores older than the tag
        # normalisation hold mixed-case tags ("Project-X"), and a JSONB containment test would
        # leave those behind while the offer counted them. Two steps: the scope's tag arrays
        # (light), then the matching rows.
        tagged = await self.db.execute(select(Memory.id, Memory.meta["tags"]).where(and_(
            Memory.user_scope_id == user_scope_id, self._tidy_rows())))
        ids = [mid for mid, tags in tagged.all()
               if isinstance(tags, list) and any(str(t or "").strip().lower() == src for t in tags)]
        if not ids:
            return 0
        result = await self.db.execute(select(Memory).where(and_(
            Memory.id.in_(ids), Memory.user_scope_id == user_scope_id, self._tidy_rows())))
        changed = 0
        for m in result.scalars().all():
            before = dict(m.meta or {})
            old = [str(t or "").strip().lower() for t in before.get("tags") or []]
            if src not in old:
                continue
            tags = expand_tags_with_links([dst if t == src else t for t in old if t],
                                          user_scope_id)
            m.meta = pin_namespace(before, {**before, "tags": tags})
            await self._reembed_memory_level(m)
            m.updated_at = datetime.utcnow()
            changed += 1
        await self.db.flush()
        logger.info("Retagged %d memories %r -> %r (scope %s)", changed, src, dst, user_scope_id)
        return changed

    async def list_memories(
        self,
        limit: int = 50,
        offset: int = 0,
        include_deleted: bool = False,
        tag_filter: Optional[List[str]] = None,
        type_filter: Optional[str] = None,
        user_scope_id: Optional[UUID] = None,
        chat_key: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        List memories with pagination and filters.

        Args:
            limit: Maximum number of results
            offset: Offset for pagination
            include_deleted: Include soft-deleted memories
            tag_filter: Filter by tags
            type_filter: Filter by type
            user_scope_id: Filter by user scope (only show user's memories)
            chat_key: list ONE chat namespace instead of the general lane (see `search`)

        Returns:
            List of memory dicts (without content)
        """
        conditions = [Memory.is_deleted == include_deleted, not_attachment_lane()]
        if chat_key:
            conditions.append(in_chat_lane(chat_key))
        else:
            conditions.append(not_chat_lane())
        if user_scope_id is not None:
            conditions.append(Memory.user_scope_id == user_scope_id)

        query = (
            select(Memory)
            .where(and_(*conditions))
            .options(selectinload(Memory.chunks))
        )
        if type_filter:
            query = query.where(Memory.meta["type"].astext == type_filter)
        # Note: Tag filtering with JSONB requires specific operators
        # For simplicity, we filter in Python after fetching
        query = query.order_by(Memory.updated_at.desc()).offset(offset).limit(limit)
        result = await self.db.execute(query)
        memories = result.unique().scalars().all()

        # Apply tag filter if specified (case-insensitive)
        if tag_filter:
            # Normalize filter tags to lowercase
            normalized_filter = [t.strip().lower() for t in tag_filter if t and t.strip()]
            memories = [
                m for m in memories
                if any(
                    filter_tag in [t.lower() for t in (m.meta or {}).get("tags", [])]
                    for filter_tag in normalized_filter
                )
            ]

        return [m.to_dict() for m in memories]


# Auto-capture: trigger patterns (user or assistant says "remember", etc.)
_AUTO_CAPTURE_TRIGGERS = [
    r"\bremember\b", r"\bspeichern\b", r"\bnotieren\b", r"\bmerken\b",
    r"\bprefer\b", r"\bimportant\b", r"\bwichtig\b", r"\bdecision\b",
    r"\bentscheidung\b", r"\bwill use\b", r"\bbudeme\b", r"\balways\b",
    r"\bnever\b", r"\bimmer\b", r"\bnie\b",
]
_AUTO_CAPTURE_RE = re.compile("|".join(f"({p})" for p in _AUTO_CAPTURE_TRIGGERS), re.I)


async def auto_capture_memory(
    user_input: str,
    assistant_response: str,
    user_scope_id: Optional[UUID],
    max_candidates: int = 1,
    dedupe_threshold: float = 0.95,
) -> int:
    """
    Optionally store high-value snippets from the exchange into the Memory-DB.
    Runs trigger filter; optionally dedupes; ingests at most max_candidates.
    Returns number of memories stored (0 or 1).
    """
    if user_scope_id is None:
        return 0
    combined = f"{user_input or ''}\n{assistant_response or ''}"
    if len(combined.strip()) < 10 or len(combined) > 2000:
        return 0
    if not _AUTO_CAPTURE_RE.search(combined):
        return 0
    # Use assistant response as candidate (or first 400 chars of combined)
    candidate = (assistant_response or "").strip()[:500]
    if not candidate or len(candidate) < 15:
        return 0
    # Skip if looks like injected context
    if "<relevant-memories>" in candidate or "[Source " in candidate:
        return 0

    async with get_db(user_scope_id=user_scope_id) as db:
        pipeline = RagPipeline(db)
        # Dedupe: if very similar chunk exists, skip
        try:
            existing = await pipeline.search(
                candidate, k=1, threshold=dedupe_threshold, user_scope_id=user_scope_id
            )
            if existing:
                return 0
        except Exception:
            pass
        await pipeline.ingest(
            content=candidate,
            metadata={"title": "Auto-capture", "source": "auto_capture", "type": "note"},
            user_scope_id=user_scope_id,
            auto_connect=False,
        )
    return 1


_MAX_FACTS_PER_COMPACTION = 12   # a derailed model spewing 50 lines gets cut
_FACT_MIN_CHARS = 15
_FACT_MAX_CHARS = 500
# Markers that never belong in a durable fact (model meta-output, injected
# context echoes, nested protocol lines)
_FACT_JUNK_MARKERS = ("no_reply", "<think", "[source ", "[chat source ", "<relevant-memories",
                      "as an ai", "final check", "memory:")


def _build_compaction_prompt(conversation: str, date_str: str, *,
                             chat: Optional[ChatNamespace] = None) -> str:
    """The fact-extraction prompt. Rules sharpened after a live review of a
    learning run (2026-07-15): facts must be SELF-CONTAINED (each is retrieved
    alone), volatile facts must be DATED, conversation state is not a memory,
    and long-known basics should not be re-stored.

    With ``chat`` the same prompt learns about the PERSON in one messenger chat
    instead of about the user: only the opening changes, the rule block is the
    same. The opening also forbids facts about the account owner, the assistant
    and third parties, because a chat namespace holds what one person said, and
    a fact about the owner learned there would be the one thing that must not
    live in a lane the owner's own agent never reads."""
    if chat is None:
        opening = (
            "You are storing durable memories from this chat. Read the conversation below and output concrete facts worth remembering: "
            "user preferences, name, decisions, events, technical choices, or anything the user would want recalled later. "
        )
    else:
        opening = (
            f"You are storing durable memories about the person the assistant is talking to in this chat: {chat.label}. "
            f"Their messages are labelled '{chat.label}:', the assistant's replies 'Assistant:'; the assistant's owner is not part of this chat. "
            "Read the conversation below and output concrete facts worth remembering about this person and what was agreed with them: "
            "how they want to be addressed, their preferences, decisions, agreed dates and commitments, anything the assistant should know the next time this person writes. "
            "Name the person in every fact. Do NOT store facts about the assistant's owner, about the assistant itself, or about third parties. "
        )
    return (
        f"Today is {date_str}. "
        + opening +
        'Output each fact as: MEMORY: "fact in English" [tag1, tag2]. '
        "Use 1-3 relevant tags per memory (e.g. preferences, work, personal, project-x, decisions). Tags help filter in the memory graph. "
        "GROUNDING (critical): store ONLY facts the user STATED explicitly or that are directly evidenced in the conversation. "
        "Do NOT infer or invent habits, routines, schedules, preferences, or numbers that were not stated. "
        "Do NOT turn an exploratory, hypothetical, or philosophical remark into a durable preference or routine. "
        "Preserve the user's exact wording for named concepts; do not paraphrase or guess spellings. "
        "If you are not sure a fact was actually stated, leave it out. "
        "SELF-CONTAINED (critical): each fact is retrieved ALONE later - it must be understandable without the other facts or this chat. "
        "Name the subject explicitly in every fact (write the patent number, never 'the patent'; write 'paragraph 4.7 of the Pro FIT guideline', never just 'paragraph 4.7'). No references that point outside the fact. "
        f"DATES: convert relative time to absolute dates ('currently', 'next week', 'yesterday'). Snapshot facts that will drift (finances, funding status, ongoing plans) must carry 'as of {date_str}' inside the fact text. "
        "DURABILITY: do NOT store short-lived conversation state or open todos (e.g. 'has not sent the email yet', 'will let me know when ready') - only facts that will still be true and useful months from now. "
        "NOVELTY: do not re-store long-established basics (the user's name, their company) unless they changed or are genuinely new in this conversation. "
        "Do not output meta-commentary (e.g. no \"final check\", \"compliance\", or \"retention policy\"). "
        f"Reply with exactly NO_REPLY if there is nothing concrete to store.\n\n"
        "--- Conversation ---\n"
        f"{conversation}\n"
        "---\n\n"
        "Output MEMORY: \"...\" [tags] lines or NO_REPLY."
    )


def _apply_fact_gates(memory_tuples: List[Tuple[str, List[str]]]):
    """Model-independent guardrails between parse and ingest: length bounds,
    junk-marker rejection and a per-run cap, so a weak model cannot flood the
    memory store with garbage. Returns (kept, rejected) where rejected is a
    list of (preview, reason)."""
    kept: List[Tuple[str, List[str]]] = []
    rejected: List[Tuple[str, str]] = []
    for content, tags in memory_tuples:
        c = " ".join((content or "").split())
        reason = None
        if len(c) < _FACT_MIN_CHARS:
            reason = "too_short"
        elif len(c) > _FACT_MAX_CHARS:
            reason = "too_long"
        else:
            lowered = c.lower()
            if any(m in lowered for m in _FACT_JUNK_MARKERS):
                reason = "junk_marker"
        if reason is None and len(kept) >= _MAX_FACTS_PER_COMPACTION:
            reason = "cap"
        if reason:
            rejected.append((c[:80], reason))
        else:
            kept.append((c, tags))
    return kept, rejected


def _parse_memory_reply(reply: str) -> List[Tuple[str, List[str]]]:
    """
    Parse compaction LLM reply for MEMORY: "..." [tag1, tag2] or MEMORY: "..." lines.
    Returns list of (content, tags) tuples; NO_REPLY or no MEMORY lines => [].
    Tags are optional; format: MEMORY: "content" [tag1, tag2]. If no tags, returns [].
    """
    if not reply or not reply.strip():
        return []
    # A reasoning model drafts MEMORY: lines inside its reasoning too: never persisted.
    reply = strip_think_blocks(reply)
    if not reply.strip():
        return []
    reply_upper = reply.strip().upper()
    if "NO_REPLY" in reply_upper and "MEMORY:" not in reply_upper:
        return []
    out: List[Tuple[str, List[str]]] = []
    # Match: MEMORY: "content" [tag1, tag2] or MEMORY: "content" or MEMORY: 'content'
    tag_suffix_re = re.compile(r'\s+\[([^\]]*)\]$')
    for line in reply.splitlines():
        line = line.strip()
        if not line.upper().startswith("MEMORY:"):
            continue
        rest = line[7:].strip()
        # Extract optional tags from suffix [tag1, tag2]
        tags: List[str] = []
        tag_match = tag_suffix_re.search(rest)
        if tag_match:
            tags = [t.strip().lower() for t in tag_match.group(1).split(",") if t.strip()]
            rest = rest[: tag_match.start()].strip()
        # Extract quoted content
        if rest.startswith('"') and rest.endswith('"'):
            content = rest[1:-1].replace('\\"', '"')
        elif rest.startswith("'") and rest.endswith("'"):
            content = rest[1:-1].replace("\\'", "'")
        else:
            content = rest
        if content:
            out.append((content, tags))
    return out


def _load_compaction_state() -> Dict[str, int]:
    """Load last_compaction_at_turn per session_id from compaction_state.json. Raises OSError
    when the file is there and cannot be read: the caller writes the state back, and an empty
    one would take the count of every other chat with it."""
    import json
    from vaf.core.secure_store import read_past_a_writer
    try:
        state = json.loads(read_past_a_writer(Path(Config.APP_DIR) / "compaction_state.json"))
    except (FileNotFoundError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def _save_compaction_state(state: Dict[str, int]) -> None:
    """Save compaction state to compaction_state.json."""
    try:
        import json
        from vaf.core.secure_store import atomic_write_bytes
        path = Path(Config.APP_DIR) / "compaction_state.json"
        atomic_write_bytes(path, json.dumps(state, indent=2).encode("utf-8"), keep_mode=True)
    except Exception as e:
        logger.warning("Failed to save compaction state: %s", e)


async def delete_account_memories(user_scope_id: Any) -> int:
    """Delete every memory of one account for good (vaf/core/account_data.py); chunks and
    connections go with them (ON DELETE CASCADE). The account is a filter of the statement and
    the session's row-level scope, never one of the two alone. Without an account, or with a
    scope the column cannot hold, nothing is deleted: rows without a scope are nobody's."""
    text_scope = str(user_scope_id or "").strip()
    if not text_scope:
        raise ValueError("the memories of no account cannot be deleted")
    try:
        scope = UUID(text_scope)
    except ValueError:
        return 0                                # the column holds UUIDs: it has no memory
    async with get_db(user_scope_id=str(scope)) as db:
        result = await db.execute(delete(Memory).where(Memory.user_scope_id == scope))
        return result.rowcount or 0


async def reown_memories(former: Sequence[str], user_scope_id: str) -> int:
    """Give every memory kept under one of the scopes `former` to `user_scope_id`, its chunks with
    it, in one transaction; how many. For the machine owner's earlier scopes
    (vaf/auth/owner_data.py). Through the owner connection: the app role's row policy lets no
    row change its account. A memory keeps the time it was last changed."""
    from vaf.memory.database import get_owner_db
    scope = UUID(str(user_scope_id))
    old = []
    for text_scope in former:
        try:
            old.append(UUID(str(text_scope)))
        except ValueError:
            pass                                # the column holds UUIDs: it has no memory
    if not old:
        return 0
    # Written from the memories before; the next turn writes it from all of them. First, so that
    # one that cannot be removed now stops the move, and the next start repeats both.
    cache = Path(Config.APP_DIR) / "user_profile_cache" / f"{user_scope_id}.txt"
    async with get_owner_db() as db:
        moved = (await db.execute(
            update(Memory).where(Memory.user_scope_id.in_(old))
            .values(user_scope_id=scope, updated_at=Memory.updated_at)
            .execution_options(synchronize_session=False))).rowcount or 0
        await db.execute(update(Chunk).where(Chunk.user_scope_id.in_(old)).values(user_scope_id=scope)
                         .execution_options(synchronize_session=False))
        if moved:
            cache.unlink(missing_ok=True)
    return moved


def forget_compaction_state(session_ids: List[str]) -> None:
    """These chats are gone from their place: a new chat that gets such an id counts its turns
    from the start, and the old number would keep it from being summarized until it passed it.
    Raises when the file is there and cannot be read or written."""
    import json
    from vaf.core.secure_store import atomic_write_bytes, read_past_a_writer
    path = Path(Config.APP_DIR) / "compaction_state.json"
    try:
        state = json.loads(read_past_a_writer(path))
    except FileNotFoundError:
        return
    if not isinstance(state, dict):
        raise ValueError(f"{path.name} does not hold the state of the chats")
    kept = {sid: turn for sid, turn in state.items() if sid not in set(session_ids)}
    if len(kept) != len(state):
        atomic_write_bytes(path, json.dumps(kept, indent=2).encode("utf-8"), keep_mode=True)


def _compaction_log(message: str, session_id: str = "", **kwargs: Any) -> None:
    """Append one line to memory.log with [COMPACTION] prefix."""
    extra = " ".join(f"{k}={v}" for k, v in kwargs.items())
    append_domain_log("memory", f"[COMPACTION] {message} session_id={session_id} {extra}".strip())


def _format_compaction_dialogue(dialogue: List[Tuple[Any, Any]], max_chars: int = 12000, *,
                                user_label: str = "User") -> str:
    """The transcript a compaction reads: the newest user and assistant lines that fit
    `max_chars`, oldest first, one line each. `user_label` names the human side - "User"
    for the account owner, the person's name for a messenger chat with a contact. A request
    another agent wrote, and what answered it, is left out (`agent_origin`)."""
    user_label = clean_label(user_label) or "User"
    # A turn another agent asked for, and its answer, is no fact about the user to keep.
    from vaf.core.agent_origin import without_agent_requests
    dialogue = without_agent_requests(list(dialogue))
    lines: List[str] = []
    total = 0
    for role, content in reversed(dialogue):
        role_l = (role or "").strip().lower()
        if role_l not in ("user", "assistant"):
            continue
        content = (content or "").strip()
        if not content and role_l != "user":
            continue
        prefix = f"{user_label}: " if role_l == "user" else "Assistant: "
        line = prefix + content.replace("\n", " ").strip()
        if total + len(line) + 2 > max_chars:
            break
        lines.append(line)
        total += len(line) + 2
    lines.reverse()
    return "\n\n".join(lines) if lines else ""


def _build_compaction_conversation_excerpt(agent: Any, max_chars: int = 12000) -> str:
    """
    Build a readable transcript for compaction from the agent's session history.
    Only user prompts and assistant replies are included; no system messages,
    no tool calls, and no tool results. The model sees only the dialogue.
    """
    history = getattr(agent, "history", None) or []
    if not history:
        return ""
    # A credential the person handed over in this chat never becomes a learned fact: the
    # compaction can run before the next turn has scrubbed what was said after the store call
    # (vaf/core/forget_secrets.py).
    from vaf.core.forget_secrets import scrub_text, session_env
    forgotten = session_env(getattr(agent, "current_session_id", None))
    return _format_compaction_dialogue(
        [(msg.get("role"), scrub_text(msg.get("content"), forgotten)) for msg in history], max_chars)


def session_dialogue_excerpt(session_id: str, *, user_label: str = "Contact",
                             max_chars: int = 12000) -> str:
    """The same transcript, read from the STORED session instead of the live agent.

    A chat with a contact must learn from this and never from `agent.history`: the live
    history holds the Front Office wrapper around the person's message (the anti-injection
    preamble and the contact's own file), while the session file holds what the person
    actually wrote, and the agent is a no-op reload when it already sits on that session.
    Returns "" when the session cannot be read: no transcript, no learning."""
    try:
        from vaf.core.session import SessionManager, model_text
        messages = getattr(SessionManager().load(session_id), "messages", None) or []
    except Exception:
        return ""
    # A failed or stopped turn's stored text is no fact about anybody: the error carries the
    # owner's internals, and what a contact chat learns is read back into that chat's turns.
    # `model_text` leaves such a message out and takes such a failure off an answer.
    dialogue = [(getattr(m, "role", None), text) for m in messages
                if (text := model_text(m)) is not None]
    return _format_compaction_dialogue(dialogue, max_chars, user_label=user_label)


def _trim_telegram_history_after_compaction(session_id: str, current_turn_count: int, keep_user_turns: int) -> None:
    """
    Keep Telegram session history bounded after each Memory Learning run.
    Retains only the newest `keep_user_turns` user turns (+ their following replies/events).
    """
    sid = str(session_id or "")
    if not sid.startswith("telegram_"):
        return
    keep_turns = max(1, int(keep_user_turns or 1))
    try:
        from vaf.core.session import SessionManager
        sm = SessionManager()
        sess = sm.load(sid)
        msgs = list(getattr(sess, "messages", []) or [])
        if not msgs:
            return

        user_seen = 0
        start_idx = 0
        found_cutoff = False
        for idx in range(len(msgs) - 1, -1, -1):
            if getattr(msgs[idx], "role", None) == "user":
                user_seen += 1
                if user_seen >= keep_turns:
                    start_idx = idx
                    found_cutoff = True
                    break
        if not found_cutoff:
            return

        pruned = msgs[start_idx:]
        if len(pruned) >= len(msgs):
            return
        sess.messages = pruned
        if not isinstance(getattr(sess, "runtime_state", None), dict):
            sess.runtime_state = {}
        sess.runtime_state["history_trimmed_at_turn"] = int(current_turn_count)
        sess.runtime_state["history_trimmed_keep_user_turns"] = int(keep_turns)
        sm.save(sess)
        _compaction_log(
            "COMPACTION_HISTORY_TRIM",
            session_id=sid,
            before=str(len(msgs)),
            after=str(len(pruned)),
            keep_user_turns=str(keep_turns),
        )
    except Exception as e:
        _compaction_log("COMPACTION_HISTORY_TRIM_FAIL", session_id=sid, error=str(e)[:200])


def run_session_compaction_sync(
    agent: Any,
    user_scope_id: Optional[UUID],
    session_id: str,
    current_turn_count: int,
    *,
    conversation: Optional[str] = None,
    source: Optional[str] = None,
    chat: Optional[ChatNamespace] = None,
) -> None:
    """
    Run session compaction if interval reached: inject prompt, parse MEMORY:/NO_REPLY, ingest to RAG.
    Does not append compaction reply to chat history or UI.
    Runs for main user sessions (Web, Telegram, WhatsApp, Discord), for A2A rooms, and with
    ``chat`` for a messenger chat with a contact, which learns into its own namespace
    (`source = chat/<session id>`, vaf/memory/lanes.py): the prompt asks about the person in
    that chat, the dedup check looks only inside the namespace, the user-profile cache is not
    refreshed (it feeds every system prompt and must not carry a contact's facts), and the
    transcript MUST come in through ``conversation`` from the stored session. The runner
    decides who learns where with `ChatNamespace.from_task`; a chat run with no transcript
    skips without a model call.

    ``conversation`` supplies the transcript instead of reading it off the agent. A room
    turn MUST pass it: `agent.history` at that moment holds only that turn's conversation
    of its own, which starts empty every turn (the runner's turn binding), while what the
    room said over time is in its frames; and one process serves every tenant, so a
    history read off the shared agent is never the right account's by construction. A
    caller that has its own transcript is also the only caller that can label the
    speakers, which a group chat needs and a two-party chat does not.

    ``source`` overrides the value written into each memory's `meta["source"]`. It is the
    provenance handle: `delete_memories_by_source_scope` already deletes by exactly this
    field, so a caller that names its own source can also take back everything it taught
    if the conversation it learned from turns out to be wrong. Foreign agents speak in a
    room, and a fact learned from one of them has to stay findable.
    """
    if not Config.get("memory_enabled", True) or not Config.get("memory_compaction_enabled", True):
        return
    interval = int(Config.get("memory_compaction_interval", 15))
    state = _load_compaction_state()
    last = state.get(session_id, 0)
    if current_turn_count - last < interval:
        _compaction_log("COMPACTION_SKIP", session_id=session_id, turn_count=str(current_turn_count), last=str(last), interval=str(interval), reason="interval_not_reached")
        return
    if chat is not None:
        if not (conversation or "").strip():
            _compaction_log("COMPACTION_SKIP", session_id=session_id, turn_count=str(current_turn_count), reason="chat_no_transcript")
            return
        source = source or chat.source
    _compaction_log("COMPACTION_START", session_id=session_id, turn_count=str(current_turn_count), last=str(last), interval=str(interval))

    # Track whether we sent a terminal UI update (completed/error). Finally-block will send one if we didn't, so the UI never stays stuck.
    ui_terminated = [False]  # list to allow assignment in nested function

    def _notify_ui(status: str, message: str, memories_saved: int = 0) -> None:
        try:
            if not session_id:
                return
            from vaf.core.agent_events import publish
            # SECURITY (user isolation): an event of this chat, so the learning banner reaches
            # the chat's viewers rather than every connected client (a broadcast exposed another
            # user's session id + "saved N memories" activity). VAF's web interface adds the
            # camelCase sessionId the frontend cross-session filter needs. The agent whose chat
            # is compacted publishes it, so its own listeners hear it too.
            publish(agent, "memory_learning", {
                "status": status,
                "session_id": session_id,
                "memories_saved": memories_saved,
                "message": message,
            }, session_id=session_id, user_scope_id=str(user_scope_id) if user_scope_id else None)
            ui_terminated[0] = True
        except Exception:
            pass

    def _schedule_profile_refresh() -> None:
        """The known_facts cache of every system prompt is rebuilt after a compaction that
        learned about the USER. A chat run learned about someone else, into a lane that
        cache never reads, so a refresh would only be wasted work. Runs in the background so
        the queue worker is never blocked and the web server never affected."""
        if chat is not None:
            return

        def _refresh_bg():
            try:
                refresh_user_profile_summary(user_scope_id)
            except Exception as ex:
                logger.debug("User profile summary refresh failed: %s", ex)
        threading.Thread(target=_refresh_bg, daemon=True).start()

    try:
        # Broadcast to WebUI: Memory Learning started
        try:
            if session_id:
                from vaf.core.agent_events import publish
                publish(agent, "memory_learning", {
                    "status": "started",
                    "session_id": session_id,
                    "message": "Memory Learning in progress... Analyzing conversation for important facts."
                }, session_id=session_id,
                    user_scope_id=str(user_scope_id) if user_scope_id else None)
        except Exception:
            pass

        date_str = datetime.utcnow().strftime("%Y-%m-%d")
        conversation = conversation if conversation is not None else \
            _build_compaction_conversation_excerpt(agent)
        if conversation:
            prompt = _build_compaction_prompt(conversation, date_str, chat=chat)
        else:
            prompt = (
                "Session nearing compaction. Store durable memories now. "
                f"Write any lasting notes to memory/{date_str}.md. "
                'Output each fact as MEMORY: "fact in English" [tag1, tag2]. Use 1-3 tags per memory. Reply with NO_REPLY if nothing to store.'
            )
        try:
            reply = agent._generate_for_compaction(prompt)
        except Exception as e:
            logger.warning("Compaction LLM call failed: %s", e)
            _compaction_log("COMPACTION_LLM_FAIL", session_id=session_id, error=str(e)[:200])
            _notify_ui("error", "Memory Learning failed. Will retry later.")
            return
        memory_tuples = _parse_memory_reply(reply)
        # Model-independent guardrails: length bounds, junk markers, per-run
        # cap - a weak model must not be able to flood the store.
        memory_tuples, _rejected = _apply_fact_gates(memory_tuples)
        for _preview, _reason in _rejected:
            _compaction_log("COMPACTION_FACT_REJECT", session_id=session_id,
                            reason=_reason, preview=_preview)
        if not memory_tuples:
            _compaction_log("COMPACTION_NO_REPLY", session_id=session_id)
            state[session_id] = current_turn_count
            _save_compaction_state(state)
            _trim_telegram_history_after_compaction(
                session_id=session_id,
                current_turn_count=current_turn_count,
                keep_user_turns=interval,
            )
            _notify_ui("completed", "Memory Learning complete! No new facts to remember.", 0)
            _schedule_profile_refresh()
            return
        _counts = {"ingested": 0, "deduped": 0}

        async def _ingest_all() -> None:
            async with get_db(user_scope_id=user_scope_id) as db:
                pipeline = RagPipeline(db)
                for content, tags in memory_tuples:
                    if not content or not content.strip():
                        continue
                    # Dedup gate (same primitive as the auto-capture lane,
                    # singleton embedding service - charter-safe): a near-
                    # identical chunk in this scope means the fact is already
                    # known ("User's name is Alice" must not accumulate).
                    try:
                        # A chat run dedups inside its own namespace, never against the
                        # owner's memories (and the owner's run never against a chat's).
                        # Pure cosine (hybrid=False), as the memory_save check: the hybrid
                        # fusion returns rank values no threshold can read, and its lexical
                        # lane admits any row sharing one token, which in a small namespace
                        # would make the first fact the only fact.
                        existing = await pipeline.search(
                            content.strip(), k=1, threshold=0.95,
                            user_scope_id=user_scope_id, hybrid=False,
                            chat_key=(chat.key if chat is not None else None),
                        )
                        if existing:
                            _counts["deduped"] += 1
                            _compaction_log("COMPACTION_DEDUP_SKIP",
                                            session_id=session_id,
                                            preview=content.strip()[:80])
                            continue
                    except Exception:
                        pass  # dedup is best-effort, never blocks ingestion
                    meta: Dict[str, Any] = {
                        "source": source or f"memory/{date_str}",
                        "type": "conversation",  # From 15-message compaction; orange in graph
                    }
                    if tags:
                        meta["tags"] = tags
                    else:
                        meta["tags"] = ["compaction"]  # Fallback so memories are filterable
                    if chat is not None:
                        meta.update(chat.as_meta())
                    await pipeline.ingest(
                        content=content.strip(),
                        metadata=meta,
                        user_scope_id=user_scope_id,
                        auto_connect=False,
                        keep_namespace=chat is not None,
                    )
                    _counts["ingested"] += 1

        # Run in a daemon thread with timeout - never block the queue worker
        def _run_ingest():
            try:
                asyncio.run(_ingest_all())
            except Exception as e:
                logger.warning("Compaction ingest inner error: %s", e)

        try:
            thread = threading.Thread(target=_run_ingest, daemon=True)
            thread.start()
            thread.join(timeout=30)  # Wait max 30s
            if thread.is_alive():
                logger.warning("Compaction ingest timed out (30s) - continuing without waiting")
                _compaction_log("COMPACTION_TIMEOUT", session_id=session_id)
        except Exception as e:
            logger.warning("Compaction ingest failed: %s", e)
            _compaction_log("COMPACTION_INGEST_FAIL", session_id=session_id, error=str(e)[:200])
        _compaction_log("COMPACTION_DONE", session_id=session_id,
                        memories=str(_counts["ingested"]),
                        deduped=str(_counts["deduped"]),
                        rejected=str(len(_rejected)), date=date_str)
        state[session_id] = current_turn_count
        _save_compaction_state(state)

        # Save last_compaction_at_turn in session.runtime_state for UI display
        try:
            from vaf.core.session import SessionManager
            _sm = SessionManager()
            _session = _sm.load(session_id)
            if not hasattr(_session, 'runtime_state') or _session.runtime_state is None:
                _session.runtime_state = {}
            _session.runtime_state["last_compaction_at_turn"] = current_turn_count
            _sm.save(_session)
        except Exception as e:
            logger.debug("Failed to save compaction turn to session: %s", e)

        _trim_telegram_history_after_compaction(
            session_id=session_id,
            current_turn_count=current_turn_count,
            keep_user_turns=interval,
        )

        _notify_ui("completed", f"Memory Learning complete! Saved {len(memory_tuples)} memories.", len(memory_tuples))
        _schedule_profile_refresh()

    except Exception as e:
        logger.exception("Session compaction failed: %s", e)
        _compaction_log("COMPACTION_FAIL", session_id=session_id, error=str(e)[:200])
        _notify_ui("error", "Memory Learning failed. Will retry later.")
    finally:
        # Ensure UI never stays on "in progress" if we didn't send completed/error (e.g. crash or push_update dropped)
        if not ui_terminated[0]:
            _notify_ui("completed", "Memory Learning finished.")


def profile_cache_ceiling() -> int:
    """How many characters of the profile summary may reach a prompt. 0 means no ceiling.

    One function because the ceiling is applied twice on purpose: at the WRITER, so the
    file stops growing, and at the READER, so a cache written before the ceiling existed
    is bounded on the very next turn instead of on the next refresh. A door alone only
    protects what is written after it - the same reason the room's deadline reader is
    defensive as well as its door.
    """
    try:
        return max(0, int(Config.get("memory_profile_cache_chars", 4000) or 0))
    except (TypeError, ValueError):
        return 4000


def trim_profile_summary(text: str, limit: Optional[int] = None) -> str:
    """The summary, cut to the ceiling at a LINE boundary.

    Line-wise because the content is one retrieved fact per line: cutting mid-line would
    hand the model half a sentence and no way to tell that anything was removed. The note
    is part of the budget, so the result never exceeds the ceiling.
    """
    ceiling = profile_cache_ceiling() if limit is None else max(0, int(limit))
    body = (text or "").strip()
    if not ceiling or len(body) <= ceiling:
        return body
    note = "\n[older facts left out - the profile summary is capped]"
    room = max(0, ceiling - len(note))
    cut = body[:room]
    edge = cut.rfind("\n")
    if edge > room // 2:
        cut = cut[:edge]
    return cut.rstrip() + note


def refresh_user_profile_summary(user_scope_id: Optional[UUID]) -> None:
    """
    After compaction: run RAG search for user profile facts and write result to cache.
    Cache is read by build_prompt() for the "User identity (current user)" block.
    """
    if user_scope_id is None:
        return
    if not Config.get("memory_enabled", True):
        return
    try:
        from pathlib import Path
        summary = run_memory_search_sync(
            "user profile facts preferences about this user",
            k=8,
            user_scope_id=user_scope_id,
            # This cache becomes the `known_facts` block of EVERY system prompt, and it asks for
            # facts about the PERSON. Measured 2026-08-30 on a real store: 14 of the 20 candidates
            # this exact query retrieved were learned document text.
            exclude_documents=True,
        )
        cache_dir = Path(Config.APP_DIR) / "user_profile_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file = cache_dir / f"{user_scope_id}.txt"
        # Encrypted on disk: this cache is a plaintext copy of retrieved
        # memory content in the user's home otherwise. Legacy plaintext
        # files are still readable and get rewritten here on refresh.
        cache_file.write_bytes(encrypt_file_bytes(trim_profile_summary(summary or "")))
        try:
            os.chmod(cache_file, 0o600)
        except Exception:
            pass
    except Exception as e:
        logger.warning("User profile summary refresh failed: %s", e)


# ═══════════════════════════════════════════════════════════════════════════════
# RAG MEMORY-SAFETY CHARTER  —  read this before adding ANY new embedding/ingest lane
#
# WHY THIS EXISTS: this subsystem is sensitive to memory growth. Rapid, repeated
# embedding/ingest churn can drive large RSS growth. The defenses across the memory
# stack exist to prevent that and are intentional, not premature optimization:
#   - the process-global singleton embedding model (never reloaded per item),
#   - the attachment lane's `attachment_rag_safe_mode` lexical fallback (bypasses
#     the vector/embedding lane entirely),
#   - the RSS guard, per-window index rate-limiting and burst coalescing,
#   - the main-loop AUTO-CAPTURE QUEUE below.
# This is a separate concern from the frontend QtWebEngine/GPU renderer memory
# behavior. The frontend leak_diag / renderer auto-recovery cannot observe backend
# embedding memory use — there is currently no automatic backend RSS watchdog.
#
# RULE for any NEW RAG/embedding lane — e.g. a "semantic search over channel history"
# indexer over Telegram/Discord/WhatsApp messages (intentionally deferred for now):
#   1. Reuse the singleton model via get_embedding_service(); never construct an
#      embedding model per item.
#   2. Run ingest ONLY on the main event loop (enqueue here / drain in the main loop).
#      NEVER daemon-thread + asyncio.run() — that combination with ONNX and asyncpg is
#      the memory-growth pattern documented just below.
#   3. Index incrementally: embed only NEW or content-changed items, keyed on a STABLE
#      content hash (not a positional message id). Never embed inside a full
#      delete + re-insert chat rewrite (it would re-embed the entire history).
#   4. Gate behind a config flag, default OFF. Fail CLOSED — keep the lexical/SQLite
#      path working — when the pgvector container (vaf-memory-db) is down.
#   5. Pass auto_connect=False on ingest, and watch backend RSS during the first bulk
#      backfill.
# ═══════════════════════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════════════════════
# AUTO-CAPTURE QUEUE SYSTEM (memory-safe)
#
# BACKGROUND: Daemon threads + asyncio.run() + ONNX + asyncpg can cause large,
# unbounded memory growth:
# - ONNX Runtime doesn't release memory properly when sessions aren't closed
# - asyncpg connection pools are not cleaned up in daemon thread event loops
# - asyncio.run() in daemon threads creates orphaned resources
#
# APPROACH: Queue-based processing that runs in the MAIN event loop
# - No daemon threads for async work
# - Reuses main event loop (no orphaned loops)
# - ONNX model is singleton with proper session management
# - asyncpg uses main thread's connection pool
# ═══════════════════════════════════════════════════════════════════════════════
from queue import Queue, Empty
from typing import NamedTuple


class _AutoCaptureTask(NamedTuple):
    """Queued auto-capture task."""
    user_input: str
    assistant_response: str
    user_scope_id: UUID


# Queue for pending auto-capture tasks (processed in main event loop)
_auto_capture_queue: "Queue[_AutoCaptureTask]" = Queue(maxsize=20)


def run_auto_capture_sync(
    user_input: str,
    assistant_response: str,
    user_scope_id: Optional[UUID],
) -> None:
    """
    Queue auto-capture for later processing in the main event loop.

    This is memory-safe because:
    - No daemon threads (which can grow memory unbounded with asyncio.run() + ONNX + asyncpg)
    - Tasks are processed in the main event loop via process_auto_capture_queue()
    - ONNX model and DB connections are reused from main thread

    The queue is processed by the web_server's WebSocket handler after each chat.
    """
    if not Config.get("memory_enabled", True) or not Config.get("memory_auto_capture", True):
        return
    if user_scope_id is None:
        return

    try:
        task = _AutoCaptureTask(
            user_input=user_input,
            assistant_response=assistant_response,
            user_scope_id=user_scope_id,
        )
        # Non-blocking put - drop if queue full (prevents memory buildup)
        _auto_capture_queue.put_nowait(task)
        logger.debug("Auto-capture queued (queue size: %d)", _auto_capture_queue.qsize())
    except Exception as e:
        # Queue full or other error - just skip this capture
        logger.debug("Auto-capture queue full, skipping: %s", e)


async def process_auto_capture_queue(max_tasks: int = 2) -> int:
    """
    Process pending auto-capture tasks from queue.

    MUST be called from the main async context (e.g., web_server WebSocket handler).
    This ensures ONNX and asyncpg run in the main event loop, avoiding memory leaks.

    Args:
        max_tasks: Max tasks to process per call (prevents blocking chat responses)

    Returns:
        Number of tasks processed
    """
    processed = 0

    for _ in range(max_tasks):
        try:
            task = _auto_capture_queue.get_nowait()
        except Empty:
            break

        try:
            await auto_capture_memory(
                task.user_input,
                task.assistant_response,
                task.user_scope_id,
            )
            processed += 1
            logger.debug("Auto-capture processed successfully")
        except Exception as e:
            import traceback
            logger.warning("Auto-capture processing error: %s\n%s", e, traceback.format_exc())
        finally:
            _auto_capture_queue.task_done()

    return processed


def get_auto_capture_queue_size() -> int:
    """Get current auto-capture queue size (for monitoring)."""
    return _auto_capture_queue.qsize()


def refine_rag_request(query: str) -> Tuple[str, Optional[Dict[str, Any]]]:
    """
    Refine a RAG query for better retrieval on user-profile / "who am I" style questions.

    Keyword-based (no LLM). When the query suggests user/preferences/remember context,
    appends disambiguating terms so semantic search tends to hit profile/compaction memories.
    Optionally returns a metadata_filter; currently returns None to avoid over-filtering.

    Returns:
        (refined_query, optional_metadata_filter)
    """
    if not query or not query.strip():
        return (query, None)
    q = query.strip().lower()
    # Phrases that suggest "user profile / what do you know about me"
    user_profile_phrases = (
        "who am i", "who am I", "what is this user", "this user", "about me", "about the user",
        "what do you know", "what do you remember", "my preferences", "user preferences",
        "remember me", "merke dir", "was weißt du über mich", "was weisst du",
        "what do you have on me", "my info", "user info", "user facts",
        "preferences", "meine präferenzen", "sag mir was du über mich weißt",
    )
    is_user_query = any(p in q for p in user_profile_phrases) or (
        len(q) <= 80 and any(w in q for w in ("user", "me ", " me", "preferences", "remember"))
    )
    if not is_user_query:
        return (query, None)
    # Short vague query: expand for semantic disambiguation
    max_expand_len = 100
    if len(q) <= max_expand_len:
        refined = (query.strip() + " user profile facts preferences about this user").strip()
        # Cap total length for embedding
        from vaf.memory.embeddings import MAX_EMBED_INPUT_CHARS
        if len(refined) > MAX_EMBED_INPUT_CHARS:
            refined = refined[:MAX_EMBED_INPUT_CHARS].rstrip()
        return (refined, None)
    return (query, None)


def _rag_timing_log(line: str) -> None:
    """Append one timestamped line to rag.log."""
    append_domain_log("rag", line)


def _format_sources(sources: List[RagSource], *, include_ids: bool = False,
                    label: str = "Source") -> str:
    """The snippet block a prompt is given: `[<label> N] (Relevance: ..)` headers over the
    text. `label` is "Source" for the general lane and "Chat Source" for what was learned
    inside the chat a turn runs in, so the model can tell whose facts it is reading."""
    parts = []
    for i, s in enumerate(sources):
        text = _readable_memory_text(s)
        if include_ids:
            parts.append(f"[{label} {i+1}] (Relevance: {s.score:.0%}, memory_id: {s.memory_id})\n{text}")
        else:
            parts.append(f"[{label} {i+1}] (Relevance: {s.score:.0%})\n{text}")
    return "\n\n---\n\n".join(parts)


def _readable_memory_text(source: "RagSource") -> str:
    """A snippet's text as a model reads it: a memory stored on a request of another agent
    (`metadata.origin`, vaf/core/agent_origin.py) inside that request's fence, in every later
    turn and background run; every other memory as stored. The one place, because every
    reader of memories asks it: the memory block of a turn and `memory_search`
    (`_format_sources`, which also builds the user-profile cache) and the memory page's
    question lane (`query`, `query_stream`)."""
    meta = getattr(source, "metadata", None) or {}
    if isinstance(meta, dict) and meta.get("origin"):
        from vaf.core.agent_origin import app_agent_memory_text
        return app_agent_memory_text(source.text)
    return source.text


def count_sources(block: str) -> int:
    """How many snippets a retrieval block carries, both headers. The header format is
    private to this module: a caller that counts by hand encodes it a second time."""
    return (block or "").count("[Source ") + (block or "").count("[Chat Source ")


def turn_memory_context(query: str, *, user_scope_id: Optional[UUID] = None,
                        caller: str = "", chat_key: Optional[str] = None,
                        front_office: bool = False, use_general_memory: bool = False) -> str:
    """What this account already knows, as the block a turn is given before it answers.

    One home for the three lines every lane repeats around `run_memory_search_sync`:
    the `memory_enabled` switch, the `k` clamp, and the promise that retrieval never
    raises into a turn. Three lanes clamped `k` by hand - the chat queue, automations
    and thinking runs - and a fourth was about to, which is the point at which a copy
    becomes a primitive. A lane that forgot the clamp would hand an unbounded `k`
    straight to the vector search.

    Not what to ASK: the query is the caller's, because a chat turn asks with the user's
    message, a thinking run with the last few, and a room with what was just said in it.
    Only the plumbing is shared.

    Returns "" when memory is off, when the store is unreachable, or when nothing
    matched. Those three are one answer on purpose: a turn has nothing to add to its
    prompt in every one of them, and a caller that told them apart would only be able
    to act on the difference by lying about what it knows.

    ``chat_key`` is the one addition a turn INSIDE a messenger chat makes: a second block,
    `[Chat Source N]`, from that chat's own namespace, underneath the general snippets,
    out of the same call (one snippet push to the owner's panel, one timeout). A caller
    without a key makes the call every other lane makes, byte-identical to before.

    ``front_office`` is what a turn answering a CONTACT makes: the Front Office knowledge
    lane (`[Front Office Source N]`, the documents the owner handed the agent for exactly
    these people) is searched, and the owner's general lane only when
    ``use_general_memory`` says so (the profile's switch, off by default): a stranger is
    driving the turn, and what the owner told their own agent is not theirs to read.
    """
    try:
        if not Config.get("memory_enabled", True):
            return ""
        k = int(Config.get("memory_rag_k", 5))
        k = max(1, min(20, k))
        if front_office:
            return run_memory_search_sync(query, k=k, user_scope_id=user_scope_id,
                                          caller=caller or None, chat_key=chat_key,
                                          front_office=True, use_general=bool(use_general_memory)) or ""
        if chat_key:
            return run_memory_search_sync(query, k=k, user_scope_id=user_scope_id,
                                          caller=caller or None, chat_key=chat_key) or ""
        return run_memory_search_sync(query, k=k, user_scope_id=user_scope_id,
                                      caller=caller or None) or ""
    except Exception:
        return ""


def run_memory_search_sync(
    query: str,
    k: int = 5,
    user_scope_id: Optional[UUID] = None,
    caller: Optional[str] = None,
    include_ids: bool = False,
    exclude_documents: bool = False,
    chat_key: Optional[str] = None,
    source_label: str = "Chat Source",
    front_office: bool = False,
    use_general: bool = True,
) -> str:
    """
    Run RAG search synchronously for use from sync code (e.g. headless runner).

    Returns a formatted string of top-k snippets for injection into the agent prompt,
    or empty string if memory is disabled, no results, or on error.

    caller: "headless" | "tool" | None – for logging who triggered the RAG call.
    include_ids: append each snippet's memory_id to its header. The memory_search
        TOOL asks for this so the model can NAME a memory to memory_update; the
        per-turn prompt injection deliberately does not - ids there are noise the
        model would copy into answers.
    chat_key: ALSO search that chat's namespace: the general lane as always, then the
        namespace, in one call, so the snippet push to the owner's panel carries both
        and the timeout is paid once. `source_label` heads the namespace's block.
    front_office: ALSO search the Front Office knowledge lane (`[Front Office Source N]`).
    use_general: False leaves the general lane out entirely (a Front Office turn whose
        owner keeps their own memory to themselves); the default keeps every other caller
        byte-identical.
    """
    import time as _time
    _t0 = _time.time()

    if not Config.get("memory_enabled", True):
        _rag_timing_log("RAG_SKIP reason=memory_disabled")
        return ""

    # USER ISOLATION: resolve a concrete scope before any retrieval; never search unscoped.
    # A missing scope must never fall through to a "search ALL memories" query, which would expose
    # other users' snippets/tags. Policy:
    #   - server/multi-user mode + no scope -> DENY (we cannot assume the caller is the admin);
    #   - genuine single-user/local mode + no scope -> fall back to the local-admin scope (the bootstrap
    #     sets this to the admin's real account UUID, so the desktop keeps seeing its own memories).
    # search() additionally fails closed on an empty scope as a backstop.
    if not user_scope_id:
        try:
            _server_mode = bool(Config.get("local_network_enabled", False))
        except Exception:
            _server_mode = False
        if _server_mode:
            _rag_timing_log(f"RAG_DENY caller={caller or 'unknown'} reason=no_user_scope_in_server_mode")
            append_domain_log("rag", f"SEARCH_DENIED caller={caller or 'unknown'} reason=no_user_scope (server mode; refusing to search unscoped)")
            return ""
        from vaf.core.config import get_local_admin_scope_id
        user_scope_id = get_local_admin_scope_id()
    # Normalize to UUID for the DB comparison and the RLS GUC; an unparseable scope is a deny.
    try:
        from uuid import UUID as _UUID
        user_scope_id = user_scope_id if isinstance(user_scope_id, _UUID) else _UUID(str(user_scope_id))
    except (ValueError, TypeError):
        _rag_timing_log(f"RAG_DENY caller={caller or 'unknown'} reason=invalid_user_scope")
        append_domain_log("rag", f"SEARCH_DENIED caller={caller or 'unknown'} reason=invalid_user_scope")
        return ""

    # Truncate at entry so we never pass long strings to encoder (avoids a large RAM spike)
    # Also strip the marked reasoning (an unclosed opener cuts) to prevent recursive loops
    from vaf.memory.embeddings import MAX_EMBED_INPUT_CHARS

    _q = strip_think_blocks((query or "").strip())

    if not _q:
        _rag_timing_log(f"RAG_EXIT_EMPTY caller={caller or 'unknown'} duration_sec={_time.time() - _t0:.1f} reason=query_empty_after_strip")
        return ""

    if len(_q) > MAX_EMBED_INPUT_CHARS:
        _q = _q[:MAX_EMBED_INPUT_CHARS].rstrip()
    query = _q

    _rag_timing_log(f"RAG_ENTRY caller={caller or 'unknown'} query_len={len(query)}")

    # Optional: refine query for user-profile style questions (keyword-based)
    metadata_filter: Optional[Dict[str, Any]] = None
    if Config.get("memory_rag_refine_query", True):
        query, metadata_filter = refine_rag_request(query)
        if not query:
            _rag_timing_log(f"RAG_EXIT_EMPTY caller={caller or 'unknown'} duration_sec={_time.time() - _t0:.1f} reason=refine_returned_empty")
            return ""
    _rag_timing_log(f"RAG_AFTER_REFINE query_len={len(query)}")

    # Debug log: who called RAG and with what length (to trace RAM spike)
    qlen = len(query or "")
    will_truncate = qlen >= MAX_EMBED_INPUT_CHARS
    append_domain_log("rag", f"run_memory_search_sync caller={caller or 'unknown'} query_len={qlen} will_truncate={will_truncate}")

    # Min relevance score (0.0-1.0): only snippets >= this threshold are in RAG results
    threshold = float(Config.get("memory_rag_threshold", 0.3))
    threshold = max(0.0, min(1.0, threshold))

    async def _search() -> str:
        # Pass the resolved scope into get_db so RLS (app.current_user_scope_id) is actually engaged
        # for this transaction as defense-in-depth, not just the SQLAlchemy filter.
        async with get_db(user_scope_id=user_scope_id) as db:
            pipeline = RagPipeline(db)
            sources: List[RagSource] = []
            if use_general:
                sources = await pipeline.search(
                    query, k=k, threshold=threshold, metadata_filter=metadata_filter,
                    user_scope_id=user_scope_id, exclude_documents=exclude_documents,
                )
            front_office_sources: List[RagSource] = []
            if front_office:
                front_office_sources = await pipeline.search(
                    query, k=k, threshold=threshold, metadata_filter=metadata_filter,
                    user_scope_id=user_scope_id, exclude_documents=exclude_documents,
                    front_office=True,
                )
                _rag_timing_log(f"RAG_FRONT_OFFICE_LANE results={len(front_office_sources)}")
            chat_sources: List[RagSource] = []
            if chat_key:
                chat_sources = await pipeline.search(
                    query, k=k, threshold=threshold, metadata_filter=metadata_filter,
                    user_scope_id=user_scope_id, exclude_documents=exclude_documents,
                    chat_key=chat_key,
                )
                _rag_timing_log(f"RAG_CHAT_LANE key={chat_key} results={len(chat_sources)}")

            # PUSH TO WEB UI (for Hover/Info)
            try:
                from vaf.core.agent_events import announce_to_account
                web_sources = []
                for s in list(sources) + list(front_office_sources) + list(chat_sources):
                    web_sources.append({
                        "text": s.text[:200] + "..." if len(s.text) > 200 else s.text,
                        "full_text": s.text,
                        "score": round(s.score, 2),
                        "metadata": s.metadata
                    })
                
                # SECURITY (user isolation): route the snippet push to the OWNER's connections
                # only, and drop it entirely when the scope is unknown (fail-closed). This used to
                # be a global push_update() broadcast to EVERY connected websocket, which leaked
                # one user's memory snippets into another user's "RAG-Snippets" panel in network
                # mode - e.g. a background thinking/automation run under user B's scope painted B's
                # snippets into user A's open tab. See docs/security/USER_ISOLATION.md.
                if web_sources and user_scope_id:
                    # Without the query: it is the person's message, and this frame reaches
                    # every connection of the account, other chats included.
                    announce_to_account(user_scope_id, "rag_results", {
                        "sources": web_sources
                    })
            except Exception as e:
                # Don't break RAG if UI push fails
                logger.warning(f"Failed to push RAG results to UI: {e}")

            blocks = [_format_sources(sources, include_ids=include_ids)] if sources else []
            if front_office_sources:
                blocks.append(_format_sources(front_office_sources, include_ids=include_ids,
                                              label="Front Office Source"))
            if chat_sources:
                blocks.append(_format_sources(chat_sources, include_ids=include_ids, label=source_label))
            return "\n\n---\n\n".join(b for b in blocks if b)

    _RAG_TIMEOUT = 15.0  # seconds; avoid blocking chat if DB is down or slow

    async def _run_with_timeout() -> str:
        return await asyncio.wait_for(_search(), timeout=_RAG_TIMEOUT)

    _rag_timing_log(f"RAG_ASYNC_START timeout_sec={_RAG_TIMEOUT}")

    try:
        _t_async = _time.time()
        # Check if we're already in an event loop (e.g., called from async headless runner)
        # If so, use nest_asyncio or run in a new thread to avoid deadlock
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop is not None:
            # Already in an async context - run in a daemon thread to avoid deadlock
            import threading
            result_container = [None]
            error_container = [None]

            def _run_in_thread():
                try:
                    result_container[0] = asyncio.run(_run_with_timeout())
                except Exception as e:
                    error_container[0] = e

            thread = threading.Thread(target=_run_in_thread, daemon=True)
            thread.start()
            thread.join(timeout=_RAG_TIMEOUT + 5)  # Extra buffer for thread overhead

            if thread.is_alive():
                _dur = _time.time() - _t_async
                _rag_timing_log(f"RAG_TIMEOUT duration_sec={_dur:.1f} timeout_sec={_RAG_TIMEOUT}")
                logger.warning("RAG search timed out after %.0fs (chat continues without memory)", _RAG_TIMEOUT)
                return ""

            if error_container[0] is not None:
                raise error_container[0]

            result = result_container[0] or ""
        else:
            # Not in an async context - safe to use asyncio.run()
            result = asyncio.run(_run_with_timeout())

        _dur = _time.time() - _t_async
        _rag_timing_log(f"RAG_ASYNC_END duration_sec={_dur:.1f} result_len={len(result)}")
        return result
    except asyncio.TimeoutError:
        _dur = _time.time() - _t_async
        _rag_timing_log(f"RAG_TIMEOUT duration_sec={_dur:.1f} timeout_sec={_RAG_TIMEOUT}")
        logger.warning("RAG search timed out after %.0fs (chat continues without memory)", _RAG_TIMEOUT)
        return ""
    except Exception as e:
        _dur = _time.time() - _t_async
        _rag_timing_log(f"RAG_ERROR duration_sec={_dur:.1f} error={repr(e)[:80]}")
        logger.warning("RAG search failed (chat continues without memory): %s", e)
        return ""


# Helper function for creating pipeline instance
async def get_rag_pipeline() -> RagPipeline:
    """
    Get a RAG pipeline with fresh database session.

    Usage:
        async with get_db() as db:
            pipeline = RagPipeline(db)
            result = await pipeline.query("...")
    """
    # This is a convenience function; actual usage should use get_db() context
    raise NotImplementedError("Use get_db() context manager directly")
