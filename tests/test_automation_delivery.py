# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Automation result delivery + the {date} workflow-resolver fix.

Covers three fixes:
  A) The workflow variable resolver used to raise KeyError on any unknown {var} (a single
     hallucinated {date} killed a whole scheduled automation: "Missing variable: 'date'").
     Now temporal built-ins are always seeded and unknown simple vars pass through literally.
  B) Automation results are delivered to the configured main messenger with the output FILE
     attached (Telegram/WhatsApp/Discord), via the canonical deliver_to_main_messenger, resolving the
     TASK OWNER (never the local admin) — no cross-user leak.
  C) File output is conditional (chat-only unless the user wants a file) and the create_scheduled_task
     workflow prompt is file-NEUTRAL so it drives neither the file gate nor the workflow-gen by itself.
"""
import re
import types

import pytest
from sent_files import sent_file

from vaf.core.config import get_local_admin_scope_id
from vaf.workflows.engine import WorkflowEngine, _temporal_builtins
from vaf.tools.automation import AutomationTool


# ── A) engine: temporal built-ins + non-fatal resolver ───────────────────────────────────────────

def test_temporal_builtins_present_and_filename_safe():
    b = _temporal_builtins()
    for k in ("date", "today", "current_date", "time", "now", "datetime",
              "iso_date", "timestamp", "year", "month", "day"):
        assert k in b, k
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", b["date"])
    assert re.fullmatch(r"\d{8}_\d{6}", b["timestamp"])
    # values that commonly land in write_file paths must be filename-safe (no ':' or '/')
    for k in ("date", "today", "current_date", "time", "timestamp", "year", "month", "day"):
        assert ":" not in b[k] and "/" not in b[k], k


def _bare_engine() -> WorkflowEngine:
    return WorkflowEngine.__new__(WorkflowEngine)  # _resolve_template doesn't touch self


def test_resolve_template_resolves_seeded_builtins():
    eng = _bare_engine()
    out = eng._resolve_template("report_{date}.html", dict(_temporal_builtins()))
    assert "{date}" not in out and _temporal_builtins()["date"] in out


def test_resolve_template_unknown_var_is_non_fatal_passthrough():
    eng = _bare_engine()
    # the bug: this used to raise KeyError -> "Missing variable" -> whole workflow failed
    out = eng._resolve_template("hello {totally_unknown_xyz} world", {})
    assert out == "hello {totally_unknown_xyz} world"


def test_resolve_template_nested_missing_still_raises():
    eng = _bare_engine()
    with pytest.raises(KeyError):
        eng._resolve_template("{step.field}", {})


def test_resolve_template_user_var_overrides_builtin():
    eng = _bare_engine()
    merged = dict(_temporal_builtins())
    merged["date"] = "USER_SUPPLIED"
    assert eng._resolve_template("{date}", merged) == "USER_SUPPLIED"


def test_engine_seeds_builtins_wiring_present():
    import inspect
    import vaf.workflows.engine as _eng
    src = inspect.getsource(_eng)
    assert "_temporal_builtins(" in src      # seeded each run (called with the user for tz-correct dates)
    assert "outputs.setdefault" in src       # user-supplied variables still win over the built-ins


# ── C) file-intent detector + conditional create_scheduled_task ──────────────────────────────────

def test_prompt_wants_file_detector():
    f = AutomationTool._prompt_wants_file
    for s in ("Wetter als HTML", "speichere das Ergebnis", "save it to a file",
              "erstelle eine Datei", "export the data", "report.pdf", "als PDF",
              "lade die Daten als CSV"):
        assert f(s) is True, s
    for s in ("Sag mir täglich das Wetter für Berlin", "Tell me the price every day",
              "Erinnere mich ans Wasser trinken", "update my profile daily", ""):
        assert f(s) is False, s  # note: 'profile' must NOT match 'file'


def test_create_scheduled_task_workflow_is_file_neutral():
    from vaf.workflows.workflows.create_scheduled_task import WORKFLOW
    defaults = WORKFLOW["defaults"]
    # the always-HTML-to-Desktop defaults are gone
    assert "output_path" not in defaults and "format" not in defaults
    args = WORKFLOW["steps"][0]["args"]
    # output_path is no longer a forced step arg (with the non-fatal resolver it would otherwise
    # resolve to the literal string "{output_path}" and force a file every time)
    assert "output_path" not in args and "format" not in args
    boiler = args["prompt"]
    # With a NEUTRAL task, the boilerplate alone must trip NEITHER the workflow-gen gate (P2) nor
    # the file gate (C1) — only the embedded user task may.
    neutral = boiler.replace("{task_description}", "Tell me the weather for Berlin")
    assert AutomationTool._prompt_needs_workflow_gen(neutral) is False
    assert AutomationTool._prompt_wants_file(neutral) is False
    # With a FILE task, both fire — driven by the user's words, not the boilerplate.
    filey = boiler.replace("{task_description}", "Weather for Berlin, save as HTML")
    assert AutomationTool._prompt_needs_workflow_gen(filey) is True
    assert AutomationTool._prompt_wants_file(filey) is True


# ── B) messenger delivery forwards the file per channel ──────────────────────────────────────────

def _read(kw):
    """A sender's keywords with the file as the network would see it."""
    return {**kw, "file_path": sent_file(kw["file_path"])} if "file_path" in kw else kw


