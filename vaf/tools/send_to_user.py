# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Channel-agnostic proactive delivery to the session owner.

Thin wrapper over the one canonical "reach the user on their main channel"
helper (vaf/core/messaging_connections.deliver_to_main_messenger): the concrete
platform (Telegram/WhatsApp/Discord) is resolved at RUN time from the user's
main_messenger identity field, never chosen by the model. This is the channel
model's rule side: workflows and automations teach ONE delivery step; adding a
messaging platform means extending the router adapter, not any prompt.

Delivery contract (inherited from the router): the text send decides success,
a file attachment is best-effort and sent separately; one that did not arrive is named in the
result with the reason, never reported as sent. When no messenger is
reachable the tool never drops the content silently: it posts a Web UI
notification preview and reports the fallback honestly in its result string.
"""

import re
from contextlib import nullcontext

from vaf.core.completion import strip_think_blocks
from vaf.tools.base import BaseTool
from vaf.core.channels import channel_label
from vaf.core.outgoing_file import UNCONFIRMED_STEP
from vaf.tools.filesystem import outgoing_allowed


class SendToUserTool(BaseTool):
    """
    Deliver a message (and optionally a produced file) to the session owner on
    their configured main messenger, whichever platform that is.
    """
    name = "send_to_user"
    category    = "messaging"
    identity_kwargs = ("user_role", "user_scope_id", "username")
    # "write", not "read" - the mode names the ROOT SET, not the operation: "read" would
    # make skill files shared by OTHER users attachable to an outgoing message.
    file_access = "write"
    permission_level = "write"
    side_effect_class = "irreversible"
    channel_restrictions = ()
    admin_only = False
    description = (
        "Send a message to the user on their configured main messenger (channel-agnostic: "
        "resolves Telegram/WhatsApp/Discord at runtime from main_messenger). "
        "Preferred delivery step for automations/workflows and whenever the user did not name a platform. "
        "Use a platform tool (send_telegram, ...) ONLY when the user explicitly asked for that platform. "
        "Optionally attaches a file (best-effort). Falls back to a Web UI notification when no messenger is connected."
    )
    input_examples = [
        {"message": "Your report is ready."},
        {"message": "Weather summary: 18-24 C, 10% rain.", "file_path": "/home/user/Documents/report.html"},
    ]
    parameters = {
        "type": "object",
        "properties": {
            "message": {
                "type": "string",
                "description": "The final, user-facing message text. Sent VERBATIM - no LLM processes it after this call.",
            },
            "file_path": {
                "type": "string",
                "description": "Optional. Full path to a produced file (report, PDF, HTML, ...) to attach. Attachment is best-effort; the message itself always takes priority.",
            },
        },
        "required": ["message"],
    }

    def budget_seconds(self, args):
        # A long text, a large file after it that is uploaded twice, and a note about each:
        # about 345 s over Telegram (`telegram_send.TEXT_BEFORE_FILE_S`). An abandoned call
        # keeps sending while its step counts as failed, and the result would go out again.
        if not str(args.get("file_path") or "").strip():
            return None
        from vaf.core.bounded_run import default_timeout_seconds
        return max(default_timeout_seconds(), 360)

    def run(self, **kwargs) -> str:
        message = (kwargs.get("message") or "").strip()
        if not message:
            return "No message provided. Pass the final user-facing message text to send."

        username = kwargs.get("username") or "admin"
        user_scope_id = kwargs.get("user_scope_id")

        # Same outgoing hygiene as the per-platform send tools: this wrapper must
        # not become the one unfiltered outbound lane.
        out = re.sub(r"\n{3,}", "\n\n", strip_think_blocks(message or "")).strip()
        try:
            from vaf.core.outbound_sanitizer import sanitize_outgoing_message
            out = sanitize_outgoing_message(out)
        except Exception:
            pass
        if not out:
            return (
                "Message was blocked (contained internal system content). "
                "Send a clean user-facing message without any internal context markers."
            )

        try:
            from vaf.core.messaging_connections import deliver_to_main_messenger
        except ImportError as e:
            return f"Messenger delivery unavailable: {e}"

        # Attachment is best-effort by contract: a missing file must not kill the
        # text delivery, but an unsafe path is refused outright.
        attach = None
        attach_warning = ""
        file_path_str = (kwargs.get("file_path") or "").strip()
        if file_path_str:
            attach, _path, refusal = outgoing_allowed(file_path_str)
            if refusal:
                return refusal
            if not attach:
                attach_warning = f" WARNING: attachment skipped - file not found: {file_path_str}"

        with attach or nullcontext():
            done = deliver_to_main_messenger(user_scope_id, username, out, file_path=attach)
            # Asked while the file is open: only a size refusal is answered with a smaller file.
            refusal = attach.refusal_for(done.channel) if attach and done.channel else ""
        channel = done.channel
        if done.sent and channel:
            label = channel_label(channel)
            cut = ""
            if done.text_unclear:
                cut = (f' Its beginning arrived, up to "{done.text_cut}"; nobody confirmed the part after '
                       "it. Ask the user where the text ends before you send the rest.")
            elif done.text_cut:
                cut = f' Only its beginning arrived, up to "{done.text_cut}". Send the rest, not all of it again.'
            if attach and done.file_unconfirmed:
                # The words an automation reads as "do not attach it again", in front of the name:
                # the turn's summary keeps only the first 200 characters.
                return (f"Message sent to the user via {label}, but its document may not have "
                        f"arrived: {attach.name}. {UNCONFIRMED_STEP}{cut}")
            if attach and done.file_error:
                attach_warning = f" WARNING: {attach.name} was not sent. " + (
                    refusal or f"{done.file_error} You can send a link to it.")
                attach = None
            # The Veyllo App keeps a message no device took at once: say so, with whether a
            # push notice goes out, so the model does not send it again.
            kept = ""
            if channel == "veyllo_app":
                try:
                    from vaf.core.app_link import bridge as app_bridge
                    note = app_bridge.delivery_note(user_scope_id)
                    kept = f" {note}" if note else ""
                except Exception:
                    kept = ""
            if attach:
                return (f"Message and document {attach.name} sent to the user via "
                        f"{label}." + cut + kept + attach_warning)
            return f"Message sent to the user via {label}." + cut + kept + attach_warning

        # No messenger reachable (main_messenger unset, channel not connected, or the
        # send failed). Never drop silently: surface a preview in the Web UI
        # notifications, scoped to this user at the emit site.
        try:
            from vaf.core.user_notifications import append_notification
            preview = (out[:400] + "...") if len(out) > 400 else out
            append_notification(
                user_scope_id,
                kind="channel_reply",
                title="Message for you",
                status="skipped",
                summary=preview,
            )
        except Exception:
            pass
        if done.text_unclear:
            document = f" The document {attach.name} was not sent." if attach else attach_warning
            return (f"The message may have reached the user's messenger. {UNCONFIRMED_STEP} A preview "
                    f"was posted to the user's Web UI notifications.{document}")
        return (
            "Could not deliver via messenger: no main_messenger configured, its channel is not "
            "connected, or the send failed. A preview was posted to the user's Web UI notifications."
            " If you are in an interactive chat, present the content directly in your reply."
            + attach_warning
        )
