# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
import re
from typing import Optional, List
from uuid import UUID

from vaf.tools.base import BaseTool


# session_id -> ts of the last "are you sure?" task-overwrite bounce (confirm-once guard, see run()).
_TASK_OVERWRITE_CONFIRM: dict = {}


# A fresh loop on a worker in the caller's context (vaf.core.bounded_run): avoids "attached to
# a different loop" when called from sync code or another loop, and the coroutine's model calls
# keep the caller's lane, account and background run (a bare thread starts with none of them).
from vaf.core.bounded_run import run_coroutine_on_new_loop as _run_async_in_new_loop  # noqa: E402
from vaf.core.main_persistence import MainPersistenceManager


def _current_store(account) -> MainPersistenceManager:
    """The store the persistence writes land in: the chat this context serves, else the
    conversation of its own an agent room's turn declares (`MainPersistenceManager.
    for_current_context`, the rule the system prompt reads with), so a note goes where the
    next prompt looks and never into the shared global store by accident. Sub-agents inherit
    the parent's chat via VAF_SESSION_ID, or its room conversation via VAF_CONVERSATION_ID.
    Neither -> the store ``account`` has in the folder VAF was started in. It is the
    ``user_scope_id`` the dispatcher assigned to the call, never a value the model wrote.

    Where the stores lie is `main_persistence.store_dir`'s answer and no caller's, so a
    folder in the call's arguments (a model once wrote ``base_dir``) reaches nothing."""
    return MainPersistenceManager.for_current_context(account=account)

class UpdateIntentTool(BaseTool):
    """
    Update the User Intent (the session goal/task). 
    Use when the user states or changes their main goal for this session (e.g. "I want to build a website").
    Do NOT use for preferences like language or "remember that..." – use memory_save for long-term facts.
    """
    name = "update_intent"
    category    = "context"
    identity_kwargs = ("user_scope_id",)
    permission_level = "system"
    side_effect_class = "reversible"
    description = (
        "Update the primary User Intent (session goal/task). Use for the user's current objective, not for preferences "
        "(e.g. language) or 'remember that...' – use memory_save for those."
    )
    
    parameters = {
        "type": "object",
        "properties": {
            "intent": {
                "type": "string",
                "description": "The full, updated user intent description."
            }
        },
        "required": ["intent"]
    }
    
    def run(self, **kwargs) -> str:
        intent = kwargs.get('intent', '')

        if not intent:
            return "Error: Intent content is required."

        # A background thinking run must not overwrite the session goal. user_intent is the MAIN
        # chat's goal; if a background run writes it, that can create a self-reinforcing directive loop
        # (a written intent gets read back as an instruction on the next run). The existing intent-locks
        # (agent.py) only guard the auto-write of user input, not this tool path — so guard it here too.
        # Asked of the call's own context, not the process environment: a chat turn running while a
        # thinking pass is active keeps its own update_intent.
        from vaf.core.subagent_ipc import in_thinking_run
        if in_thinking_run():
            return "Noted (intent not changed: a background run does not modify the main chat's user intent)."

        try:
            mpm = _current_store(kwargs.get("user_scope_id"))
            mpm.update_user_intent(intent)
            return "✅ User Intent updated successfully."
        except Exception as e:
            return f"❌ Error updating intent: {e}"