def _telegram_direct(monkeypatch):
    """Telegram as the main messenger with a running bridge: what the direct sender is given."""
    import vaf.core.messaging_connections as mc
    import vaf.core.telegram_reply as tr
    import vaf.core.telegram_send as ts
    monkeypatch.setattr(mc, "get_messaging_connections", lambda **k: {"main_messenger": "telegram"})
    monkeypatch.setattr(mc, "get_telegram_chat_id", lambda *a, **k: "12345")
    monkeypatch.setattr(tr, "_send_callback", lambda *a, **k: calls.append("queued"))
    calls = []
    monkeypatch.setattr(ts, "send_telegram_message",
                        lambda chat_id, text, **kw: (calls.append((chat_id, text, _read(kw))), (True, ""))[1])
    return calls


def test_send_to_main_messenger_forwards_file_telegram(monkeypatch, tmp_path):
    import vaf.core.messaging_connections as mc
    f = tmp_path / "report.html"
    f.write_text("<html></html>")
    calls = _telegram_direct(monkeypatch)
    ok, ch = mc.send_to_main_messenger("scope", "user", "Body text", file_path=str(f))
    assert ok is True and ch == "telegram"
    assert len(calls) == 2                                   # text message, then the attachment
    assert calls[0][2].get("file_path") is None              # 1st: plain text
    assert calls[1][2].get("file_path") == (f.name, f.read_bytes())            # 2nd: carries the file


def test_send_to_main_messenger_text_only_when_no_file(monkeypatch):
    import vaf.core.messaging_connections as mc
    import vaf.core.telegram_reply as tr
    monkeypatch.setattr(mc, "get_messaging_connections", lambda **k: {"main_messenger": "telegram"})
    monkeypatch.setattr(mc, "get_telegram_chat_id", lambda *a, **k: "12345")
    calls = []
    monkeypatch.setattr(tr, "send_telegram_reply",
                        lambda chat_id, text, **kw: (calls.append(kw), True)[1])
    ok, ch = mc.send_to_main_messenger("scope", "user", "Body text")  # no file_path
    assert ok is True and ch == "telegram"
    assert len(calls) == 1 and "file_path" not in calls[0]   # existing behavior unchanged


def test_send_to_main_messenger_forwards_file_discord(monkeypatch, tmp_path):
    import vaf.core.messaging_connections as mc
    import vaf.core.discord_send as ds
    from vaf.core.config import Config
    f = tmp_path / "report.html"
    f.write_text("x")
    monkeypatch.setattr(mc, "get_messaging_connections", lambda **k: {"main_messenger": "discord"})
    monkeypatch.setattr(mc, "get_discord_user_id", lambda *a, **k: "uid-1")
    orig_get = Config.get
    monkeypatch.setattr(Config, "get", classmethod(
        lambda cls, key, default=None: {"bot_token": "tok"} if key == "discord_config" else orig_get(key, default)
    ))
    calls = []
    monkeypatch.setattr(ds, "send_discord_dm",
                        lambda token, uid, text, **kw: (calls.append((token, uid, text, _read(kw))), True)[1])
    ok, ch = mc.send_to_main_messenger("scope", "user", "Body", file_path=str(f))
    assert ok is True and ch == "discord"
    assert len(calls) == 2
    assert calls[0][3].get("file_path") is None
    assert calls[1][3].get("file_path") == (f.name, f.read_bytes())


