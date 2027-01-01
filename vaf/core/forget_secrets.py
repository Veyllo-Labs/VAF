# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Forget a credential that came through a chat, everywhere VAF keeps that chat.

A person gives the agent a password in the chat - in the browser, in the terminal, over
Telegram - and the agent stores it (the store_credential tool, vaf/core/user_secrets.py). From
then on the value must not stay where the chat is kept: measured before this existed, one
password pasted into a chat travelled with every later turn and sat in the saved chat, the
stored intent, the context archives and the channel store.

What this does, and the one rule it keeps: NOTHING IS DELETED. A message that carried the
value keeps its place, its role and its tool-call pairing; only the value inside it becomes a
placeholder, `[VAF_SECRET_FTP_PASS]`. A history with a missing message breaks the provider's
contract (every tool call must be answered, turns must alternate), so a deletion would trade a
leak for a broken chat.

The sinks, in the order a value reaches them:

- the running agent's history, at once for everything the provider does not replay verbatim;
  Anthropic's raw assistant blocks (signed thinking) are left alone for the rest of the turn and
  dropped where they carry the value when the next turn starts (`forget_in_history`), because a
  changed signed block is refused and a missing one in the live turn too. Until then they are
  in this process's memory only: the save and the memory compaction scrub on their own;
- the agent's context manager (intent, state, the snapshots it archived) and the per-chat main
  persistence (the stored intent, working memory);
- every later save of the chat (`SessionManager.save` asks `session_env`), which is what
  catches the person's message: the runner writes it when the turn ends;
- every deleted copy of the chat that can still be brought back (vaf/core/deleted_chats.py), and a
  chat as it is moved there;
- the last-interaction preview and the channel store;
- the debug logs of the last two days (`scrub_recent_logs`);
- whatever a lane registered with `add_listener`: the terminal's input history file, the
  word-suggestion corpus (in every process that holds one, vaf/cli/autosuggest.py), the Telegram
  bridge (which tries to delete the person's message there), the
  web chat (which drops its cached copy), and the chat's live record (`vaf/harness/live_view.py`,
  the streamed text, tool results, worker lines and the queued prompt a browser is shown when it
  opens the chat again), which is scrubbed at once and scrubs every later event of the chat;
- the Veyllo App room's waiting questions (vaf/core/app_link/room.py), shown from the queue until
  the turn is stored: their text is scrubbed with the chat's forgotten values whenever the room
  is built, and a forget rebuilds the room's cached projection (the values are part of its key);
- the observers (`hide`): every event of the agent's port (vaf/core/agent_events.py), to the
  sink and every listener; the three web frames that carry a reply to the chat's tabs and a
  room's watchers (`agent_message_update`, whose growing text also holds back the first
  characters of a value until the rest arrives, `open_tail` through `settled_length`, the one
  rule of VAF's three streaming hosts: the chat runner, its sub-agent drain and the terminal;
  `agent_message_append`; and
  `message_complete`, which Auto-TTS speaks); the last-interaction preview shown in the
  person's other chats, hidden whole before it is cut and written when the message arrives;
  and a cross-chat excerpt, masked with its own chat's values before it is shown in another.

The observers also get what the person TYPED before any tool declared it secret. The value is
in the turn's prompt from its start (the stored intent) and the context gauge publishes that
prompt before the model is even called; measured before this existed, it was the one event of
such a turn that carried the value to every listener and to the web chat's tabs. So the turn's
door (`Agent._forget_at_turn_boundary`) reads a person's message or a background run's own prompt
(`user_secrets.typed_values`), never a turn VAF writes itself in a chat (a delivered sub-agent
result, a wake), and HOLDS what it finds for the chat's observers (`hold_typed`). Held values are never written
to the registry the saves read: the chat, its saved file and the model keep the text as typed,
and a word mistaken for a credential costs a masked word in an observer's copy, never the
conversation. A held value shows as `[redacted]`, a forgotten one as its `[NAME]`. A held
value of letters only is replaced as a whole word, never inside another word, never in a dict
key and never in a structural field (`type`, `role`, `subType`), so a word mistaken for a
credential ("Passwort: bitte neu setzen") cannot break an event's shape. A chat holds at most
MAX_HELD_PER_CHAT values; a new one pushes out the oldest.