class UpdateWorkingMemoryTool(BaseTool):
    """
    Update the Main Agent's Working Memory (Scratchpad).
    Persists across turns and appears in <working_memory> in your context.
    Use for multi-step tasks: save your plan, notes, and checkable tasks (pending/done; done removed after 12h).
    """
    name = "update_working_memory"
    category    = "context"
    identity_kwargs = ("user_scope_id",)
    permission_level = "system"
    side_effect_class = "reversible"
    description = (
        "Update working memory (notes, plan, tasks) that persists across turns and appears in <working_memory>. "
        "plan = your high-level approach (short); tasks = the concrete steps that carry it out (tracked and kept on course). "
        "Set notes/plan to replace the list, add_notes/add_plan to append. "
        "Tasks: add_task='<text>' adds a step (pending); mark_task_done=<index> marks ONE done (pass the index of the step you actually finished - the open step shown in your context; marking an already-done or out-of-range index does nothing and you are told the correct index); mark_all_done=true marks EVERY pending task done at once (use this when the user says they are finished / 'mark everything done'). All of these are parameters of THIS tool, not tools of their own. For multi-step work put the steps in tasks, not plan. Done tasks auto-removed after 12h."
    )
    
    parameters = {
        "type": "object",
        "properties": {
            "notes": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Full list of notes (replaces existing). Omit to keep current notes."
            },
            "plan": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Your high-level approach (a line or two), replaces existing. Keep it short; put concrete steps in tasks. Omit to keep current plan."
            },
            "add_notes": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Notes to append (does not replace existing)."
            },
            "add_plan": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Approach lines to append to the plan (does not replace existing)."
            },
            "tasks": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string"},
                        "status": {"type": "string", "enum": ["pending", "done"]},
                        "ts": {"type": "string", "description": "ISO timestamp (optional)."}
                    },
                    "required": ["text"]
                },
                "description": "Full list of tasks (replaces existing). Each: text, optional status (pending/done), optional ts."
            },
            "add_task": {
                "type": "string",
                "description": "Add one task (status pending)."
            },
            "mark_task_done": {
                "type": "integer",
                "description": "0-based index of the task you just finished — pass the OPEN step's index (shown in the current-step reminder). Marking an already-done or non-existent index changes nothing and returns a warning pointing to the real open step."
            },
            "mark_all_done": {
                "type": "boolean",
                "description": "Mark EVERY pending task done in one call. Use when the user says they are finished / wants all remaining tasks marked done."
            }
        },
        "required": []
    }
    
    def run(self, **kwargs) -> str:
        user_scope_id = kwargs.get('user_scope_id')
        notes = kwargs.get('notes')
        plan = kwargs.get('plan')
        add_notes = kwargs.get('add_notes')
        add_plan = kwargs.get('add_plan')
        tasks = kwargs.get('tasks')
        # Be lenient: these are array params, but a model (esp. a small local one) often sends a bare
        # string. Wrap it so the call still succeeds instead of being mangled (a string iterated as chars).
        if isinstance(plan, str): plan = [plan.strip()] if plan.strip() else None
        if isinstance(notes, str): notes = [notes.strip()] if notes.strip() else None
        if isinstance(add_notes, str): add_notes = [add_notes.strip()] if add_notes.strip() else None
        if isinstance(add_plan, str): add_plan = [add_plan.strip()] if add_plan.strip() else None
        if isinstance(tasks, str): tasks = [tasks.strip()] if tasks.strip() else None
        add_task = kwargs.get('add_task')
        mark_task_done = kwargs.get('mark_task_done')
        mark_all_done = kwargs.get('mark_all_done')
        if isinstance(mark_all_done, str):
            mark_all_done = mark_all_done.strip().lower() in ("1", "true", "yes")
        mark_all_done = bool(mark_all_done)

        try:
            mpm = _current_store(kwargs.get("user_scope_id"))
            pre_tasks = mpm.get_working_memory().get("tasks", [])

            # Overwrite guard: replacing the whole task list (tasks=[...]) while steps are still
            # pending can silently drop work in progress. Bounce the first such replace with the
            # pending steps listed; a re-call within the confirm window proceeds. Never a hard lock.
            if tasks is not None:
                try:
                    from vaf.core.config import Config as _CfgOv
                    if bool(_CfgOv.get("task_overwrite_guard_enabled", True)):
                        import time as _time
                        sid = str(mpm.context_dir)
                        pending = [
                            (i, t) for i, t in enumerate(pre_tasks)
                            if str((t.get("status") if isinstance(t, dict) else None) or "pending").lower() != "done"
                        ]
                        armed = _TASK_OVERWRITE_CONFIRM.get(sid)
                        window = float(_CfgOv.get("task_overwrite_confirm_window_seconds", 120))
                        if pending and not (armed and (_time.time() - armed) < window):
                            _TASK_OVERWRITE_CONFIRM[sid] = _time.time()
                            listed = "; ".join(
                                f"[{i}] \"{str(t.get('text', '') if isinstance(t, dict) else t)[:50]}\""
                                for i, t in pending[:5]
                            )
                            return (
                                f"⚠️ STOP - this is NOT an internal note to ignore; act on it. Your task "
                                f"replacement was NOT applied: {len(pending)} step(s) are still pending: {listed}. "
                                f"Do ONE of these NOW (do not just reply to the user without it): "
                                f"(a) if you FINISHED them, mark them done: "
                                f"update_working_memory(mark_task_done={pending[0][0]}) for that one step "
                                f"(the index from the list above), or update_working_memory(mark_all_done=true) "
                                f"for all of them - mark_task_done is a parameter of update_working_memory, not a tool; "
                                f"(b) keep the pending steps - include them in the new tasks=[...]; or "
                                f"(c) if you truly mean to drop them, call update_working_memory(tasks=[...]) again "
                                f"to confirm. Ignoring this leaves the user's tracked tasks in a wrong state."
                            )
                        _TASK_OVERWRITE_CONFIRM.pop(sid, None)
                except Exception:
                    pass

            def _pending(ts):
                return sum(
                    1 for t in ts
                    if str((t.get("status") if isinstance(t, dict) else None) or "pending").lower() != "done"
                )
            pre_pending = _pending(pre_tasks)

            mpm.update_working_memory(
                notes=notes, plan=plan, add_notes=add_notes, add_plan=add_plan,
                tasks=tasks, add_task=add_task, mark_task_done=mark_task_done,
                mark_all_done=mark_all_done,
            )
            # Thinking Workspace bridge: in a thinking run (this call's own context), mirror the
            # latest working_memory snapshot into the per-user workspace for auditable run continuity.
            try:
                from vaf.core.subagent_ipc import in_thinking_run
                if in_thinking_run():
                    from vaf.core.thinking_workspace import mirror_working_memory_snapshot

                    snapshot = mpm.get_working_memory()
                    mirror_working_memory_snapshot(user_scope_id, snapshot)
            except Exception:
                pass
            # Out-of-order drift nudge: if a LATER task was marked done while an EARLIER one is
            # still pending, gently flag a possibly-skipped step (soft reminder, not a block).
            nudge = ""
            try:
                from vaf.core.config import Config as _CfgDrift
                if mark_task_done is not None and bool(_CfgDrift.get("plan_drift_nudge_enabled", True)):
                    _tasks = mpm.get_working_memory().get("tasks", [])
                    _mt = int(mark_task_done)
                    for _i in range(min(_mt, len(_tasks))):
                        _t = _tasks[_i]
                        _st = (_t.get("status") if isinstance(_t, dict) else None) or "pending"
                        if str(_st).lower() == "pending":
                            _txt = (_t.get("text", "") if isinstance(_t, dict) else str(_t)) or ""
                            nudge = (
                                f"\n\nNote: you marked task [{_mt}] done, but earlier task [{_i}] "
                                f"(\"{str(_txt)[:60]}\") is still pending — did you skip it? Complete it "
                                f"or update the plan. Ignore this if it is intentionally out of order."
                            )
                            break
            except Exception:
                nudge = ""

            # Informative result so the model sees what actually changed (a silent no-op on a
            # duplicate add_task otherwise invites a confused retry).
            post_tasks = mpm.get_working_memory().get("tasks", [])
            info = ""
            if mark_all_done:
                done_now = pre_pending - _pending(post_tasks)
                info = f" Marked {max(done_now, 0)} pending task(s) done; all {len(post_tasks)} task(s) complete."
            elif add_task is not None and str(add_task).strip() and len(post_tasks) == len(pre_tasks):
                info = " (That task was already in the list — not re-added.)"

            # Robust mark_task_done feedback (warn + redirect; NEVER auto-change status here). Marking an
            # index that is ALREADY done — or out of range — is a silent no-op; returning a plain "updated"
            # gives the agent no signal that it marked the WRONG step, which can leave the true open step
            # pending while the rendered "CURRENT STEP" header keeps pushing it (risky for actions such as a
            # purchase). Point it at the real open step instead — same rule (_current_step) that renders the
            # header, so the index matches.
            if mark_task_done is not None:
                try:
                    mt = int(mark_task_done)
                except Exception:
                    mt = -1
                n = len(pre_tasks)

                def _is_done(t):
                    return str((t.get("status") if isinstance(t, dict) else None) or "pending").lower() == "done"

                already_done = (0 <= mt < n) and _is_done(pre_tasks[mt])
                out_of_range = not (0 <= mt < n)
                if already_done or out_of_range:
                    cur = MainPersistenceManager._current_step(post_tasks)  # (idx, text, done, total) or None
                    what = (
                        f"Task [{mt}] was ALREADY done — that mark_task_done changed nothing"
                        if already_done else
                        f"There is no task [{mt}] (tasks are [0..{max(n - 1, 0)}]) — that mark_task_done was ignored"
                    )
                    if cur is not None:
                        ci, ctext = cur[0], cur[1]
                        return (
                            f"⚠️ {what}. The current OPEN step is [{ci}] (\"{str(ctext)[:60]}\"). "
                            f"If you just finished THAT, call update_working_memory(mark_task_done={ci}). "
                            f"Do NOT repeat an action that may already be complete (e.g. a purchase/payment) "
                            f"just because a step still looks open — mark the correct index, or ask the user "
                            f"if you are unsure." + info
                        )
                    if already_done:
                        return (
                            f"✅ Task [{mt}] was already done — all tasks are complete now. "
                            f"Nothing more to do here." + info
                        )
                    return f"⚠️ {what}; nothing is currently open either." + info

            return "✅ Working Memory updated." + info + nudge
        except Exception as e:
            return f"❌ Error updating working memory: {e}"

