# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What the WhatsApp routes answer when something did not work: a code, its values and an
English sentence.

`ANSWERS` is the one list of codes. An interface decides by the `code` and shows its own
words; ours has them under `settings.whatsappAnswers` in web/messages/*.json, one key per code
(tests/test_whatsapp_answers.py holds both lists equal). The English sentence stays in
`detail` (`error` in the QR poll), for a log, a script and an interface that does not know the
code yet. Its wording may change; a code keeps its meaning.

`Answer` is a string that carries its code, so it goes through every `(ok, message)` result and
every comparison like the plain text did. A string method, an f-string and `+` give a plain
string without the code: an answer is passed on as it is, never wrapped.

A `reason` is technical and English (an operating system's words, npm's, the WhatsApp
library's). It says nothing the sentence next to it does not say.
"""
import re
from typing import Any, Dict, List, Mapping

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

ANSWERS: Dict[str, str] = {
    # Linking
    "preparing": "Preparing the WhatsApp bridge (installing its dependencies)...",
    "waiting": "Start QR flow from Settings -> Connections.",
    "logged_out": "Logged out. Auth cleared. Use Reset to get a new QR code.",
    "login_rejected": "Login failed (401/device_removed). Try: disable VPN, different network, or wait 24h.",
    "connection_closed": "Connection closed (code {status}). Reset & get new QR code.",
    "login_in_use": ("WhatsApp is running on this account's login. Use Re-link in the WhatsApp "
                     "window, or stop WhatsApp, before you scan a new code."),
    "link_process_survived": ("The phone is linked, but the setup process did not stop. Restart VAF, "
                              "or ask whoever runs this server to restart it, then start WhatsApp."),
    "account_ended": "WhatsApp setup stopped: this account was deactivated or deleted.",
    "flow_busy": "WhatsApp setup is still busy for this account. Try again in a few seconds.",
    "login_not_removed": ("The WhatsApp login could not be removed completely. Try again, or ask "
                          "whoever runs this server to check the folder permissions."),
    "login_name_unusable": ("This account's name cannot be used as a folder name, so its WhatsApp "
                            "login cannot be removed here. The folder this name opens may belong to "
                            "another account; ask whoever runs this server to check it before "
                            "removing anything."),
    "login_copy_failed": ("VAF could not make a copy of the login before updating WhatsApp ({reason}). "
                          "Free some disk space or check the permissions of the .vaf folder, then start "
                          "WhatsApp again."),
    "login_folder_failed": "The WhatsApp session folder could not be prepared: {reason}",
    "qr_not_drawn": "The QR code could not be drawn. Try again with a new code.",
    "link_process_ended": "Process exited (code {status}). Check logs/whatsapp_qr_<date>.log for details.",
    "bridge_error": "WhatsApp reported an error: {reason}",
    "internal_error": "Internal error: {reason}",
    # Installation
    "node_missing": ("Node.js not found. WhatsApp needs Node.js {needed} or newer with npm; install a "
                     "current Node.js, then start WhatsApp again."),
    "node_too_old": ("WhatsApp needs Node.js {needed} or newer; this machine runs {version}. "
                     "Install a current Node.js, then start WhatsApp again."),
    "npm_missing": ("npm not found. WhatsApp needs Node.js {needed} or newer with npm; install a "
                    "current Node.js, then start WhatsApp again."),
    "bridge_files_missing": "The WhatsApp bridge is missing from this VAF installation.",
    "packages_failed": ("WhatsApp bridge dependency install failed: {reason}. Check the network "
                        "connection, then start WhatsApp again."),
    "packages_checksum": ("A WhatsApp package did not match the checksum recorded for this VAF version, "
                          "so it was not installed. Often a proxy, a package mirror or a virus scanner "
                          "changed the download."),
    "packages_read_only": ("The folder of the WhatsApp packages is not writable; run `npm ci --omit=dev` "
                           "there with the right permissions."),
    "packages_wait_for_end": ("The WhatsApp packages are installed once the running WhatsApp process has "
                              "ended; restart VAF."),
    "library_mismatch": ("WhatsApp library {installed} is installed, but this VAF needs version {needed}. "
                         "Restart VAF or run \"vaf update\", which install the right one."),
    # Start and stop
    "not_startable": ("WhatsApp is not linked or not switched on for your account. "
                      "Link it and turn it on in Settings, Connections."),
    "bridge_stopping": "WhatsApp is stopping; try again in a few seconds.",
    "start_failed": ("Failed to start WhatsApp. Ensure Node.js is installed and npm ci --omit=dev was run "
                     "in vaf/whatsapp_node."),
    "start_failed_ask_admin": "Failed to start WhatsApp. Ask an admin to check the WhatsApp installation.",
    "start_cancelled": "WhatsApp was stopped for this account before it had started.",
    "stop_failed": "WhatsApp did not stop for this account; try again.",
    "previous_not_ended": ("The previous WhatsApp connection of this account has not ended yet. "
                           "Try again shortly."),
    "restart_overran": "The old WhatsApp process did not stop in time; try again.",
    "nobody_to_run": ("No account has WhatsApp linked and switched on. Link WhatsApp and switch it on "
                      "first."),
    "no_process": "No WhatsApp process runs for this account. Start or link WhatsApp in Settings, Connections.",
    # One line per account of `params.accounts` (`accounts_not_started` below).
    "accounts_not_started": "WhatsApp did not start for {name}: {reason}",
    # The window
    "own_number_only": "You can only register your own number.",
    "unknown_account": "There is no active VAF account called '{name}'. Type the account's exact user name.",
    "agents_own_number": ("This is the agent's own linked number. Register the number you chat from, not "
                          "the one you scanned the QR code with."),
    "lid_not_valid": ("lid_jid must be the chat's WhatsApp ID: digits followed by @lid "
                      "(e.g. 123456789012345@lid)."),
    "phone_not_valid": ("phone_number must be a phone number of 7 to 15 digits in international form "
                        "(e.g. +491701234567)."),
    "lid_is_the_number": "This ID is the number itself, not a WhatsApp LID; nothing to assign.",
    "too_many_assigned": "This account already has {limit} assigned chats. Ask an admin to assign this one.",
    "names_not_fetched": "Contact sync failed: {reason}",
    "older_not_fetched": "History request failed: {reason}",
    "send_failed": "WhatsApp could not deliver the message: {reason}",
    "send_unconfirmed": ("No delivery confirmation from WhatsApp within the time limit. The message may "
                         "have arrived; look in WhatsApp before you send it again."),
    "send_not_taken": "VAF's WhatsApp connection did not take the message in time, so it was not sent.",
    "message_too_long": "The message is too long; {limit} characters is the most.",
    # Not caused by the person
    "composer_off": "the Composer is disabled",
    "bad_request": "The request is not valid.",
    # user_routes.UNLINKED_SIGN_IN, word for word: a sign-in without a scope or a name.
    "sign_in_again": "This sign-in is not linked to an account. Sign out and sign in again.",
    "no_access": "Access denied",
    "not_found": "Not found",
    "failed": "WhatsApp could not do this: {reason}",
}

# The codes wa-bridge.js puts on its `error` lines. Everything else it says is a `bridge_error`
# with its text as the reason: the line comes from a child process, so its code is looked up
# here and never passed on unread.
NODE_CODES = ("logged_out", "login_rejected", "connection_closed", "library_mismatch")

#: The longest `reason` (and any other text value) an answer carries.
VALUE_LIMIT = 300


def value_names(code: str) -> List[str]:
    """The names of the values the sentence of `code` needs."""
    return sorted(set(re.findall(r"\{(\w+)\}", ANSWERS[code])))


class Answer(str):
    """An English sentence with its `code` and the values (`params`) other words need."""

    code: str
    params: Dict[str, Any]

    def __new__(cls, text: str = "", code: str = "failed", params: Any = None) -> "Answer":
        self = super().__new__(cls, text)
        self.code = code
        self.params = {k: v[:VALUE_LIMIT] if isinstance(v, str) else v for k, v in (params or {}).items()}
        return self


def answer(code: str, text: str = "", /, **params: Any) -> Answer:
    """The answer for `code`. `text` replaces the table's sentence where this place knows more
    (a folder, what stays installed); the code and its values are the same."""
    return Answer(text or ANSWERS[code].format(**params), code, params)


def as_answer(text: Any, code: str = "failed") -> Answer:
    """`text` as it is when it is an answer; a plain text becomes one under `code`, and is that
    code's `reason` where the code has one."""
    if isinstance(text, Answer):
        return text
    text = str(text or "")
    return Answer(text, code, {"reason": text} if "reason" in value_names(code) else {})


def coded(text: Any) -> Dict[str, Any]:
    """The two fields every coded answer carries next to its English sentence."""
    known = as_answer(text)
    return {"code": known.code, "params": known.params}


def node_answer(line: Mapping[str, Any]) -> Answer:
    """The answer for one `error` line of wa-bridge.js: its own code when that is one of
    `NODE_CODES` with every value the sentence needs, else `bridge_error`."""
    text = str(line.get("message") or "Unknown error")
    code, values = line.get("code"), line.get("params")
    if isinstance(code, str) and code in NODE_CODES:
        needed = value_names(code)
        values = values if isinstance(values, dict) else {}
        params = {k: values[k] for k in needed if isinstance(values.get(k), (str, int))}
        if len(params) == len(needed):
            return Answer(text, code, params)
    return Answer(text, "bridge_error", {"reason": text})


def account_lines(refused: Mapping[str, str]) -> List[Dict[str, Any]]:
    """The accounts a start of the whole bridge left out, each with its own coded reason."""
    return [{"name": name, "detail": str(why), **coded(why)} for name, why in sorted(refused.items())]


def accounts_not_started(refused: Mapping[str, str]) -> Answer:
    """One English line per account, the accounts themselves in `params.accounts`."""
    return Answer("\n".join(f"WhatsApp did not start for {name}: {why}" for name, why in sorted(refused.items())),
                  "accounts_not_started", {"accounts": account_lines(refused)})


class WhatsAppRefused(HTTPException):
    """A refusal of a WhatsApp route; `CodedRoute` adds the code to its answer."""

    def __init__(self, status_code: int, text: Any, code: str = "failed") -> None:
        known = as_answer(text, code)
        super().__init__(status_code=status_code, detail=str(known))
        self.code, self.params = known.code, known.params


def refused(status_code: int, text: Any, code: str = "failed") -> WhatsAppRefused:
    """What a route raises: `text` as the English `detail`, under its own code when it is an
    answer, else under `code`."""
    return WhatsAppRefused(status_code, text, code)


class CodedRoute(APIRoute):
    """Answers a `WhatsAppRefused` as `{"detail", "code", "params"}`; every other error, and a
    refusal of the sign-in, is answered as on any route."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def with_code(request):
            try:
                return await handler(request)
            except WhatsAppRefused as e:
                return JSONResponse(status_code=e.status_code,
                                    content={"detail": e.detail, "code": e.code, "params": e.params})
        return with_code
