# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Memory tidying: the framework primitives (`RagPipeline.find_near_duplicates`, `merge_memories`,
`retag`, `tag_counts`) and the `memory_tidy` tool the main agent runs on the user's yes.

The write half is never unattended: there is no version history, soft-deleted rows have no
restore surface, and a high cosine on an anisotropic embedding model cannot tell a duplicate from a
contradiction. So:

- every primitive is bound to ONE scope and refuses a missing one;
- only the general lane is touched (no chat namespace, no Front Office knowledge, no attachment
  lane, no document text, nothing stored on another agent's request);
- a merge soft-deletes and leaves `merged_from` / `merged_into` behind, so a restore stays possible;
- the tool is absent in a background run, gated behind a clear yes in a pickup turn, and refused
  on another agent's request.

The SQL is checked as compiled for PostgreSQL (the memory suite's pattern; no live pgvector)."""
import asyncio
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql

from vaf.memory.models import Memory

SCOPE = uuid4()
OTHER = uuid4()


def _sql(stmt) -> str:
    """The statement as PostgreSQL gets it, with the bound values written in. A JSONB containment
    value has no literal form, so such a statement is rendered with its parameters appended."""
    try:
        return str(stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    except Exception:
        compiled = stmt.compile(dialect=postgresql.dialect())
        return str(compiled) + " -- params: " + repr(dict(compiled.params))


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return self._rows

    def scalar_one_or_none(self):
        return self._rows[0] if self._rows else None


class _Session:
    """Answers every SELECT with the rows the database WOULD return for it: the test plays the
    database, the compiled SQL says which filter it relies on."""

    def __init__(self, rows=()):
        self.rows = list(rows)
        self.sql = []
        self.flushed = 0

    async def execute(self, stmt, params=None):
        self.sql.append(_sql(stmt))
        cols = [d.get("name") for d in getattr(stmt, "column_descriptions", [])]
        if len(cols) == 2 and cols[0] == "id":          # retag's first step: (id, tags)
            return _Rows([(m.id, (m.meta or {}).get("tags")) for m in self.rows])
        # An `id IN (...)` restriction is honoured, as the database would.
        for v in stmt.compile(dialect=postgresql.dialect()).params.values():
            if isinstance(v, (list, tuple)) and v and all(isinstance(x, UUID) for x in v):
                return _Rows([m for m in self.rows if m.id in set(v)])
        return _Rows(self.rows)

    async def flush(self):
        self.flushed += 1

    def add(self, obj):
        self.added = getattr(self, "added", []) + [obj]


class _Crypto:
    def decrypt(self, blob, nonce):
        return blob.decode("utf-8")

    def encrypt(self, text):
        return text.encode("utf-8"), b"n"


class _Embeddings:
    model_name = "test-model"

    def __init__(self):
        self.texts = []

    async def embed(self, text, *, prefix=None):
        self.texts.append(text)
        return [0.5] * 384

    async def embed_batch(self, texts, prefix=None):
        return [[0.5] * 384 for _ in texts]


class _Chunker:
    def chunk(self, text):
        return [{"text": text, "index": 0, "start_char": 0, "end_char": len(text)}]


def _pipeline(rows=()):
    from vaf.memory.rag import RagPipeline
    db = _Session(rows)
    return db, RagPipeline(db, crypto=_Crypto(), embedding_service=_Embeddings(), chunker=_Chunker())


def _mem(text="Alice mag Tee", tags=("food",), scope=SCOPE, deleted=False, **meta):
    return Memory(id=uuid4(), encrypted_content=text.encode("utf-8"), nonce=b"n",
                  meta={"tags": list(tags), "type": "note", **meta}, user_scope_id=scope,
                  is_deleted=deleted, embedding=[0.1] * 384, embedding_model="test-model")


def run(coro):
    return asyncio.run(coro)


# ── AC 11: the duplicate query ────────────────────────────────────────────────────────────

def test_the_duplicate_query_stays_inside_one_scope_and_the_general_lane():
    """MUTATION: drop `not_chat_lane()` from `_tidy_rows`, or the scope filter, -> red."""
    db, p = _pipeline()
    run(p.find_near_duplicates(SCOPE, 0.95))
    sql = db.sql[-1]
    assert f"memories.user_scope_id = '{SCOPE}'" in sql
    assert "memories.is_deleted = false" in sql
    assert "NOT LIKE 'chat/%%'" in sql or "NOT LIKE 'chat/%'" in sql      # chat namespaces
    assert "!= 'front_office'" in sql                                     # Front Office knowledge
    assert "!= 'attachment_ephemeral'" in sql                             # attachment lane
    assert "'document'" in sql and "'document_index'" in sql              # document text
    assert "->> 'doc_tag'" in sql and "->> 'origin'" in sql
    assert "memories.embedding IS NOT NULL" in sql
    assert "a.id < b.id AND a.model = b.model" in sql                     # each pair once, same model
    assert "(a.embedding <=> b.embedding) <= 0.05" in sql.replace("0.050000000000000044", "0.05")
    assert "LIMIT 1000" in sql                                            # the candidate cap


def test_the_duplicate_query_returns_pairs_most_similar_first():
    class _Hits(_Session):
        async def execute(self, stmt, params=None):
            await super().execute(stmt)
            from types import SimpleNamespace as N
            return _Rows([N(a_id="a1", b_id="b1", similarity=0.99), N(a_id="a2", b_id="b2", similarity=0.96)])
    from vaf.memory.rag import RagPipeline
    p = RagPipeline(_Hits(), crypto=_Crypto(), embedding_service=_Embeddings(), chunker=_Chunker())
    assert run(p.find_near_duplicates(SCOPE, 0.95)) == [
        {"a": "a1", "b": "b1", "similarity": 0.99}, {"a": "a2", "b": "b2", "similarity": 0.96}]
    assert "ORDER BY a.embedding <=> b.embedding" in p.db.sql[-1]


@pytest.mark.parametrize("call", [
    lambda p: p.find_near_duplicates(None, 0.95),
    lambda p: p.tag_counts(None),
    lambda p: p.merge_memories(uuid4(), [uuid4()], None),
    lambda p: p.retag(None, "a", "b"),
], ids=["duplicates", "tag_counts", "merge", "retag"])
def test_a_missing_scope_fails_closed(call):
    """MUTATION: let a None scope through -> the query would read `user_scope_id IS NULL`."""
    db, p = _pipeline()
    with pytest.raises(ValueError):
        run(call(p))
    assert db.sql == []


# ── AC 12: merge ──────────────────────────────────────────────────────────────────────────

def test_a_merge_soft_deletes_unions_the_tags_and_keeps_the_trail():
    keep = _mem("Alice trinkt morgens gern schwarzen Tee", tags=("food", "alice"))
    drop = _mem("Alice mag schwarzen Tee", tags=("drinks", "food"))
    db, p = _pipeline([keep, drop])
    out = run(p.merge_memories(keep.id, [drop.id], SCOPE))
    assert drop.is_deleted is True, "the dropped memory must be soft-deleted"
    assert drop.meta["merged_into"] == str(keep.id)
    assert keep.is_deleted is False
    assert keep.meta["merged_from"] == [str(drop.id)]
    assert set(keep.meta["tags"]) == {"food", "alice", "drinks"}
    assert keep.encrypted_content == b"Alice trinkt morgens gern schwarzen Tee", "text changed without content"
    assert out == {"kept": str(keep.id), "dropped": [str(drop.id)], "tags": keep.meta["tags"],
                   "content_rewritten": False}
    assert f"memories.user_scope_id = '{SCOPE}'" in db.sql[0]
    assert "Alice trinkt morgens" in p.embeddings.texts[-1] and "drinks" in p.embeddings.texts[-1]


def test_a_merge_with_content_rewrites_the_kept_text_like_an_update():
    """MUTATION: ignore `content` -> the kept text stays the old one."""
    keep, drop = _mem("Alice mag Tee", tags=("food",)), _mem("Alice trinkt Tee", tags=("drinks",))
    db, p = _pipeline([keep, drop])
    out = run(p.merge_memories(keep.id, [drop.id], SCOPE, content="Alice trinkt morgens schwarzen Tee"))
    assert out["content_rewritten"] is True
    assert keep.encrypted_content == b"Alice trinkt morgens schwarzen Tee"
    assert set(keep.meta["tags"]) == {"food", "drinks"} and drop.is_deleted is True


def test_a_merge_never_hard_deletes():
    """MUTATION: `await self.db.delete(m)` instead of the soft delete -> the fake session has no
    delete and the merge fails; the row must stay, marked."""
    keep, drop = _mem("a" * 30), _mem("a" * 20)
    db, p = _pipeline([keep, drop])
    run(p.merge_memories(keep.id, [drop.id], SCOPE))
    assert drop.is_deleted is True and not hasattr(db, "deleted")


@pytest.mark.parametrize("meta, why", [
    ({"doc_tag": "handbook-v2"}, "learned document"),
    ({"type": "document"}, "learned document"),
    ({"source": "chat/whatsapp_alice_491700000042"}, "messenger chat"),
    ({"source": "front_office"}, "Front Office"),
    ({"source": "attachment_ephemeral"}, "attachment lane"),
    ({"origin": "veyllo_app"}, "another agent"),
], ids=["doc_tag", "doc_type", "chat", "front_office", "attachment", "origin"])
def test_a_merge_refuses_rows_outside_the_general_lane(meta, why):
    """MUTATION: skip `tidy_refusal` in `merge_memories` -> the row is merged."""
    keep, drop = _mem(), _mem(**meta)
    db, p = _pipeline([keep, drop])
    with pytest.raises(ValueError, match=why):
        run(p.merge_memories(keep.id, [drop.id], SCOPE))
    assert drop.is_deleted is False and "merged_from" not in keep.meta


def test_a_merge_refuses_a_deleted_row_a_self_merge_and_a_foreign_id():
    keep, gone = _mem(), _mem(deleted=True)
    db, p = _pipeline([keep, gone])
    with pytest.raises(ValueError, match="already deleted"):
        run(p.merge_memories(keep.id, [gone.id], SCOPE))
    with pytest.raises(ValueError, match="into itself"):
        run(p.merge_memories(keep.id, [keep.id], SCOPE))
    foreign = _mem(scope=OTHER)                  # the scoped SELECT does not return it
    db, p = _pipeline([keep])
    with pytest.raises(ValueError, match="not found"):
        run(p.merge_memories(keep.id, [foreign.id], SCOPE))
    assert foreign.is_deleted is False


# ── AC 12: retag ──────────────────────────────────────────────────────────────────────────

def test_retag_changes_the_tag_inside_the_scope_and_the_general_lane():
    a = _mem("Reise nach Rom", tags=("travel", "projects"))
    b = _mem("Reise nach Oslo", tags=("Projects",))         # a legacy mixed-case spelling
    c = _mem("Reise nach Bern", tags=("travel",))
    db, p = _pipeline([a, b, c])
    assert run(p.retag(SCOPE, "projects", "project")) == 2
    assert "project" in a.meta["tags"] and "projects" not in a.meta["tags"]
    assert b.meta["tags"] == ["project"], "a mixed-case spelling must not be left behind"
    assert c.meta["tags"] == ["travel"]
    for sql in db.sql[:2]:                                    # both steps are scoped and laned
        assert f"memories.user_scope_id = '{SCOPE}'" in sql
        assert "NOT LIKE 'chat/%" in sql and "'front_office'" in sql and "'doc_tag'" in sql
        assert "->> 'origin'" in sql, "a row stored on another agent's request is not retagged"
    assert any("Reise nach Rom" in t and "project" in t for t in p.embeddings.texts), \
        "the memory-level vector must follow the new tags"


def test_retag_refuses_the_same_tag_twice_and_empty_tags():
    db, p = _pipeline()
    for src, dst in (("a", "A "), ("", "b"), ("a", "")):
        with pytest.raises(ValueError):
            run(p.retag(SCOPE, src, dst))


def test_tag_counts_reads_the_general_lane_of_one_scope():
    db, p = _pipeline()

    async def _exec(stmt, params=None):
        db.sql.append(_sql(stmt))
        return _Rows([(["Food", "travel"],), (["food"],), (None,)])
    db.execute = _exec
    assert run(p.tag_counts(SCOPE)) == {"food": 2, "travel": 1}
    assert f"memories.user_scope_id = '{SCOPE}'" in db.sql[0] and "NOT LIKE 'chat/%" in db.sql[0]
    assert "->> 'origin'" in db.sql[0]


def test_counting_and_retagging_share_one_eligibility_rule():
    """Rule 0d: one predicate (`_tidy_rows`) decides what tidying may touch. MUTATION: give one
    of the primitives its own filter list -> red."""
    import inspect
    from vaf.memory.rag import RagPipeline
    for fn in (RagPipeline.find_near_duplicates, RagPipeline.tag_counts, RagPipeline.retag):
        src = inspect.getsource(fn)
        assert "self._tidy_rows()" in src and "not_chat_lane" not in src and '"origin"' not in src


# ── the tool ──────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def tool_world(monkeypatch):
    """The tool against a fake pipeline: records what it was asked to do."""
    import vaf.memory.database as database
    import vaf.memory.rag as rag
    from contextlib import asynccontextmanager

    calls = {"merge": [], "retag": [], "metas": {}}

    @asynccontextmanager
    async def _db(user_scope_id=None):
        calls["db_scope"] = user_scope_id
        yield object()

    class _P:
        def __init__(self, db):
            pass

        async def get_memory(self, mid, decrypt=True, user_scope_id=None):
            meta = calls["metas"].get(str(mid), {"tags": []})
            return None if meta is None else {"id": str(mid), "metadata": meta}

        async def merge_memories(self, keep, drops, scope, content=None):
            calls["merge"].append((keep, drops, scope, content))
            return {"kept": str(keep), "dropped": [str(d) for d in drops], "tags": ["food"],
                    "content_rewritten": bool(content)}

        async def retag(self, scope, src, dst):
            calls["retag"].append((scope, src, dst))
            return 3

    monkeypatch.setattr(database, "get_db", _db)
    monkeypatch.setattr(rag, "RagPipeline", _P)
    from vaf.tools.context_tools import MemoryTidyTool
    return MemoryTidyTool(), calls


def test_the_tool_merges_and_retags_in_the_callers_scope(tool_world):
    tool, calls = tool_world
    k, d = uuid4(), uuid4()
    out = tool.run(action="merge", keep_id=str(k), drop_ids=[str(d)], user_scope_id=str(SCOPE))
    assert out.startswith("Merged 2 memories into one") and str(k) not in out and str(d) not in out
    assert calls["merge"] == [(k, [d], SCOPE, None)] and calls["db_scope"] == SCOPE
    out = tool.run(action="retag", from_tag="Projects", to_tag="project", user_scope_id=str(SCOPE))
    assert "Retagged 3 memories: 'projects' -> 'project'" in out
    assert calls["retag"] == [(SCOPE, "projects", "project")]


def test_the_tool_refuses_a_document_in_the_document_refusals_words(tool_world):
    """The real `_memory_update_refusal`, so the model is told the honest lanes.
    MUTATION: skip the refusal pre-check -> the merge is requested."""
    tool, calls = tool_world
    k, d = uuid4(), uuid4()
    calls["metas"][str(d)] = {"doc_tag": "handbook-v2"}
    out = tool.run(action="merge", keep_id=str(k), drop_ids=[str(d)], user_scope_id=str(SCOPE))
    assert out.startswith("Not merged:") and "learned document 'handbook-v2'" in out
    assert calls["merge"] == []


def test_the_tool_result_names_no_id(tool_world, monkeypatch):
    """A tool result is relayed to the user, and an id means nothing to them.
    MUTATION: return the error text unchanged -> the id is in it."""
    tool, calls = tool_world
    import vaf.memory.rag as rag
    k, d = uuid4(), uuid4()

    async def _missing(self, keep, drops, scope, content=None):
        raise ValueError(f"Memory {drops[0]} not found")
    monkeypatch.setattr(rag.RagPipeline, "merge_memories", _missing)
    out = tool.run(action="merge", keep_id=str(k), drop_ids=[str(d)], user_scope_id=str(SCOPE))
    assert str(d) not in out and "does not exist for this user" in out
    assert "never show or read them out" in tool.description


def test_the_tool_refuses_bad_input_without_touching_the_store(tool_world):
    tool, calls = tool_world
    k = uuid4()
    assert tool.run(action="drop").startswith("Error: action must be")
    assert "UUIDs" in tool.run(action="merge", keep_id="not-an-id", drop_ids=["x"], user_scope_id=str(SCOPE))
    assert "itself" in tool.run(action="merge", keep_id=str(k), drop_ids=[str(k)], user_scope_id=str(SCOPE))
    assert "at least one" in tool.run(action="merge", keep_id=str(k), drop_ids=[], user_scope_id=str(SCOPE))
    assert "two different tags" in tool.run(action="retag", from_tag="a", to_tag="A", user_scope_id=str(SCOPE))
    assert calls["merge"] == [] and calls["retag"] == []


def test_the_tool_denies_a_missing_scope_in_server_mode(tool_world, monkeypatch):
    from vaf.core.config import Config
    real_get = Config.get.__func__
    monkeypatch.setattr(Config, "get", classmethod(
        lambda cls, k, d=None: True if k == "local_network_enabled" else real_get(cls, k, d)))
    tool, calls = tool_world
    out = tool.run(action="retag", from_tag="a", to_tag="b")
    assert out == "Error: cannot change memories without an authenticated user in server mode."
    assert calls["retag"] == []


def test_the_tool_contract():
    from vaf.tools.context_tools import MemoryTidyTool
    t = MemoryTidyTool
    assert t.identity_kwargs == ("user_scope_id",)
    assert t.permission_level == "write" and t.side_effect_class == "irreversible"
    assert t.agent_request == "refuse_person"


# ── where the tool is NOT ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("run_kind, present", [("chat", True), ("thinking", False),
                                               ("automation", False), (None, False)])
def test_only_a_chat_agent_gets_the_tool(run_kind, present, monkeypatch):
    """A person must be there to say yes. MUTATION: drop the chat-only gate in `_load_tools` ->
    an automation (which reads other people's mail) and an agent without a run kind get it."""
    from vaf.core.agent import Agent
    for var in ("VAF_THINKING_MODE", "VAF_IN_AUTOMATION"):
        monkeypatch.delenv(var, raising=False)
    tools = Agent(register_signals=False, run_kind=run_kind, config_overrides={"provider": "local"}).tools
    assert ("memory_tidy" in tools) is present


def test_a_pickup_turn_needs_a_clear_yes_for_it():
    """MUTATION: drop it from `_PROACTIVE_REPLY_MUTATION_TOOLS` -> a "nein" could merge."""
    from vaf.core.agent import Agent
    assert "memory_tidy" in Agent._PROACTIVE_REPLY_MUTATION_TOOLS
    a = Agent.__new__(Agent)
    a._thinking_reply_context = "[Context: ...]"
    a._thinking_reply_gate_armed = True
    a._thinking_reply_user_text = "nein lieber nicht"
    blocked = Agent._proactive_reply_gate_decision(a, "memory_tidy", None, {"action": "merge"})
    assert blocked and blocked.startswith("[CONFIRM REQUIRED]")
    a._thinking_reply_user_text = "ja bitte"
    assert Agent._proactive_reply_gate_decision(a, "memory_tidy", None, {"action": "merge"}) is None


def test_another_agents_request_cannot_run_it():
    from vaf.core.agent_origin import agent_request_kind
    from vaf.tools.context_tools import MemoryTidyTool
    assert agent_request_kind("memory_tidy", MemoryTidyTool(), "veyllo_app") == "refuse_person"


def test_rooms_and_the_front_office_do_not_list_it():
    from vaf.core.agent import Agent
    assert "memory_tidy" not in Agent._ROOM_AUTHORITY_TOOLS
    assert "memory_tidy" not in Agent._ROOM_READ_TOOLS
    from vaf.core.front_office_tools import FRONT_OFFICE_ALLOWED_TOOLS
    assert "memory_tidy" not in FRONT_OFFICE_ALLOWED_TOOLS


# ── the stores these rungs write are owner-only ──────────────────────────────────────────

def test_the_request_store_and_the_run_logs_are_hardened():
    """The sweep tests build their list from STORES, so a dropped flag only shrinks the list.
    MUTATION: `harden=False` on either row -> red."""
    from vaf.core.data_stores import hardened_dirs
    hardened = set(hardened_dirs())
    assert "vaf/thinking_requests" in hardened
    assert "vaf/thinking_mode_logs" in hardened


# ── one rule for "present": the SQL and the Python refusal agree ─────────────────────────

@pytest.mark.parametrize("meta", [{"origin": "  "}, {"doc_tag": " "}, {"origin": "\t"},
                                  {"origin": False}, {"origin": 0}, {"origin": []}, {"origin": {}},
                                  {"doc_tag": False}, {"doc_tag": 0}, {"doc_tag": []}, {"doc_tag": {}}])
def test_a_whitespace_only_marker_refuses_like_the_sql_excludes(meta):
    """`_tidy_rows` counts a value as present unless it is missing or exactly empty; the merge
    refusal must say the same: present unless `None` or `""`, so `false`, `0`, `[]` and `{}` are
    present too (their `->>` text is not ''). MUTATION: `.strip()` the value, or read it with
    `or ""`, in `tidy_refusal` -> it passes."""
    from vaf.memory.rag import RagPipeline
    assert RagPipeline.tidy_refusal(meta) is not None
    assert RagPipeline.tidy_refusal({"origin": "", "doc_tag": ""}) is None
    sql = _sql(RagPipeline._tidy_rows())
    assert "->> 'origin') = ''" in sql and "->> 'doc_tag') = ''" in sql


def test_no_id_survives_any_message_form():
    """One substitution per known form, then a generic strip. MUTATION: drop the generic strip ->
    an unlisted form keeps its id."""
    from vaf.tools.context_tools import _without_ids
    i = "11111111-0000-4000-8000-00000000000a"
    assert _without_ids(f"Memory {i} not found") == "one of these memories does not exist for this user"
    assert _without_ids(f"Memory {i} cannot be merged: it is a section") == \
        "A memory cannot be merged: it is a section"
    assert i not in _without_ids(f"something else about {i} and {i.upper()}")
    assert _without_ids("Memory a memory stays as it is") == "Memory a memory stays as it is"