class AddTaskAliasTool(BaseTool):
    """
    Compatibility alias — add_task is NOT a standalone tool.

    The correct call is:
        update_working_memory(add_task="Your task text here")

    This alias accepts the task text and delegates to update_working_memory
    so the agent's intent is not lost, but it also returns a warning so the
    LLM learns the correct pattern for future calls.
    """
    name = "add_task"
    category    = "context"
    identity_kwargs = ("user_scope_id",)
    permission_level = "system"
    side_effect_class = "reversible"
    description = (
        "[ALIAS — prefer update_working_memory] Add a single pending task to working memory. "
        "Correct usage: update_working_memory(add_task='<text>'). "
        "This alias exists only as a fallback."
    )
    parameters = {
        "type": "object",
        "properties": {
            "task": {
                "type": "string",
                "description": "The task text to add as pending."
            },
            "text": {
                "type": "string",
                "description": "Alternative argument name for the task text."
            }
        },
        "required": []
    }

    def run(self, **kwargs) -> str:
        account = kwargs.pop("user_scope_id", None)     # not a text the search below may find
        task_text = (
            kwargs.get("task") or
            kwargs.get("text") or
            kwargs.get("add_task") or
            next((v for v in kwargs.values() if isinstance(v, str) and v.strip()), None)
        )
        if not task_text:
            return (
                "⚠️  add_task is not a standalone tool.\n"
                "Correct usage: update_working_memory(add_task='<task text>')\n"
                "No task text was provided, so nothing was saved."
            )
        try:
            mpm = _current_store(account)
            mpm.update_working_memory(add_task=task_text.strip())
            return (
                f"✅ Task added: \"{task_text.strip()}\"\n\n"
                f"⚠️  Note: add_task is not a real tool — it is a parameter of update_working_memory.\n"
                f"Use the correct call next time:\n"
                f"  update_working_memory(add_task=\"{task_text.strip()}\")"
            )
        except Exception as e:
            return (
                f"❌ Failed to add task: {e}\n\n"
                f"⚠️  Remember: add_task is a parameter of update_working_memory, not a standalone tool.\n"
                f"Correct usage: update_working_memory(add_task=\"<task text>\")"
            )


