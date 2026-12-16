# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""One real background thinking pass with a scripted model, for the ladder tests.

`_thinking_pass` runs unchanged; only the model (the run's `Agent`), the identity lookup and the
delivery transport are replaced, and every store points into the test's tmp_path. The scripted
model plays the WORST case for every brake: whenever a rung lets it send something, it does."""
from datetime import datetime, timedelta

import vaf.core.thinking_mode as tm
import vaf.core.thinking_requests as tr
from vaf.core.platform import Platform

SCOPE = "ab12cd34-0000-4000-8000-0000000000b1"


class ScriptedModel:
    instances = []
    grounded_asks = True
    inbox_sends = True
    tidy_action = "#1 #2 #3"      # what the model passes as proposed_action on the tidy rung (None: decline)
    rung_turn_fails = False       # the inbox and tidy rung turns end in a backend failure

    def __init__(self, verbose=False, run_kind=None, config_overrides=None, **kw):
        self.prompts = []
        self.dedup_seen = []        # (prompt head, semantic dedup enforced?) per step
        self.history = [{"role": "system", "content": ""}]
        self.tools = {}
        self._current_username = None
        ScriptedModel.instances.append(self)

    def load_model(self):
        pass

    def init_chat(self):
        pass

    def load_session_context(self, sid, **kwargs):
        pass

    def shutdown(self):
        pass

    def _generate_for_classification(self, prompt):
        return "UNCLEAR"

    def chat_step(self, prompt, **kw):
        self.prompts.append(prompt)
        scope = self._current_user_scope_id
        from types import SimpleNamespace
        rung = prompt.startswith((tm._PROMPT_INBOX, tm._PROMPT_MEMORY_TIDY))
        failed = bool(rung and ScriptedModel.rung_turn_fails)
        self.last_turn = SimpleNamespace(failed=failed, failure="backend error" if failed else "")
        if failed:
            # The worst case: the model's thinking_done is in the history, then a later round failed.
            self.history.append({"role": "assistant", "content": "",
                                 "tool_calls": [{"id": "t", "function": {"name": "thinking_done",
                                                                         "arguments": "{}"}}]})
            return
        self.dedup_seen.append((prompt[:40], tm.get_dedup_enforce(scope)))
        sent = False
        if prompt.startswith(tm._PROMPT_GET_TO_KNOW) or prompt.startswith("You earlier reached out"):
            sent = bool(tm.deliver_tracked_message(scope, "Was machst du gerade am liebsten?"))
        elif prompt.startswith(tm._PROMPT_PROACTIVE) and ScriptedModel.grounded_asks:
            fact = "Alice joggt jeden Morgen um sieben im Park"
            tm.add_run_evidence(scope, fact)
            sent = bool(tm.deliver_tracked_message(
                scope, "Soll ich dich jeden Morgen ans Joggen erinnern?",
                proposed_action="create automation: jogging", details=fact))
        elif prompt.startswith(tm._PROMPT_INBOX) and ScriptedModel.inbox_sends:
            sent = bool(tm.deliver_tracked_message(scope, "Ein paar Leute warten auf dich."))
        elif prompt.startswith(tm._PROMPT_MEMORY_TIDY) and ScriptedModel.tidy_action is not None:
            sent = bool(tm.deliver_tracked_message(
                scope, "Ich habe doppelte Erinnerungen gefunden - soll ich sie zusammenfuehren?",
                proposed_action=ScriptedModel.tidy_action))
        if not sent:
            self.history.append({"role": "assistant", "content": "",
                                 "tool_calls": [{"id": "t", "function": {"name": "thinking_done",
                                                                         "arguments": "{}"}}]})


def thinking_run(monkeypatch, tmp_path, username="alice"):
    """Returns `go(store=(), **settings) -> (prompts, backend_lines, new_requests)`."""
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path))
    monkeypatch.setenv("VAF_LOG_DIR", str(tmp_path / "logs"))

    from vaf.core.config import Config
    from vaf.core.identity_binding import Identity
    settings = {"memory_enabled": False, "thinking_relevance_enabled": False,
                "thinking_automation_review_enabled": False, "thinking_provider": "inherit",
                "thinking_model": None, "thinking_inbox_enabled": False,
                "thinking_memory_tidy_enabled": False}
    real_get = Config.get.__func__
    monkeypatch.setattr(Config, "get", classmethod(
        lambda cls, k, d=None: settings[k] if k in settings else real_get(cls, k, d)))

    import vaf.core.agent as agent_mod
    ScriptedModel.instances = []
    ScriptedModel.grounded_asks = True
    ScriptedModel.inbox_sends = True
    ScriptedModel.tidy_action = "#1 #2 #3"
    ScriptedModel.rung_turn_fails = False
    monkeypatch.setattr(agent_mod, "Agent", ScriptedModel)
    monkeypatch.setattr(tm, "resolve_scope_identity",
                        lambda scope, role=None: Identity(scope=scope, username=username, role=None))
    import vaf.core.messaging_connections as mc
    monkeypatch.setattr(mc, "get_messaging_connections", lambda **kw: {})
    monkeypatch.setattr(mc, "send_to_main_messenger", lambda *a, **kw: (False, None))
    monkeypatch.setattr(tm, "emit_message_to_web_ui", lambda *a, **kw: "sid-web")
    monkeypatch.setattr(tm, "_main_agent_busy", lambda scope: False)
    monkeypatch.setattr(tm, "_question_too_similar", lambda scope, msg: False)

    lines = []
    import vaf.core.log_helper as lh
    monkeypatch.setattr(lh, "append_domain_log_always", lambda domain, line, *a, **kw: lines.append(line))

    def go(store=(), **cfg):
        settings.update(cfg)
        if store:
            tr._save(tr._path(SCOPE), list(store))
        before = {r["id"] for r in tr.list_requests(SCOPE)}
        tm._run_thinking_for_user(SCOPE, "run00001", datetime.now().timestamp())
        new = [r for r in tr.list_requests(SCOPE) if r["id"] not in before]
        # A test that brings its own agent class (a real Agent) reads its prompts itself.
        prompts = ScriptedModel.instances[-1].prompts if ScriptedModel.instances else []
        return prompts, lines, new

    return go


def stored(kind="", status="asked", minutes_ago=60, updated_minutes_ago=None, action=None,
           followups=0, rid="s1", run_seq=0, reported=None):
    """A request as the store holds it, aged relative to now."""
    now = datetime.now()
    return {"id": rid, "question": "Frueher gefragt?", "kind": kind or None, "status": status,
            "proposed_action": action, "details": None, "followups": followups, "run_seq": run_seq,
            "user_reply": None, "main_reply": None, "source_note_id": None, "source_todo_id": None,
            "needs_reconfirm": False, "reconfirmed": False, "reported": reported,
            "created_at": (now - timedelta(minutes=minutes_ago)).isoformat(),
            "updated_at": (now - timedelta(minutes=updated_minutes_ago if updated_minutes_ago is not None
                                           else minutes_ago)).isoformat()}