NAMED BOUNDARIES - where the value stays, stated so nobody promises more:
- the model provider received the turn;
- WhatsApp and Discord keep the message on the platform (a bot cannot delete a person's
  message there); Telegram can, within 48 hours;
- the Veyllo App keeps what reached the device: a line the person wrote in the Veyllo App room
  on VAF, a reply, a message; VAF has no message that takes a delivered line back;
- the tray log, which a logging handler holds open (it carries voice transcripts, not typed
  text), a terminal's scrollback and, until it is closed, the lines behind its arrow keys; the
  debug logs of the day and the day before ARE scrubbed (`scrub_recent_logs`);
- context archives written by another agent process, which record no chat to find them by;
- what the detector does not read is not held: a value typed with no credential word and no
  known token shape ("FTP: bob / Zz8#qqLm2"), and a short value of one kind of character after a
  verb ("Passwort ist letmein", "mein passwort ist 1234"), which the phrase rule leaves alone so
  that "das passwort ist falsch" holds nothing; and a value written in another order than the
  phrase rule reads: before the word ("X ist mein Passwort"), more than four words after it, past
  a sentence break ("pw? Es ist X"), as a second value ("Zugangsdaten: admin / X") or with an
  invisible character inside, or after a further word between the verb and the value ("pw ist
  danach X"); and the middle of a message longer than twice 64,000 characters, of which the
  first and the last 64,000 are read (user_secrets.MAX_TYPED_TEXT). Such a value is recognised
  only when the agent stores it, and the events before that carry it;
- a message holds at most user_secrets.MAX_TYPED_VALUES values, a sentence's before a pasted
  configuration's, so the 33rd key of a configuration with no sentence around it is not held;
- a growing reply holds back the start of a value, a long one found by its first
  MAX_OPEN_TAIL characters; a reply that repeats those characters more than _LONG_START_TRIES
  times in the stretch a value could still end in shows a long value's start;
- held values live in this process for its lifetime: after a restart, or in a sub-agent's
  process, a value that was never stored is shown to the chat's observers again;
- `on_token` / the stream callback of an embedder is the model's text as generated and is not
  masked: a value cut across two deltas cannot be hidden without holding text back;
- the Veyllo App's reply stream (`app_link.bridge.stream_round`, `finish_reply`) sends the
  reply's text to the account's own devices as it is written, with only the first characters
  of a value held back as in the web stream: it is sent as increments of the raw text, and a
  value replaced in the middle would no longer continue what was already sent.

A value shorter than user_secrets.MIN_SCRUB_LENGTH is not replaced: replacing every "abc" in a
chat would wreck the chat and protect nothing.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from vaf.core.listeners import Listeners
from vaf.core.user_secrets import MIN_SCRUB_LENGTH

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_by_session: Dict[str, Dict[str, str]] = {}
# Values a person typed in a credential phrase, per chat: hidden from observers, never from the
# chat (`hold_typed`). A list, so the order they were found in is kept.
_held_by_session: Dict[str, List[str]] = {}
_listeners = Listeners(on_error=lambda fn, exc: logger.warning(
    "forget listener %s failed: %s", getattr(fn, "__name__", fn), exc))

#: The most typed values one chat holds for its observers. A new value pushes out the oldest,
#: so a pasted configuration with many `key=value` lines never keeps a later password from
#: being held; a value typed again counts as new.
MAX_HELD_PER_CHAT = 64

# Fields whose value is usually a fixed vocabulary: a held plain WORD is not replaced in them,
# or "Passwort: user" would turn every "role": "user" of the chat into "[redacted]". Only the
# word rule is skipped there; a held value that is no plain word and a stored one are
# replaced in these fields as everywhere.
_STRUCTURAL_KEYS = frozenset({"type", "role", "subType"})

#: How far `open_tail` checks a value's start character by character. A longer start is
#: found by searching for the value's first MAX_OPEN_TAIL characters instead, at most
#: _LONG_START_TRIES times: checking every start of a 60,000-character value on every update
#: of a stream would cost more than the update.
MAX_OPEN_TAIL = 256
_LONG_START_TRIES = 4
#: How many times `open_tail` cuts a start off and looks again: a start cut off can leave
#: another, shorter start of a value at the new end. Past this many the whole text waits, so
#: a text built to nest starts costs a bounded number of passes and still shows nothing.
_TAIL_CUTS = 8

# What may stand right before a held word: anything but a letter or a digit (an underscore
# too, as in _WORD_RE: "_X_" is markup around a word), and an escape that ends in one: a JSON
# escape (`\n`, `\t`, `\u00e4`) or a URL escape (`%20`). A word right after one is still a
# word of its own.
_WORD_BEFORE = (r"(?:(?<![^\W_])|(?<=\\[nrtbf])|(?<=\\u[0-9a-fA-F]{4})"
                r"|(?<=%[0-9A-Fa-f]{2}))")
_WORD_AFTER = r"(?![^\W_])"


# ── the replacement ─────────────────────────────────────────────────────────────

def forms(value: str) -> List[str]:
    """The value as it appears in text, and as it appears inside one and two levels of JSON
    (a tool call's arguments are a JSON string, stored inside the chat's JSON), each level
    also as `json.dumps` writes it by default, with every non-ASCII character escaped
    (`M\\u00fcller`)."""
    once = json.dumps(value, ensure_ascii=False)[1:-1]
    twice = json.dumps(once, ensure_ascii=False)[1:-1]
    once_ascii = json.dumps(value)[1:-1]
    twice_ascii = json.dumps(once_ascii)[1:-1]
    out: List[str] = []
    for form in (value, once, twice, once_ascii, twice_ascii):
        if form not in out:
            out.append(form)
    return out


def usable(env: Dict[str, str]) -> Dict[str, str]:
    """The entries of env that can be forgotten: a name and a value long enough to find."""
    return {str(k): str(v) for k, v in (env or {}).items()
            if k and isinstance(v, str) and len(v) >= MIN_SCRUB_LENGTH}


def scrub_text(text: Any, env: Dict[str, str]) -> Any:
    """`text` with every form of every value replaced by `[NAME]`; anything else unchanged."""
    if not isinstance(text, str) or not env:
        return text
    for name, value in sorted(env.items(), key=lambda kv: -len(kv[1])):
        for form in forms(value):
            if form in text:
                text = text.replace(form, f"[{name}]")
    return text


def contains(obj: Any, env: Dict[str, str]) -> bool:
    try:
        blob = json.dumps(obj, ensure_ascii=False, default=str)
    except Exception:
        blob = str(obj)
    return any(form in blob for value in env.values() for form in forms(value))


def scrub_obj(obj: Any, env: Dict[str, str]) -> Any:
    """A copy of a JSON-shaped object with every string scrubbed.

    When one tool call of an answer carried the value, all calls of that answer lose what is
    Google's (`_google`): the signature is an encrypted record of the thinking behind the
    whole answer, and Google puts it on the first call only. The next request then sends
    Google's stand-in for a call without one."""
    if isinstance(obj, str):
        return scrub_text(obj, env)
    if isinstance(obj, dict):
        return {k: scrub_obj(v, env) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        if any(isinstance(v, dict) and "_google" in v for v in obj) and contains(obj, env):
            obj = type(obj)({k: v for k, v in call.items() if k != "_google"}
                            if isinstance(call, dict) else call for call in obj)
        return type(obj)(scrub_obj(v, env) for v in obj)
    return obj


def scrub_messages(messages: List[Dict[str, Any]], env: Dict[str, str], *,
                   drop_replay_cache: bool) -> int:
    """Scrub OpenAI-shaped history dicts IN PLACE; returns how many changed.

    Every string a message carries - content (text or parts), tool-call arguments, reasoning -
    is scrubbed; nothing is removed, so the count and the tool-call pairing stay. The
    Anthropic replay cache (`_anthropic_blocks`) is a verbatim copy of signed blocks: it is
    never edited, and with `drop_replay_cache` it is dropped where it carries the value (the
    converter then rebuilds the message from its fields, as it does after a trimmed call)."""
    env = usable(env)
    if not env:
        return 0
    changed = 0
    for msg in messages or []:
        if not isinstance(msg, dict):
            continue
        before = contains({k: v for k, v in msg.items() if k != "_anthropic_blocks"}, env)
        if before:
            for key, value in list(msg.items()):
                if key != "_anthropic_blocks":
                    msg[key] = scrub_obj(value, env)
            changed += 1
        if drop_replay_cache and "_anthropic_blocks" in msg and contains(msg["_anthropic_blocks"], env):
            del msg["_anthropic_blocks"]
            changed += 0 if before else 1
    return changed


def scrub_file(path: Path, env: Dict[str, str]) -> bool:
    """Rewrite one file with the values replaced, keeping it encrypted if it was. True when
    something was replaced. Never raises."""
    env = usable(env)
    try:
        path = Path(path)
        if not env or not path.is_file():
            return False
        from vaf.core import data_files
        from vaf.core.secure_store import read_past_a_writer
        raw = read_past_a_writer(path)
        encrypted = data_files.is_encrypted(raw)
        text = (data_files.decrypt_bytes(raw) if encrypted else raw).decode("utf-8")
        new = scrub_text(text, env)
        if new == text:
            return False
        data_files.write_bytes_atomic(path, new.encode("utf-8"), encrypt=encrypted)
        return True
    except Exception as e:
        logger.warning("could not scrub %s: %s", path, e)
        return False


# ── the registry the saves read ──────────────────────────────────────────────────

def remember(session_id: Optional[str], env: Dict[str, str]) -> None:
    """From now on every save of this chat in this process replaces these values."""
    env = usable(env)
    if not session_id or not env:
        return
    with _lock:
        _by_session.setdefault(str(session_id), {}).update(env)


def session_env(session_id: Optional[str]) -> Dict[str, str]:
    """The values forgotten in this chat (process lifetime); {} for none."""
    if not session_id:
        return {}
    with _lock:
        return dict(_by_session.get(str(session_id), {}))


# ── the observers ───────────────────────────────────────────────────────────────

def hold_typed(session_id: Optional[str], text: Any, *, agent: Any = None) -> int:
    """Keep the credential values `text` hands over (`user_secrets.typed_values`) for this
    chat's OBSERVERS: from now on `hide` replaces them in every copy an observer is given.

    Called at the start of a person's turn and of a background run's, before anything of it is
    published. Keyed by the chat; without one (an application's agent that serves no session) on the agent itself.
    Never written to the registry the saves read: the chat, its saved file and what the model
    is sent keep the text as typed, so a word mistaken for a credential costs a masked word in
    an observer's copy and never the conversation. At most MAX_HELD_PER_CHAT values per chat,
    for the lifetime of this process like the forgotten ones. Returns how many were new.
    Never raises."""
    try:
        from vaf.core.user_secrets import typed_values
        values = typed_values(text)
        if not values:
            return 0
        with _lock:
            if session_id:
                held = _held_by_session.setdefault(str(session_id), [])
            elif agent is not None:
                held = getattr(agent, "_held_typed", None)
                if not isinstance(held, list):
                    held = []
                    agent._held_typed = held
            else:
                return 0
            new = 0
            for value in values:
                if value in held:
                    held.remove(value)
                else:
                    new += 1
                held.append(value)
            del held[:-MAX_HELD_PER_CHAT]
            return new
    except Exception as e:
        logger.warning("typed credentials not held: %s", e)
        return 0


def held_values(session_id: Optional[str], *, agent: Any = None) -> List[str]:
    """The typed values this chat holds for its observers (`hold_typed`); [] for none."""
    with _lock:
        if session_id:
            return list(_held_by_session.get(str(session_id), ()))
        if agent is not None:
            held = getattr(agent, "_held_typed", None)
            return list(held) if isinstance(held, list) else []
    return []


def _masker(env: Dict[str, str], held: List[str]) -> Callable[..., str]:
    """The text replacement `hide` applies: every form of a forgotten value as its `[NAME]`
    (longest first, as the saves do), then every form of a held one as `[redacted]`. A held
    value of letters only is replaced as a whole word: "Passwort: bitte neu setzen" holds
    "bitte", and "bitteschön" must stay a word; an underscore and a JSON or URL escape right
    before it count as a word boundary (`_WORD_BEFORE`). `words=False` (a dict key, a
    structural field) applies the forgotten values and the held values that are not plain
    words, so a key stays a key."""
    from vaf.core.arg_preview import REDACTED
    named = sorted(((f"[{name}]", form) for name, value in env.items() for form in forms(value)),
                   key=lambda pair: -len(pair[1]))
    plain, words = set(), set()
    for value in held:
        (words if value.isalpha() else plain).update(forms(value))
    plain_forms = sorted(plain, key=len, reverse=True)
    word_re = (re.compile(_WORD_BEFORE + r"(?:" + "|".join(
        re.escape(w) for w in sorted(words, key=len, reverse=True)) + r")" + _WORD_AFTER)
        if words else None)

    def _text(text: str, words: bool = True) -> str:
        for placeholder, form in named:
            if form in text:
                text = text.replace(form, placeholder)
        for form in plain_forms:
            if form in text:
                text = text.replace(form, REDACTED)
        if word_re is not None and words:
            text = word_re.sub(REDACTED, text)
        return text

    return _text


def _hidden_copy(value: Any, text: Callable[..., str], key: Any = None) -> Any:
    if isinstance(value, str):
        return text(value, words=key not in _STRUCTURAL_KEYS)
    if isinstance(value, dict):
        renamed = [(k, text(k, words=False) if isinstance(k, str) else k, v)
                   for k, v in value.items()]
        taken: Dict[Any, int] = {}
        for _k, new_key, _v in renamed:
            taken[new_key] = taken.get(new_key, 0) + 1
        out = {}
        for k, new_key, v in renamed:
            # A key that would land on another one is withheld with its field: merging the
            # two would lose a value, and keeping it would show the credential.
            if new_key != k and taken[new_key] > 1:
                continue
            out[new_key] = _hidden_copy(v, text, k)
        return out
    if isinstance(value, (list, tuple)):
        return type(value)(_hidden_copy(v, text) for v in value)
    return value


def hide(obj: Any, session_id: Optional[str], *, agent: Any = None) -> Any:
    """The copy of `obj` an observer of this chat may be given: every value the chat forgot
    as its `[NAME]`, then every value it holds (`hold_typed`) as `[redacted]`, in every JSON
    form (`forms`), inside strings, dict keys, dicts, lists and tuples. A held value of letters
    only is replaced as a whole word, and the value of a structural field (`type`, `role`,
    `subType`) is left as it is. `obj` itself, not a copy, when the chat has neither. Fails
    closed: on an error a string comes back as `[redacted]` and a container empty, never the
    input unmasked."""
    try:
        env = usable(session_env(session_id))
        held = held_values(session_id, agent=agent)
        if not env and not held:
            return obj
        return _hidden_copy(obj, _masker(env, held))
    except Exception as e:
        logger.warning("observer copy not masked, withheld: %s", e)
        if isinstance(obj, str):
            return "[redacted]"
        if isinstance(obj, (dict, list, tuple)):
            return type(obj)()
        return None


def open_tail(text: Any, session_id: Optional[str], *, agent: Any = None) -> int:
    """How many characters at the end of `text` a stream that is still growing holds back
    until the next chunk shows whether a value of this chat follows: the start of one of this
    chat's credentials (a form of a forgotten or held value, cut before its end) that ends the
    text, and again for what stays, until what stays ends in none. Cutting one start off can
    leave another start of a value at the new end: with "Aux2HuU4A" held, "x Aux2HuU4A" ends in
    the value's first character, and without it the text ends in its first eight, which no
    masking hides. A held plain word that ends the text counts too, until a character after it
    shows whether it is the word or the start of a longer one ("bitte" or "bitteschön").
    Linear in the text and the values: at most _TAIL_CUTS cuts, and past them the whole text
    is held back. A start longer than MAX_OPEN_TAIL is found by its first MAX_OPEN_TAIL
    characters, looked for at most _LONG_START_TRIES times in the text's last part: a text
    that repeats them more often there is the named boundary. 0 when nothing is held or
    forgotten. Never raises."""
    try:
        if not isinstance(text, str) or not text:
            return 0
        env = usable(session_env(session_id))
        held = held_values(session_id, agent=agent)
        if not env and not held:
            return 0
        candidates = {form for value in list(env.values()) + held for form in forms(value)}
        cut = 0
        for _ in range(_TAIL_CUTS):
            tail = _open_tail_once(text[:len(text) - cut], candidates, held)
            if not tail:
                return cut
            cut += tail
        return len(text)
    except Exception as e:
        logger.warning("stream tail not checked: %s", e)
        return 0


def settled_length(text: str, session_id: Optional[str], shown: int = 0, *,
                   agent: Any = None) -> int:
    """How much of a reply that is still growing a stream may show now: all of `text` but its
    `open_tail` (the start of a credential of this chat, which the masking cannot recognise
    until the rest arrives), and never less than the `shown` characters an earlier update
    already sent (cut to the text's length): what was shown is never taken back. The one rule
    of every host that streams a chat's text while it grows (VAF's chat runner, its sub-agent
    drain and its terminal); the update that ends the stream sends the whole text."""
    return max(len(text) - open_tail(text, session_id, agent=agent), min(shown, len(text)))


def _open_tail_once(text: str, candidates: set, held: list) -> int:
    """The longest start of one of `candidates` (or a held plain word) that ends `text`."""
    if not text:
        return 0
    longest = 0
    last = text[-1]
    for form in candidates:
        # Only where the form holds the text's last character can a prefix of it end there.
        end = min(len(form) - 1, MAX_OPEN_TAIL)
        at = form.find(last, 0, end)
        while at >= 0:
            if at + 1 > longest and text.endswith(form[:at + 1]):
                longest = at + 1
            at = form.find(last, at + 1, end)
        if len(form) - 1 > MAX_OPEN_TAIL:
            longest = max(longest, _long_start(text, form))
    for word in held:
        if word.isalpha() and len(word) > longest and text.endswith(word):
            longest = len(word)
    return longest


def _long_start(text: str, form: str) -> int:
    """The longest start of `form`, longer than MAX_OPEN_TAIL and shorter than the whole form,
    that ends `text`; 0 for none. The earliest place where the form's head stands in the
    text's last len(form) - 1 characters gives the longest start, so the first confirmed one
    is the answer."""
    head = form[:MAX_OPEN_TAIL]
    at = text.find(head, max(0, len(text) - (len(form) - 1)))
    tries = 0
    while at >= 0 and tries < _LONG_START_TRIES:
        if form.startswith(text[at:]):
            return len(text) - at
        at = text.find(head, at + 1)
        tries += 1
    return 0


def add_listener(fn: Callable[..., None]) -> None:
    """A lane's own sink. Called as fn(env=..., session_id=..., user_scope_id=..., username=...)
    when a value is forgotten; `transcript_scrubbed=True` instead of env when a save of the chat
    has just replaced values (the web chat reloads its copy then). Must not raise; is isolated
    if it does."""
    _listeners.add(fn)


def transcript_scrubbed(session_id: str) -> None:
    """A save of this chat has just replaced a forgotten value (SessionManager.save)."""
    _listeners.tell(env=None, session_id=str(session_id), user_scope_id=None, username=None,
                    transcript_scrubbed=True)


# ── the one entry point ─────────────────────────────────────────────────────────

def forget(env: Dict[str, str], *, session_id: Optional[str], user_scope_id: Optional[str] = None,
           username: Optional[str] = None, agent: Any = None) -> None:
    """Forget these values ({NAME: value}) everywhere VAF keeps this chat. Never raises."""
    env = usable(env)
    if not env:
        return
    remember(session_id, env)
    if agent is not None:
        try:
            scrub_messages(getattr(agent, "history", None) or [], env, drop_replay_cache=False)
        except Exception as e:
            logger.warning("history scrub failed: %s", e)
        # The prompt's store is mostly the agent's own object, and scrubbing twice costs nothing
        # new; where it is another one, it holds a run's goal too.
        for holder, target in (
                ("context_manager", getattr(agent, "context_manager", None)),
                ("main_persistence", getattr(agent, "main_persistence", None)),
                ("prompt persistence", getattr(getattr(agent, "prompt_manager", None), "mpm", None))):
            try:
                if target is not None and hasattr(target, "forget"):
                    target.forget(env)
            except Exception as e:
                logger.warning("%s scrub failed: %s", holder, e)
    try:
        from vaf.core.last_interaction import _store_path
        scrub_file(_store_path(), env)
    except Exception:
        pass
    try:
        from vaf.core.channel_message_store import scrub_values
        scrub_values(env, username=username, user_scope_id=user_scope_id)
    except Exception as e:
        logger.warning("channel store scrub failed: %s", e)
    scrub_recent_logs(env)
    from vaf.core import deleted_chats
    deleted_chats.forget(session_id, env)
    _listeners.tell(env=env, session_id=session_id, user_scope_id=user_scope_id,
                    username=username, transcript_scrubbed=False)


def scrub_recent_logs(env: Dict[str, str]) -> int:
    """The day's and the previous day's debug logs: they carry short previews of a message (the
    memory search query, the queue line) and the model's streamed output. Each line is written by
    opening the file anew (log_helper.append_domain_log), so a file can be replaced under it. Not
    the tray log, which a logging handler holds open, and not the timeline: it is hash-chained,
    and what could carry a credential there - a tool's arguments - is masked before it is
    written. Returns how many files changed."""
    env = usable(env)
    if not env:
        return 0
    try:
        from datetime import date, timedelta
        from vaf.core.log_helper import get_app_log_dir
        log_dir = Path(get_app_log_dir())
        days = {date.today().isoformat(), (date.today() - timedelta(days=1)).isoformat()}
        changed = 0
        for path in log_dir.glob("*.log"):
            if path.name.startswith("tray_debug") or not any(d in path.name for d in days):
                continue
            changed += scrub_file(path, env)
        return changed
    except Exception as e:
        logger.warning("log scrub failed: %s", e)
        return 0


def forget_in_history(history: List[Dict[str, Any]], session_id: Optional[str]) -> int:
    """At the start of a turn: scrub the history with everything forgotten in this chat and drop
    the replay blocks that carry it (safe once the turn that produced them is over)."""
    return scrub_messages(history, session_env(session_id), drop_replay_cache=True)