class RequestClarificationTool(BaseTool):
    """
    [SUB-AGENT ONLY] Signal that you are blocked and need user input.
    Use this instead of failing or guessing.
    """
    name = "request_clarification"
    category    = "context"
    identity_kwargs = ("user_scope_id",)
    permission_level = "system"
    side_effect_class = "reversible"
    description = "Signal a blocker and ask the Main Agent/User for clarification."
    coder_only = True  # Only available to sub-agents
    
    parameters = {
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": "The specific question for the user."
            },
            "context": {
                "type": "string",
                "description": "Why you need this info (context)."
            },
            "task_id": {
                "type": "string",
                "description": "Your current task ID."
            }
        },
        "required": ["question", "task_id"]
    }
    
    def run(self, **kwargs) -> str:
        question = kwargs.get('question', '')
        context = kwargs.get('context', '')
        task_id = kwargs.get('task_id', '')
        
        # Sub-agents know their type implicitly, but we need it for the manager
        # In a real run, this might be injected or inferred.
        # For now, we assume 'coder' as it's the main user.
        agent_type = "coding_agent" 
        
        if not question or not task_id:
            return "Error: Question and Task ID are required."
        
        try:
            mpm = _current_store(kwargs.get("user_scope_id"))
            mpm.update_subagent_status(
                task_id=task_id,
                agent_type=agent_type,
                status="needs_clarification",
                question=f"{question} (Context: {context})"
            )
            return "✅ Clarification request sent to Main Agent. Waiting for update..."
        except Exception as e:
            return f"❌ Error requesting clarification: {e}"


class MemorySearchTool(BaseTool):
    """
    Search long-term memory for facts about the user or system.
    Use when the user asks 'who am I?', 'what do you remember about me?', or similar.
    Do NOT use memory_save for lookup – memory_save only saves new facts.

    Searches TWO places, because "what do I know about this" has two answers.
    The vector store holds durable facts but loses where they came from: session
    compaction ingests its summaries without the originating session id, so it can
    never answer "which chat did we do that in". The second lane reads the user's
    other chats directly (vaf/core/cross_chat.py, the same one that injects hints
    per turn) and answers exactly that, with the chat's name and age. It also needs
    no database, so a question can still be answered while the memory container is
    down - which is why the "database unreachable" branch below now reports the
    chat hits instead of only the outage.
    """
    name = "memory_search"
    category    = "memory"
    # username: the chat lane needs it to recognise conversations with a CONTACT,
    # which are that person's chats and not the user's own.
    identity_kwargs = ("user_scope_id", "username")
    permission_level = "read"
    side_effect_class = "none"
    description = (
        "🔍 SEARCH your long-term memory database (RAG) for stored facts, notes, preferences, or past conversations, "
        "AND the user's other chats for where a topic was discussed. "
        "USE THIS when user asks: 'who am I?', 'what do you know about me?', 'what have you saved about me?', 'what have I told you?', "
        "and also for 'when did we talk about X?', 'which chat was that in?', 'we worked on X the other day'. "
        "This is like searching a personal knowledge base - it retrieves previously saved information. "
        "It does NOT hold live data: to read the user's actual EMAILS or CHATS use inbox (NEVER memory_search), "
        "then read_mail / read_whatsapp_chat / read_telegram_chat, for the CALENDAR use the calendar tools. Never call memory_search to look up emails or messages. "
        "Returns matching snippets from the vector database plus, separately, excerpts from other chats with the chat name. "
        "Each memory snippet carries its memory_id - pass that id to memory_update to change that stored memory. "
        "If nothing found, tell user you have no stored info yet."
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Search query (e.g. 'user identity', 'who is this user', 'facts about user')."
            },
            "k": {
                "type": "integer",
                "description": "Max number of snippets to return (default 5).",
                "default": 5
            }
        },
        "required": ["query"]
    }

    def run(self, **kwargs) -> str:
        query = (kwargs.get("query") or "").strip()
        if not query:
            return "Error: query is required."
        # Reject model output (e.g. <think> blocks) — use Memory context block for this turn
        if query.startswith("<think>") or "</think>" in query:
            return (
                "Use the Memory context block for this turn. "
                "For memory_search pass only a short query (e.g. 'user name', 'user preferences')."
            )
        # Avoid huge RAG query (e.g. model passing full thinking) → RAM spike in embeddings
        from vaf.memory.embeddings import MAX_EMBED_INPUT_CHARS
        if len(query) > MAX_EMBED_INPUT_CHARS:
            query = query[:MAX_EMBED_INPUT_CHARS].rstrip()
        k = int(kwargs.get("k") or 5)
        k = max(1, min(k, 20))
        raw_scope = kwargs.get("user_scope_id")
        # The vector store keys on a UUID; the session store compares the scope as a
        # plain string, because real installations carry non-UUID spellings and the
        # local admin's scope is bound unparsed. So the chat lane gets the RAW value,
        # never this coerced one - parsing it here would silently return nothing.
        user_scope_id = raw_scope
        if user_scope_id is not None and isinstance(user_scope_id, str):
            try:
                user_scope_id = UUID(user_scope_id)
            except (ValueError, TypeError):
                user_scope_id = None

        chat_section = ""
        try:
            from vaf.core.cross_chat import format_matches, search_other_chats
            chat_section = format_matches(search_other_chats(
                query, user_scope_id=raw_scope, username=kwargs.get("username"), k=k,
            ))
        except Exception:
            # The chat lane is an addition, never a reason for the tool to fail.
            chat_section = ""

        try:
            from vaf.memory.rag import run_memory_search_sync
            # include_ids: the tool lane shows each snippet's memory_id so the model
            # can hand one to memory_update; the per-turn prompt injection does not.
            result = run_memory_search_sync(
                query=query, k=k, user_scope_id=user_scope_id, caller="tool",
                include_ids=True,
            )
            if result and result.strip():
                return f"{result}\n\n---\n\n{chat_section}" if chat_section else result

            # "Empty" has two very different truths, and the search lane
            # deliberately flattens both to "" (a chat turn must not die
            # because RAG is down). THIS lane exists to answer the user,
            # so it must tell them apart: with the memory DB unreachable,
            # "no stored information" is false and the agent would offer
            # the user a fresh memory over a database full of one.
            from vaf.memory.database import check_db_connection_sync
            if not check_db_connection_sync():
                outage = (
                    "The memory database is NOT reachable right now - this is a "
                    "service problem, not an empty memory. Tell the user their "
                    "long-term memory cannot be read at the moment and that the "
                    "service stack needs to be running (it starts with the tray "
                    "or start_vaf.sh). Do NOT claim there are no stored memories."
                )
                # The chat lane reads files, not the database, so it can still answer.
                return f"{chat_section}\n\n{outage}" if chat_section else outage
            if chat_section:
                return (
                    "No saved memories matched, but the topic appears in other chats.\n\n"
                    + chat_section
                )
            return "No memories found for this query. You can tell the user you don't have stored information and offer to remember things from now on."
        except Exception as e:
            if chat_section:
                return f"{chat_section}\n\n(The long-term memory search failed: {e})"
            return f"Error searching memory: {e}"