def test_send_to_main_messenger_forwards_file_whatsapp(monkeypatch, tmp_path):
    import vaf.core.messaging_connections as mc
    f = tmp_path / "report.html"
    f.write_text("x")
    monkeypatch.setattr(mc, "get_messaging_connections", lambda **k: {"main_messenger": "whatsapp"})
    monkeypatch.setattr(mc, "get_whatsapp_chat_jid", lambda *a, **k: "jid@s.whatsapp.net")
    captured = {}
    def _swc(username, jid, text, document_path=None, **kw):
        if document_path is None:
            captured["text"] = text
            return "Message sent via WhatsApp."
        captured["document_path"] = sent_file(document_path)
        return "Document sent via WhatsApp."
    monkeypatch.setattr("vaf.core.whatsapp_send.send_with_confirmation", _swc)
    ok, ch = mc.send_to_main_messenger("scope", "user", "Body", file_path=str(f))
    assert ok is True and ch == "whatsapp"
    assert captured["text"] == "Body"
    assert captured.get("document_path") == (f.name, f.read_bytes())           # WhatsApp uses the document-capable path


# ── B) discord low-level: multipart with file, JSON without ──────────────────────────────────────

class _Resp:
    ok = True
    status_code = 200
    text = ""


def test_send_discord_message_multipart_with_file(monkeypatch, tmp_path):
    import vaf.core.discord_send as ds
    f = tmp_path / "r.html"
    f.write_text("<html>")
    captured = {}
    monkeypatch.setattr(ds.requests, "post",
                        lambda url, **kw: (captured.update(url=url, kw=kw), _Resp())[1])
    assert ds.send_discord_message("tok", "chan", "caption", file_path=str(f)) is True
    assert "files" in captured["kw"]                          # multipart upload
    assert "payload_json" in captured["kw"]["data"]
    assert "json" not in captured["kw"]                       # NOT the text-only JSON path


def test_send_discord_message_json_without_file(monkeypatch):
    import vaf.core.discord_send as ds
    captured = []
    monkeypatch.setattr(ds.requests, "post",
                        lambda url, **kw: (captured.append(kw), _Resp())[1])
    assert ds.send_discord_message("tok", "chan", "hello", chunk=False) is True
    assert "json" in captured[0] and "files" not in captured[0]


# ── B) _push_result_to_web_ui threads the file + resolves the task owner ──────────────────────────