# Near-duplicate bar for memory_save's pre-save check, on PURE COSINE chunk
# similarity (search(hybrid=False) - the hybrid fusion returns rank values no
# threshold can read). 0.90 is deliberately strict: the check exists to catch
# saving the same fact again, not to interrogate every save - a bar that fires
# on merely related memories would put a question between the user's "remember
# this" and the save on every turn (the plan-gate friction lesson).
_DUPLICATE_SIMILARITY = 0.90


def _find_similar_memories(content: str, user_scope_id, k: int = 3):
    """Top near-duplicates of `content` in the caller's long-term memory.

    Returns a list of RagSource (cosine-scored). Best-effort by design: the
    caller treats ANY failure as "no duplicates" - a duplicate check must never
    stand between the user and a save the way a dead database would.
    """
    async def _search():
        from vaf.memory.database import get_db
        from vaf.memory.rag import RagPipeline
        async with get_db(user_scope_id=user_scope_id) as db:
            pipeline = RagPipeline(db)
            return await pipeline.search(
                content,
                k=k,
                threshold=_DUPLICATE_SIMILARITY,
                user_scope_id=user_scope_id,
                hybrid=False,
            )
    return _run_async_in_new_loop(_search())


class MemorySaveTool(BaseTool):
    """
    Save a NEW fact, note, or preference in long-term memory (RAG).
    Use ONLY when the user explicitly asks to remember or save something.
    Do NOT use for 'who am I?' or 'what do you remember?' – use memory_search or the Memory context block for that.
    """
    name = "memory_save"
    category    = "memory"
    identity_kwargs = ("user_scope_id", "request_origin")
    permission_level = "write"
    side_effect_class = "irreversible"
    description = (
        "💾 SAVE new information to your long-term memory database (RAG). "
        "USE THIS when user explicitly asks: 'remember that...', 'make a note of...', 'save this...', 'store this...'. "
        "This stores facts, preferences, notes permanently in the vector database for future retrieval. "
        "If a very similar memory already exists, the tool answers with that memory instead of saving; "
        "then either update it via memory_update, or call memory_save again with confirm_new=true to store both. "
        "Do NOT use for lookups - use memory_search to retrieve stored information."
    )
    parameters = {
        "type": "object",
        "properties": {
            "content": {
                "type": "string",
                "description": "The information to store (fact, preference, note, or decision)."
            },
            "title": {
                "type": "string",
                "description": "Optional short title for this memory."
            },
            "tags": {
                "type": "array",
                "items": {"type": "string"},
                "description": "One or more tags to categorize this memory (e.g. ['user', 'preference'] or ['project', 'decision']). Required — at least one tag must be provided."
            },
            "confirm_new": {
                "type": "boolean",
                "description": "Set true ONLY to store this as a separate new memory although a very similar one already exists (the tool told you so). Default false.",
                "default": False
            }
        },
        "required": ["content", "tags"]
    }

    def run(self, **kwargs) -> str:
        content = (kwargs.get("content") or "").strip()
        if not content:
            return "Error: content is required and cannot be empty."
        tags = kwargs.get("tags")
        if not tags or not isinstance(tags, list) or not any(str(t).strip() for t in tags):
            return (
                "Error: tags is required. Provide at least one tag to categorize this memory "
                "(e.g. tags=[\"user\"] or tags=[\"project\", \"decision\"]). "
                "Good tags make memories retrievable later."
            )
        user_scope_id, err = _memory_scope(kwargs, "memory_save", "save a memory")
        if err:
            return err
        # Duplicate gate: unless the model explicitly confirmed a separate save,
        # look for a near-identical existing memory first and hand the DECISION
        # back instead of writing a twin - update the old one, or insist on new.
        # Best-effort on purpose: any failure here saves anyway, because a
        # duplicate check must never stand between the user and a save the way
        # a dead database would.
        if not bool(kwargs.get("confirm_new")):
            try:
                similar = _find_similar_memories(content, user_scope_id) or []
            except Exception:
                similar = []
            if similar:
                # search returns chunk hits; two chunks of one memory are one answer.
                best_by_memory = {}
                for s in similar:
                    prev = best_by_memory.get(s.memory_id)
                    if prev is None or s.score > prev.score:
                        best_by_memory[s.memory_id] = s
                lines = []
                from types import SimpleNamespace as _Snippet

                from vaf.memory.rag import _readable_memory_text
                for s in sorted(best_by_memory.values(), key=lambda x: x.score, reverse=True)[:2]:
                    snippet = " ".join(str(s.text or "").split())
                    if len(snippet) > 300:
                        snippet = snippet[:300] + "..."
                    # Cut first, then read it the way every memory is read: a memory stored on
                    # another agent's request comes inside its fence, closed.
                    snippet = _readable_memory_text(_Snippet(
                        text=snippet, metadata=getattr(s, "metadata", None) or {}))
                    lines.append(f"- memory_id: {s.memory_id} (similarity {s.score:.0%}): {snippet}")
                return (
                    "Not saved yet: a very similar memory already exists.\n"
                    + "\n".join(lines)
                    + "\n\nDecide yourself: if the new information replaces, corrects or extends "
                    "one of these, call memory_update(memory_id=\"...\", content=\"...\") with the "
                    "full updated text instead of saving a duplicate. Only if this is genuinely a "
                    "separate fact worth keeping alongside, call memory_save again with "
                    "confirm_new=true."
                )

        title = (kwargs.get("title") or "").strip() or None
        metadata = {"source": "memory_save", "type": "note"}
        if kwargs.get("request_origin"):
            # Saved on a request of another agent: read back fenced (vaf/core/agent_origin.py).
            metadata["origin"] = str(kwargs["request_origin"])
        if title:
            metadata["title"] = title
        if tags:
            metadata["tags"] = tags

        async def _ingest() -> str:
            from vaf.memory.database import get_db
            from vaf.memory.rag import RagPipeline
            async with get_db(user_scope_id=user_scope_id) as db:
                pipeline = RagPipeline(db)
                await pipeline.ingest(
                    content=content,
                    metadata=metadata,
                    user_scope_id=user_scope_id,
                    auto_connect=False,
                )
            return "Memory stored."

        try:
            return _run_async_in_new_loop(_ingest())
        except Exception as e:
            return f"Error storing memory: {e}"


def _memory_update_refusal(meta: dict) -> Optional[str]:
    """Why this memory may NOT be rewritten in place, or None if it may.

    Document memories (learn_document / learn_attached_knowledge, recognized by
    their doc_tag) are RECORDS of what a source says, chunked per section. An
    in-place edit would replace source text with model prose while the section
    keeps wearing the document's name - a falsified record - and the original
    cannot be reconstructed once overwritten (no version history, and the PDF
    may be gone). Outdated documents are refreshed by learning the new version,
    not by editing the record of the old one; a correction can stand alongside
    as its own memory, which retrieval returns together with the section.
    """
    meta = meta or {}
    doc_tag = str(meta.get("doc_tag") or "").strip()
    if doc_tag:
        return (
            f"Not updated: this memory is a section of the learned document '{doc_tag}' - "
            "a record of what that source says, not a note. Editing it in place would "
            "falsify the record, and the original text cannot be restored afterwards. "
            "Instead: if the source itself has a newer version, learn it with "
            "learn_document; to correct or add context, save a note with memory_save "
            "(it is retrieved alongside the document section). Outdated documents can "
            "be removed on the Memory page."
        )
    if str(meta.get("source") or "").strip() == "attachment_ephemeral":
        return (
            "Not updated: this entry belongs to the ephemeral attachment lane (it expires "
            "with the chat's attachments and is not long-term memory). To keep corrected "
            "knowledge from an attachment permanently, use learn_attached_knowledge or "
            "memory_save."
        )
    return None