def test_push_result_forwards_file_and_task_scope(monkeypatch, tmp_path):
    import vaf.core.automation as auto
    import vaf.core.session as session_mod
    f = tmp_path / "out.html"
    f.write_text("<html>")
    captured = {}
    from vaf.core.messaging_connections import Delivery
    monkeypatch.setattr("vaf.core.messaging_connections.deliver_to_main_messenger",
                        lambda scope, username, text, file_path=None:
                        (captured.update(scope=scope, text=text, file_path=sent_file(file_path)),
                         Delivery(True, "telegram"))[1])
    monkeypatch.setattr("vaf.core.user_notifications.append_notification", lambda *a, **k: {})
    # short-circuit the Web UI half quickly (it is wrapped in try/except anyway)
    monkeypatch.setattr(session_mod, "SessionManager",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no web")))
    task = types.SimpleNamespace(name="My Task", user_scope_id=get_local_admin_scope_id())
    auto._push_result_to_web_ui(task, "success", "Summary body", output_file=str(f))
    assert captured.get("file_path") == (f.name, f.read_bytes())                # the file is attached on the messenger
    assert captured.get("scope") == get_local_admin_scope_id()               # delivered to the TASK's scope


def test_resolve_username_admin_scope_returns_admin(monkeypatch):
    import vaf.core.automation as auto
    from vaf.core.config import get_local_admin_scope_id, get_local_admin_username
    admin_scope = get_local_admin_scope_id()
    assert auto._resolve_username(admin_scope) == (get_local_admin_username() or "admin")
    # empty scope (single-user/local) also resolves to admin
    assert auto._resolve_username(None) == (get_local_admin_username() or "admin")


# ── attachment-only adapter mode: empty text + file delivers just the document ───────────────────
# (live 2026-08-21: an in-run send delivered the text, the post-run push was deduped away,
#  and the produced report file never reached the messenger)

def test_send_to_main_messenger_attachment_only_telegram(monkeypatch, tmp_path):
    import vaf.core.messaging_connections as mc
    f = tmp_path / "report.html"
    f.write_text("<html></html>")
    calls = _telegram_direct(monkeypatch)
    ok, ch = mc.send_to_main_messenger("scope", "user", "", file_path=str(f))
    assert ok is True and ch == "telegram"
    assert len(calls) == 1                                   # ONE message: the document itself
    assert calls[0][2].get("file_path") == (f.name, f.read_bytes())
    assert "report.html" in calls[0][1]                      # caption names the file


def test_send_to_main_messenger_refuses_empty_text_without_file(monkeypatch):
    import vaf.core.messaging_connections as mc
    import vaf.core.telegram_reply as tr
    monkeypatch.setattr(mc, "get_messaging_connections", lambda **k: {"main_messenger": "telegram"})
    monkeypatch.setattr(mc, "get_telegram_chat_id", lambda *a, **k: "12345")
    calls = []
    monkeypatch.setattr(tr, "send_telegram_reply",
                        lambda chat_id, text, **kw: (calls.append(text), True)[1])
    assert mc.send_to_main_messenger("scope", "user", "", file_path=None) == (False, None)
    # a file_path that does not exist on disk cannot rescue an empty text either
    assert mc.send_to_main_messenger("scope", "user", "   ", file_path="/nonexistent/x.html") == (False, None)
    assert calls == []                                       # nothing may go out


def test_send_to_main_messenger_attachment_only_discord(monkeypatch, tmp_path):
    import vaf.core.messaging_connections as mc
    import vaf.core.discord_send as ds
    from vaf.core.config import Config
    f = tmp_path / "report.html"
    f.write_text("x")
    monkeypatch.setattr(mc, "get_messaging_connections", lambda **k: {"main_messenger": "discord"})
    monkeypatch.setattr(mc, "get_discord_user_id", lambda *a, **k: "uid-1")
    orig_get = Config.get
    monkeypatch.setattr(Config, "get", classmethod(
        lambda cls, key, default=None: {"bot_token": "tok"} if key == "discord_config" else orig_get(key, default)
    ))
    calls = []
    monkeypatch.setattr(ds, "send_discord_dm",
                        lambda token, uid, text, **kw: (calls.append((text, _read(kw))), True)[1])
    ok, ch = mc.send_to_main_messenger("scope", "user", "", file_path=str(f))
    assert ok is True and ch == "discord"
    assert len(calls) == 1
    assert calls[0][1].get("file_path") == (f.name, f.read_bytes())


def test_send_to_main_messenger_attachment_only_whatsapp(monkeypatch, tmp_path):
    import vaf.core.messaging_connections as mc
    f = tmp_path / "report.html"
    f.write_text("x")
    monkeypatch.setattr(mc, "get_messaging_connections", lambda **k: {"main_messenger": "whatsapp"})
    monkeypatch.setattr(mc, "get_whatsapp_chat_jid", lambda *a, **k: "jid@s.whatsapp.net")
    text_sends = []
    captured = {}
    def _swc(username, jid, text, document_path=None, **kw):
        if document_path is None:
            text_sends.append(text)
            return "Message sent via WhatsApp."
        captured.update(text=text, document_path=sent_file(document_path))
        return "Document sent via WhatsApp."
    monkeypatch.setattr("vaf.core.whatsapp_send.send_with_confirmation", _swc)
    ok, ch = mc.send_to_main_messenger("scope", "user", "", file_path=str(f))
    assert ok is True and ch == "whatsapp"
    assert text_sends == []                                  # no separate text message
    assert captured.get("document_path") == (f.name, f.read_bytes())


def test_send_to_main_messenger_whatsapp_error_string_is_failure(monkeypatch, tmp_path):
    import vaf.core.messaging_connections as mc
    f = tmp_path / "report.html"
    f.write_text("x")
    monkeypatch.setattr(mc, "get_messaging_connections", lambda **k: {"main_messenger": "whatsapp"})
    monkeypatch.setattr(mc, "get_whatsapp_chat_jid", lambda *a, **k: "jid@s.whatsapp.net")
    monkeypatch.setattr("vaf.core.whatsapp_send.send_with_confirmation",
                        lambda *a, **k: "WhatsApp could not deliver the message: timeout")
    # the send reports outcomes as prose strings - an error string is NOT a delivery
    assert mc.send_to_main_messenger("scope", "user", "", file_path=str(f)) == (False, None)


@pytest.mark.parametrize("answer", [
    "WhatsApp could not deliver the message: WhatsApp not connected",
    "No WhatsApp process runs for this account. Start or link WhatsApp in Settings, Connections.",
    None,
], ids=["not-connected", "no-process", "no-confirmation"])
def test_a_whatsapp_text_counts_as_sent_only_when_confirmed(monkeypatch, answer):
    """And a reminder it did not reach becomes a notification. MUTATION: `send_text` of
    `_via_whatsapp` returns True for any answer - red; count SEND_UNCONFIRMED as sent - the last
    row goes red."""
    import vaf.core.messaging_connections as mc
    from vaf.core import reminders, whatsapp_send
    monkeypatch.setattr(mc, "get_messaging_connections", lambda **k: {"main_messenger": "whatsapp"})
    monkeypatch.setattr(mc, "get_whatsapp_chat_jid", lambda *a, **k: "jid@s.whatsapp.net")
    monkeypatch.setattr(mc, "_record_outbound", lambda *a, **k: None)
    monkeypatch.setattr(whatsapp_send, "send_with_confirmation",
                        lambda *a, **k: answer or whatsapp_send.SEND_UNCONFIRMED)
    notes = []
    monkeypatch.setattr("vaf.core.user_notifications.append_notification",
                        lambda scope, **k: notes.append((scope, k["summary"])))
    assert mc.send_to_main_messenger("scope", "user", "Body") == (False, None)
    reminders._deliver({"user_scope_id": "scope", "username": "user", "message": "dentist"})
    assert notes == [("scope", "dentist")]
    monkeypatch.setattr(whatsapp_send, "send_with_confirmation", lambda *a, **k: whatsapp_send.SENT_TEXTS[0])
    assert mc.send_to_main_messenger("scope", "user", "Body") == (True, "whatsapp")
    reminders._deliver({"user_scope_id": "scope", "username": "user", "message": "dentist"})
    assert len(notes) == 1


# ── lane: suppressed text push still hands over the produced file ────────────────────────────────

def _push_env(monkeypatch, delivery=(True, "telegram"), notes=None):
    """Silence Web UI + notifications; capture messenger sends."""
    import vaf.core.session as session_mod
    from vaf.core.messaging_connections import Delivery
    sends = []
    monkeypatch.setattr("vaf.core.messaging_connections.deliver_to_main_messenger",
                        lambda scope, username, text, file_path=None:
                        (sends.append({"scope": scope, "text": text, "file_path": sent_file(file_path)}),
                         Delivery(*delivery))[1])
    monkeypatch.setattr("vaf.core.user_notifications.append_notification",
                        lambda *a, **k: (notes if notes is not None else []).append(k["summary"]))
    monkeypatch.setattr(session_mod, "SessionManager",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no web")))
    return sends


def test_push_result_file_follow_up_when_text_suppressed(monkeypatch, tmp_path):
    import vaf.core.automation as auto
    f = tmp_path / "out.html"
    f.write_text("<html>")
    sends = _push_env(monkeypatch)
    task = types.SimpleNamespace(name="My Task", user_scope_id=get_local_admin_scope_id())
    auto._push_result_to_web_ui(task, "success", "Summary body",
                                output_file=str(f), deliver_messenger=False)
    assert len(sends) == 1
    assert sends[0]["file_path"] == (f.name, f.read_bytes())       # the produced file still reaches the messenger
    assert sends[0]["text"] == ""                # attachment-only: no duplicate summary text


def test_push_result_suppressed_without_file_stays_silent(monkeypatch):
    import vaf.core.automation as auto
    sends = _push_env(monkeypatch)
    task = types.SimpleNamespace(name="My Task", user_scope_id=get_local_admin_scope_id())
    auto._push_result_to_web_ui(task, "success", "Summary body",
                                output_file=None, deliver_messenger=False)
    assert sends == []                           # live 2026-07-14 dedup unchanged: nothing pushed


def test_a_long_result_arrives_whole(monkeypatch, tmp_path):
    """In the chat and at the messenger's sender, which splits it itself. MUTATION: cut the text
    in `_push_result_to_web_ui`."""
    import vaf.core.automation as auto
    import vaf.core.session as session_mod
    sends = _push_env(monkeypatch)
    stored = []

    class _Sessions:
        def newest_web_chat(self, scope):
            return "green123456"

        def append_background_message(self, sid, text, kind=None):
            stored.append(text)

    monkeypatch.setattr(session_mod, "SessionManager", _Sessions)
    text = " ".join(f"word{n:05d}" for n in range(500))          # 4999 characters
    task = types.SimpleNamespace(name="My Task", user_scope_id=get_local_admin_scope_id())
    auto._push_result_to_web_ui(task, "success", text)
    assert len(stored) == 1 and stored[0].endswith(text)
    assert len(sends) == 1 and sends[0]["text"].endswith(text)


def test_push_result_no_second_document_when_file_sent_in_run(monkeypatch, tmp_path):
    import vaf.core.automation as auto
    f = tmp_path / "out.html"
    f.write_text("<html>")
    sends = _push_env(monkeypatch)
    task = types.SimpleNamespace(name="My Task", user_scope_id=get_local_admin_scope_id())
    auto._push_result_to_web_ui(task, "success", "Summary body", output_file=str(f),
                                deliver_messenger=False, file_delivered_in_run=True)
    assert sends == []                           # a workflow send step already attached the document


@pytest.mark.parametrize("deliver_messenger", [True, False], ids=["text and file", "file alone"])
def test_the_notification_names_a_file_the_messenger_did_not_get(monkeypatch, tmp_path, deliver_messenger):
    """Also one that could not be opened, and never with its path. MUTATION: leave either note out
    in `_push_result_to_web_ui` - red; put ``output_file`` in for the name - red."""
    import vaf.core.automation as auto
    from vaf.core.messaging_connections import TEXT_REFUSED, UNCONFIRMED
    f = tmp_path / "out.html"
    f.write_text("<html>")
    task = types.SimpleNamespace(name="My Task", user_scope_id=get_local_admin_scope_id())
    failed = (True, "telegram") if deliver_messenger else (False, None)

    def note(delivery, path, **more):
        notes = []
        _push_env(monkeypatch, delivery, notes)
        auto._push_result_to_web_ui(task, "success", "Summary body", output_file=str(path),
                                    deliver_messenger=deliver_messenger, **more)
        return notes
    assert note((*failed, "It is too large."), f) == [
        "Summary body\n\nout.html was not sent to your messenger: It is too large. Ask me for a link to it."]
    assert note((False, None, TEXT_REFUSED), f) == [
        "Summary body\n\nout.html was not sent to your messenger: The message it belongs to did not go "
        "out. Ask me for a link to it."]
    assert note((*failed, UNCONFIRMED), f) == [
        "Summary body\n\nout.html may not have arrived on your messenger. Ask me for a link if it is missing."]
    assert note((True, "telegram"), tmp_path / "gone.html") == [
        "Summary body\n\ngone.html was not sent to your messenger: It could not be opened. "
        "Ask me what became of it."]
    # nothing to say: it arrived, it went out in the run, or there is no messenger at all
    assert note((True, "telegram"), f) == ["Summary body"]
    assert note((False, None), f) == ["Summary body"]
    if deliver_messenger:
        assert note((False, None), tmp_path / "gone.html") == ["Summary body"]
    else:
        assert note((True, "telegram"), tmp_path / "gone.html", file_delivered_in_run=True) == ["Summary body"]


def test_a_send_in_the_run_that_lost_its_file_does_not_stand_for_the_file(monkeypatch, tmp_path):
    """What the tool answers then, read by the automation: the text went out, the file did not,
    so the result's own push tries it once more. MUTATION: answer "Message and document ..." in
    `SendToUserTool.run` for a file with an error - red."""
    import vaf.core.automation as auto
    import vaf.core.messaging_connections as mc
    from vaf.core.outgoing_file import OutgoingFile
    from vaf.tools import send_to_user
    f = tmp_path / "out.html"
    f.write_text("<html>")
    monkeypatch.setattr(mc, "deliver_to_main_messenger",
                        lambda *a, **k: mc.Delivery(True, "telegram", "it is too large"))
    monkeypatch.setattr(send_to_user, "outgoing_allowed",
                        lambda path: (OutgoingFile.of(path), path, ""))
    answer = send_to_user.SendToUserTool().run(message="done", file_path=str(f))
    steps = [{"tool": "send_to_user", "status": "success", "result": answer}]
    history = [{"role": "tool", "tool_call_id": "1", "name": "send_to_user", "content": answer}]
    assert auto._delivered_via_send_step(steps) and auto._delivered_via_agent_history(history)
    assert not auto._file_delivered_via_send_step(steps)
    assert not auto._file_delivered_via_agent_history(history)


@pytest.mark.parametrize("tool", ["send_to_user", "send_telegram", "send_discord"])
def test_a_document_that_may_have_arrived_in_the_run_is_not_sent_again(monkeypatch, tmp_path, tool):
    """Each tool's real answer, read by both lanes: the steps of a workflow, and the summary a
    prompt run's history keeps of its tools, which holds 200 characters of an answer. MUTATION:
    leave `_DOCUMENT_UNCONFIRMED` out of `_carried_the_document` - red; put the file's name before
    those words in `SendToUserTool` - red (cut off by a long name)."""
    import vaf.core.automation as auto
    import vaf.core.messaging_connections as mc
    from vaf.core import discord_send, telegram_send
    from vaf.core.outgoing_file import ArrivalUnknown, OutgoingFile
    from vaf.tools import send_discord, send_telegram, send_to_user
    from test_send_to_user import _squash

    def unknown(*_a, **_k):
        raise ArrivalUnknown()
    f = tmp_path / ("a long name " * 18 + ".html")
    f.write_text("<html>")
    monkeypatch.setattr(mc, "deliver_to_main_messenger",
                        lambda *a, **k: mc.Delivery(True, "telegram", mc.UNCONFIRMED))
    monkeypatch.setattr(telegram_send, "send_telegram_message", unknown)
    monkeypatch.setattr(discord_send, "send_discord_dm", unknown)
    monkeypatch.setattr(mc, "get_telegram_chat_id", lambda *_a: "77")
    monkeypatch.setattr(mc, "get_discord_user_id", lambda *_a: "78")
    monkeypatch.setattr(send_discord, "channel_secret", lambda _name: "token")
    monkeypatch.setattr("vaf.core.session.SessionManager.append_background_message", lambda *_a, **_k: None)
    monkeypatch.setattr("vaf.core.channel_message_store.append_message", lambda **_k: None)
    module = {"send_to_user": send_to_user, "send_telegram": send_telegram, "send_discord": send_discord}[tool]
    monkeypatch.setattr(module, "outgoing_allowed", lambda path: (OutgoingFile.of(path), path, ""))
    kind = {"send_to_user": send_to_user.SendToUserTool, "send_telegram": send_telegram.SendTelegramTool,
            "send_discord": send_discord.SendDiscordTool}[tool]
    answer = kind().run(message="done", file_path=str(f))
    assert "may not have arrived" in answer, answer
    steps = [{"tool": tool, "status": "success", "result": answer}]
    history = _squash([{"role": "tool", "tool_call_id": "1", "name": tool, "content": answer}])
    for text, file in ((auto._delivered_via_send_step(steps), auto._file_delivered_via_send_step(steps)),
                       (auto._delivered_via_agent_history(history),
                        auto._file_delivered_via_agent_history(history))):
        assert text and file
        sends = _push_env(monkeypatch)
        task = types.SimpleNamespace(name="My Task", user_scope_id=get_local_admin_scope_id())
        auto._push_result_to_web_ui(task, "success", "Summary body", output_file=str(f),
                                    deliver_messenger=not text, file_delivered_in_run=file)
        assert sends == []


def test_run_task_wires_file_dedup_flags():
    # Wiring guard: both lanes must PASS the file-dedup flag - the stage alone
    # (tested above) cannot prove the call sites thread it through.
    import inspect
    import vaf.core.automation as auto
    src = inspect.getsource(auto.AutomationManager.run_task)
    # Each lane sets the flag from its own evidence; the one delivery for both passes it.
    assert "file_delivered_in_run = _file_delivered_via_send_step(step_results)" in src
    assert "file_delivered_in_run = _file_delivered_via_agent_history(" in src
    assert src.count("file_delivered_in_run=file_delivered_in_run") == 1