class MemoryUpdateTool(BaseTool):
    """
    Update an EXISTING long-term memory in place instead of saving a duplicate.
    The id comes from memory_search results or from memory_save's duplicate notice.
    Document memories (learn_document) are records of a source and are refused.
    """
    name = "memory_update"
    category    = "memory"
    identity_kwargs = ("user_scope_id", "request_origin")
    permission_level = "write"
    # Irreversible like memory_save: the previous content is overwritten and
    # re-embedded; there is no version history to roll back to.
    side_effect_class = "irreversible"
    description = (
        "✏️ UPDATE an existing memory in your long-term memory database (RAG) in place. "
        "USE THIS instead of memory_save when a stored memory should be corrected, extended, or replaced - "
        "e.g. after memory_save told you a very similar memory already exists, or after memory_search "
        "showed an outdated fact. Pass the memory_id from those results and the FULL new text "
        "(it replaces the old content entirely, so include everything that should remain true). "
        "Do NOT use this to store a genuinely new fact - that is memory_save."
    )
    parameters = {
        "type": "object",
        "properties": {
            "memory_id": {
                "type": "string",
                "description": "The id of the memory to update, exactly as shown by memory_search or memory_save (a UUID)."
            },
            "content": {
                "type": "string",
                "description": "The complete new text of the memory. Replaces the old content entirely."
            },
            "title": {
                "type": "string",
                "description": "Optional new short title for this memory."
            },
            "tags": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional new tags; when given they replace the memory's tags."
            }
        },
        "required": ["memory_id", "content"]
    }

    def run(self, **kwargs) -> str:
        content = (kwargs.get("content") or "").strip()
        if not content:
            return "Error: content is required and cannot be empty."
        try:
            memory_id = UUID(str(kwargs.get("memory_id") or "").strip())
        except (ValueError, TypeError):
            return (
                "Error: memory_id must be the UUID shown by memory_search or memory_save "
                "(e.g. memory_id: 1b2c...). Search first if you do not have one."
            )
        # USER ISOLATION: the same resolution as memory_save; update_memory() then matches BOTH
        # id and owner, so a guessed foreign id updates nothing.
        user_scope_id, err = _memory_scope(kwargs, "memory_update", "update a memory")
        if err:
            return err
        title = (kwargs.get("title") or "").strip() or None
        tags = kwargs.get("tags")
        metadata = {}
        if title:
            metadata["title"] = title
        if tags and isinstance(tags, list) and any(str(t).strip() for t in tags):
            metadata["tags"] = tags
        if kwargs.get("request_origin"):
            # Rewritten on a request of another agent: the whole text is that request's now,
            # so it is read back fenced (vaf/core/agent_origin.py). The metadata is merged.
            metadata["origin"] = str(kwargs["request_origin"])

        async def _update() -> str:
            from vaf.memory.database import get_db
            from vaf.memory.rag import RagPipeline
            async with get_db(user_scope_id=user_scope_id) as db:
                pipeline = RagPipeline(db)
                existing = await pipeline.get_memory(
                    memory_id, decrypt=False, user_scope_id=user_scope_id
                )
                if existing is None:
                    raise ValueError(f"Memory {memory_id} not found")
                refusal = _memory_update_refusal(existing.get("metadata") or {})
                if refusal:
                    return refusal
                await pipeline.update_memory(
                    memory_id,
                    content=content,
                    metadata=metadata or None,
                    user_scope_id=user_scope_id,
                )
            return f"Memory {memory_id} updated."

        try:
            return _run_async_in_new_loop(_update())
        except ValueError:
            return (
                f"Error: no memory with id {memory_id} exists for this user. "
                "Use memory_search to find the right id, or memory_save to store a new memory."
            )
        except Exception as e:
            return f"Error updating memory: {e}"


def _memory_scope(kwargs: dict, tool: str, what: str):
    """(scope, error) for a memory WRITE, the one resolution `memory_save`, `memory_update` and
    `memory_tidy` share. USER ISOLATION: never write an unscoped (global/NULL) memory. In server
    mode a missing scope is denied (the caller must be an authenticated user); in single-user mode
    it floors to the local-admin scope, so the desktop still owns what it writes. Every row stays
    scoped, which is what lets RLS enforce isolation. `what` names the write in the denial."""
    user_scope_id = kwargs.get("user_scope_id")
    if user_scope_id is not None and isinstance(user_scope_id, str):
        try:
            user_scope_id = UUID(user_scope_id)
        except (ValueError, TypeError):
            return None, "Error: Invalid user_scope_id."
    if user_scope_id is None:
        try:
            from vaf.core.config import Config as _Cfg, get_local_admin_scope_id as _admin_scope
            if bool(_Cfg.get("local_network_enabled", False)):
                return None, f"Error: cannot {what} without an authenticated user in server mode."
            user_scope_id = UUID(str(_admin_scope()))
        except Exception:
            return None, f"Error: could not resolve a user scope for {tool}."
    return user_scope_id, None


class MemoryTidyTool(BaseTool):
    """
    Tidy the user's long-term memory on their clear yes: merge near-duplicate memories into one,
    or unify the spelling of a tag. The background pass OFFERS this; it never runs it itself.
    """
    name = "memory_tidy"
    category = "memory"
    identity_kwargs = ("user_scope_id",)
    # Not on another agent's request: a merge removes memories for good in practice, and a text
    # another agent passed on is no person's yes (vaf/core/agent_origin.py). memory_save and
    # memory_update stay allowed there because their rows come back fenced; a removal cannot.
    agent_request = "refuse_person"
    permission_level = "write"
    # A merge soft-deletes the dropped memories and rewrites the keeper's tags; there is no
    # version history and no restore surface, so it is irreversible in practice.
    side_effect_class = "irreversible"
    description = (
        "TIDY the user's long-term memory, ONLY after the user clearly agreed (e.g. to a tidy-up offer). "
        "action=merge folds near-duplicate memories into one: keep_id stays (its tags become the union, "
        "optional content rewrites its text), every drop_id is removed (soft-deleted, marked as merged). "
        "action=retag replaces one tag spelling with another on every memory of this user that carries it "
        "(from_tag -> to_tag). Ids come from memory_search or from the offer's details. Never merge two "
        "memories that say DIFFERENT things (a different colour, date or name) - that is not a duplicate. "
        "Ids are internal: never show or read them out to the user, describe the memories instead."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["merge", "retag"], "description": "merge or retag."},
            "keep_id": {"type": "string", "description": "merge: the memory that stays (a UUID)."},
            "drop_ids": {"type": "array", "items": {"type": "string"},
                         "description": "merge: the memories folded into keep_id and removed (UUIDs)."},
            "content": {"type": "string",
                        "description": "merge, optional: the complete new text of the kept memory. Without it its text stays as it is."},
            "from_tag": {"type": "string", "description": "retag: the spelling to replace."},
            "to_tag": {"type": "string", "description": "retag: the spelling to use instead."},
        },
        "required": ["action"],
    }

    def run(self, **kwargs) -> str:
        action = str(kwargs.get("action") or "").strip().lower()
        if action not in ("merge", "retag"):
            return "Error: action must be merge or retag."
        user_scope_id, err = _memory_scope(kwargs, "memory_tidy", "change memories")
        if err:
            return err
        if action == "retag":
            return self._retag(user_scope_id, kwargs)
        return self._merge(user_scope_id, kwargs)

    @staticmethod
    def _retag(user_scope_id, kwargs) -> str:
        src = str(kwargs.get("from_tag") or "").strip().lower()
        dst = str(kwargs.get("to_tag") or "").strip().lower()
        if not src or not dst or src == dst:
            return "Error: retag needs two different tags, from_tag and to_tag."

        async def _go() -> int:
            from vaf.memory.database import get_db
            from vaf.memory.rag import RagPipeline
            async with get_db(user_scope_id=user_scope_id) as db:
                return await RagPipeline(db).retag(user_scope_id, src, dst)

        try:
            n = _run_async_in_new_loop(_go())
        except Exception as e:
            return f"Error retagging memories: {e}"
        _invalidate_memory_graph()
        if not n:
            return f"No memory of this user carries the tag '{src}'; nothing changed."
        return f"Retagged {n} memor{'y' if n == 1 else 'ies'}: '{src}' -> '{dst}'."

    @staticmethod
    def _merge(user_scope_id, kwargs) -> str:
        try:
            keep_id = UUID(str(kwargs.get("keep_id") or "").strip())
            raw = kwargs.get("drop_ids") or []
            if isinstance(raw, str):
                raw = [raw]
            drop_ids = [UUID(str(d).strip()) for d in raw if str(d or "").strip()]
        except (ValueError, TypeError):
            return "Error: keep_id and drop_ids must be memory ids (UUIDs) from memory_search or the offer."
        if not drop_ids:
            return "Error: name at least one memory to fold into keep_id (drop_ids)."
        if keep_id in drop_ids:
            return "Error: a memory cannot be merged into itself."
        content = (kwargs.get("content") or "").strip() or None

        async def _go():
            from vaf.memory.database import get_db
            from vaf.memory.rag import RagPipeline
            async with get_db(user_scope_id=user_scope_id) as db:
                pipeline = RagPipeline(db)
                # The document refusal first, in its own words: it names the honest lanes.
                for mid in [keep_id] + drop_ids:
                    existing = await pipeline.get_memory(mid, decrypt=False, user_scope_id=user_scope_id)
                    if existing is None:
                        raise ValueError(f"Memory {mid} not found")
                    refusal = _memory_update_refusal(existing.get("metadata") or {})
                    if refusal:
                        return refusal.replace("Not updated:", "Not merged:", 1)
                return await pipeline.merge_memories(keep_id, drop_ids, user_scope_id, content=content)

        try:
            out = _run_async_in_new_loop(_go())
        except ValueError as e:
            # The reason without the id: the result is relayed to the user, and an id means
            # nothing to them.
            return f"Error: {_without_ids(str(e))}. Nothing was merged."
        except Exception as e:
            return f"Error merging memories: {_without_ids(str(e))}"
        if isinstance(out, str):
            return out
        _invalidate_memory_graph()
        n = len(out["dropped"])
        return (f"Merged {n + 1} memories into one (tags now: {', '.join(out['tags']) or 'none'}"
                f"{'; text rewritten' if out['content_rewritten'] else ''}); "
                f"{'the other one is' if n == 1 else f'the other {n} are'} removed.")


_UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


# One substitution per message form `merge_memories` raises, each matched whole, then a generic
# strip of whatever id is left, so no id survives a form that is not listed here.
_ID_MESSAGE_FORMS = (
    (re.compile(r"Memory " + _UUID_RE.pattern + r" not found"),
     "one of these memories does not exist for this user"),
    (re.compile(r"Memory " + _UUID_RE.pattern + r" cannot be merged"), "A memory cannot be merged"),
)


def _without_ids(text: str) -> str:
    """A tool message with no memory id in it."""
    for pattern, replacement in _ID_MESSAGE_FORMS:
        text = pattern.sub(replacement, text)
    return _UUID_RE.sub("(id withheld)", text)


def _invalidate_memory_graph() -> None:
    """The memory page's graph is cached; a merge or a retag changes what it should show."""
    try:
        from vaf.memory.cache import get_cache
        _run_async_in_new_loop(get_cache().invalidate_graph())
    except Exception:
        pass
