# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A person's own credentials for the services their agent works with - an FTP login, an API
token, a database password - handed to a command as an environment variable, never to the model.

A credential typed into the chat stays in the chat: in the session file, in the timeline, in the
request to the model provider, and in the context of every turn after it (measured in a long
build session: an FTP password pasted once travelled with every later turn). The confirmation
dialog already hides what looks like a password in a command (vaf/core/arg_preview.py); the
command itself, the session and the timeline still carried it.

How it works:

- The person stores a value under a NAME: in Settings (Connections), with `vaf secrets set NAME`,
  or through `PUT /api/secrets/{name}` - or hands it to the agent in the chat, and the agent
  stores it with the store_credential tool. The value then leaves everywhere VAF keeps that
  chat (vaf/core/forget_secrets.py); what already left the machine - the turn at the model
  provider, a message on a messaging platform that cannot delete it - stays there.
- The agent sees only the names (`prompt_note`, in the tool section of the turn block) and writes
  `$VAF_SECRET_<NAME>` into a host_bash command, or `os.environ["VAF_SECRET_<NAME>"]` into
  python_exec code.
- The tool hands over only the secrets the command NAMES (`env_for`), never the whole store: a
  command that dumps its environment gets nothing it did not ask for.
- What the command prints is scrubbed of those values before the model reads it (`scrub`).

Per person. The address is the shared credential key builder
(`credential_store.build_credential_key`, namespace "secret"), so "a scope wins over a name, the
local admin is the unscoped form" is the rule every credential lane uses; a direct consumer with
no identity (the jail's rule for the coder, workflows, automations) is the machine owner. Storage
is one envelope-encrypted file, `user_secrets.enc` (`SecureBlobStore`): the list of names needs
one readable index, which the OS keyring cannot give.

NAMED BOUNDARIES:
- python_sandbox and the coder's container get nothing: they are the confined lanes, and a
  credential inside a container is a credential the container's code can keep.
- A background command's log file (owner-only, per chat) holds the raw output; the scrub runs when
  the log is read into the conversation, because the command writes the file itself.
- Engine-internal like `channel_secrets`, not on the facade: the consumers are VAF's own host
  tools (host_bash, python_exec, store_credential, ssh, ftp), and no third-party tool has been
  measured to need it.
- The same store keeps an account's INTERNAL values under namespaces of their own
  (`account_value`): the SSH key's passphrase (vaf/core/ssh.py). They are never listed by
  `names`, never handed to a command by `env_for`, and never shown.
- A credential typed in the chat is known before the agent stores it only where the person
  wrote it in a credential phrase or a known token shape, in the first or the last
  MAX_TYPED_TEXT characters of the message (`typed_values`, read when the message arrives and at the start of
  the turn for what observers are shown, vaf/core/forget_secrets.py `hold_typed`); the words
  are `CREDENTIAL_WORDS`, the list the tool router forces store_credential on.
- `scrub` recognises a value only WHOLE. Code that slices, splits or encodes a value prints it
  unrecognised; measured live: a stored FTP host printed split at its dots, and the first three
  characters of a login. No output filter can follow every transformation. What stops it is the
  prompt rule ("never print, repeat or take apart the value"), the confirmation of the code, and
  the ftp tool filling in a stored host, login or port itself (`expand`), which leaves no reason
  to take them apart.
"""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from vaf.core.text_match import compile_de

ENV_PREFIX = "VAF_SECRET_"
_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,62}$")
_REFERENCE_RE = re.compile(r"VAF_SECRET_([A-Z0-9_]+)")
# `$NAME`, `${NAME}`, `$VAF_SECRET_NAME` or `${VAF_SECRET_NAME}` inside a text a tool fills in.
_EXPAND_RE = re.compile(r"\$(?:\{([A-Za-z][A-Za-z0-9_]*)\}|([A-Za-z][A-Za-z0-9_]*))")
#: A value shorter than this is not scrubbed from output: replacing every "abc" in a build
#: log would wreck the log and protect nothing.
MIN_SCRUB_LENGTH = 4

#: The words that say a message hands over a credential. The tool router forces store_credential
#: on any of them (vaf/core/agent.py), and `typed_values` reads a value after them.
CREDENTIAL_WORDS = (
    "passwort", "password", "kennwort", "zugangsdaten", "credential", "api key",
    "api-key", "apikey", "access token", "zugangstoken", "logindaten", "login-daten",
)
#: The most values `typed_values` returns for one message.
MAX_TYPED_VALUES = 32
#: How much of a message `typed_values` reads at each end: its first and its last 64,000
#: characters. It runs on every message a person sends, twice (when it arrives and at the
#: turn's start), and a paste can be megabytes; a credential handed over in a chat sits in a
#: sentence before or after the paste, and the web chat puts the open document of its Editor
#: in front of what the person typed, so the end is read as well as the start.
MAX_TYPED_TEXT = 64_000

# The phrase rule of `typed_values`. Every quantifier is bounded, so the cost is linear in the
# length of the text. A value word: the credential words and their short forms, whole words.
_VALUE_WORDS = CREDENTIAL_WORDS + ("pass", "passwd", "pw", "pwd", "token", "secret")
# "api key" also reads api_key and api-key: the same words written as a config or JSON key.
_WORD_RE = re.compile(r"(?<![^\W_])(?:" + "|".join(
    re.escape(w).replace(r"\ ", r"[\s_-]{1,3}")
    for w in sorted(_VALUE_WORDS, key=len, reverse=True)) + r")(?![^\W_])", re.IGNORECASE)
# The verbs that join a word and its value. Written in proper German only: compile_de (see
# vaf/core/text_match.py) also accepts "waere" and "heisst".
_VERB = r"(?:ist|is|lautet|wäre|heißt|would\s{1,3}be)"
# A quoted value, or a run that does not start with a quote and may hold one ("4'mm5CJx").
_VALUE_RUN = (r"""(?:"(?P<dq>[^"\n]{4,200})"|'(?P<sq>[^'\n]{4,200})'"""
              r"""|(?P<run>[^\s"'][^\s]{3,199}))""")
# The dashes that join a word and its value: an arrow, a hyphen, the en and the em dash.
_DASH = r"(?:->|\u2013|\u2014|-)"
# The word, at most four short filler words that are no connector themselves, a connector,
# the value: "Passwort für den Server lautet: X", "pw: X", "pw:: X", "token=X", "pw - X",
# "pw -> X", and the word as a JSON or YAML key ("pw": "X", api_key: X). ":" and "=" (also
# their fullwidth forms) sign the value; a dash or a verb only joins it.
_WITH_CONNECTOR_RE = compile_de(
    r"[\"']?(?:\s{1,8}(?!" + _VERB + r"(?![^\W_]))(?!" + _DASH + r"\s)[^\s:=：＝]{1,20}){0,4}"
    r"(?:\s{0,8}(?P<sign>[:=：＝]{1,2})|\s{1,8}" + _DASH + r"|\s{1,8}" + _VERB
    + r"(?:\s{0,3}(?P<vsign>[:：]))?)"
    r"\s{0,8}" + _VALUE_RUN, re.IGNORECASE)
# The word and the value with nothing between: "password Xk9mm2pQ", "pw (Xk9mm2pQ)".
_BARE_RE = re.compile(r"\s{1,8}" + _VALUE_RUN)
_TRAILING = ".,;:!?)"
# Quotes and markup a value is written inside: `X`, **X**, „X“, «X», (X), <X>. The value is
# also held without them, since a reply repeats it bare; it is JUDGED with them, since they
# may be part of a password ("09673*_", "(12345)").
_ENCLOSING = "`*„“”«»‚‘’()\"'_[]<>"


def mentions_credential(text) -> bool:
    """Does this message name a credential (`CREDENTIAL_WORDS`)?"""
    lowered = str(text or "").lower()
    return any(word in lowered for word in CREDENTIAL_WORDS)


def _classes(value: str) -> int:
    """How many character classes (lower, upper, digit, other) a value mixes. A capitalised
    word ("Manager", "Feld") is one class: German writes every noun that way, and a noun after
    "Passwort" is no password."""
    if len(value) > 1 and value[0].isupper() and value[1:].isalpha() and value[1:].islower():
        return 1
    return sum((any(c.islower() for c in value), any(c.isupper() for c in value),
                any(c.isdigit() for c in value), any(not c.isalnum() for c in value)))


def _core(value: str) -> str:
    """The value without a sentence's trailing punctuation and without enclosing quotes or
    markup, both taken off until nothing changes."""
    while True:
        cut = value.rstrip(_TRAILING).strip(_ENCLOSING)
        if cut == value:
            return cut
        value = cut


def _phrase_values(text: str) -> List[str]:
    """The phrase rule's values: first those after a word inside a sentence ("Mein Passwort
    ist X"), then those after a word that starts its line or ends a longer name (`password:
    X`, `"password": "X"`, `API_KEY=X`, `SERVICE_TOKEN=X`), which a pasted configuration has
    by the hundred and which must not push a typed password out of the MAX_TYPED_VALUES. A
    value written inside JSON is followed by the text it stands for."""
    spoken: Dict[str, None] = {}
    keyed: Dict[str, None] = {}
    # Whether the line so far has a letter or digit before the word, kept across the gaps
    # between words so that each character is looked at once.
    seen, line_has_word = 0, False
    for word in _WORD_RE.finditer(text):
        gap = text[seen:word.start()]
        newline = gap.rfind("\n")
        if newline >= 0:
            line_has_word, gap = False, gap[newline + 1:]
        line_has_word = line_has_word or any(c.isalnum() for c in gap)
        seen = word.start()
        glued = word.start() > 0 and text[word.start() - 1] == "_"
        out = spoken if line_has_word and not glued else keyed
        if len(out) >= MAX_TYPED_VALUES:
            continue
        for rule, connected in ((_WITH_CONNECTOR_RE, True), (_BARE_RE, False)):
            m = rule.match(text, word.end())
            if not m:
                continue
            quoted = m.group("dq") or m.group("sq")
            value = quoted or m.group("run").rstrip("\"'")
            cut = value if quoted else value.rstrip(_TRAILING)
            signed = connected and bool(m.group("sign") or m.group("vsign"))
            if not (quoted or signed or _classes(cut) >= 2 or (connected and len(cut) >= 12)):
                continue
            for form in (_core(value), cut, value, _decoded(value)):
                if form and len(form) >= MIN_SCRUB_LENGTH:
                    out.setdefault(form)
            break
    return list(dict.fromkeys(list(spoken) + list(keyed)))


def _decoded(value: str) -> Optional[str]:
    """What a JSON string body stands for (`a\\"b` is `a"b`), or None when it has no escape
    or is no valid body."""
    if "\\" not in value:
        return None
    try:
        decoded = json.loads('"' + value + '"')
    except ValueError:
        return None
    return decoded if isinstance(decoded, str) and decoded != value else None


def typed_values(text) -> List[str]:
    """The credential values a person's message hands over, so they can be hidden from what
    observers are shown before the agent stores them (vaf/core/forget_secrets.py `hold_typed`).

    Two readings: the credential syntax the approval dialog hides (`arg_preview.secret_values`:
    `key=value`, Bearer, URL userinfo, `-u user:pass`, `sk-`/`ghp_` shapes, ...) and a phrase
    rule for how people write it: a value word (`CREDENTIAL_WORDS`, pass, passwd, pw, pwd,
    token, secret), at most four short filler words, a connector (`:`, `=`, a dash, `->`, ist,
    is, lautet, wäre, heißt, would be), the value; or the word and the value with nothing
    between; the word may be a JSON or YAML key ("pw": "X", api_key: X). A value counts when it
    is quoted, follows `:` or `=`, mixes two character classes, or (after a connector) is at
    least 12 characters long, judged without trailing punctuation; it is returned also without
    that punctuation and without enclosing quotes or markup (`X`, „X“, **X**, (X), <X>), because
    a model repeating it drops a sentence's full stop and the quotes, and a password may end in
    "!". "my token is expired" and "das passwort ist falsch" find nothing,
    and neither does a short value of one kind of character after a verb ("Passwort ist
    letmein", "mein passwort ist 1234"): the price of not holding every word after "ist".

    Reads the first and the last MAX_TYPED_TEXT characters. Every value is a substring of
    `text` at least MIN_SCRUB_LENGTH long, or the text a JSON string body among them stands
    for; the phrase rule's values first, then in order, without repeats, at most MAX_TYPED_VALUES. Linear in
    the text and in the number of values. Never raises."""
    if not isinstance(text, str) or not text:
        return []
    try:
        from vaf.core.arg_preview import secret_values
        if len(text) > MAX_TYPED_TEXT:
            text = text[:MAX_TYPED_TEXT] + "\n" + text[-MAX_TYPED_TEXT:]
        # The phrase rule first, and its spoken values before its keyed ones: a typed
        # "Passwort ist X" must not lose its place to the key=value lines of a configuration
        # pasted in the same message.
        out: Dict[str, None] = dict.fromkeys(_phrase_values(text))
        for value in secret_values(text):
            if len(out) >= MAX_TYPED_VALUES:
                break
            # A quoted value is also held without its quotes, and a value written inside JSON
            # (`"password": "a\\"b"`) also as the text it stands for: a reply repeats it so.
            inner = value.replace('\\"', '"')
            inner = inner[1:-1] if len(inner) > 2 and inner[0] == inner[-1] and inner[0] in "\"'" \
                else None
            decoded = _decoded(value)
            for form in (value, inner, decoded):
                if form and len(form) >= MIN_SCRUB_LENGTH and (form in text or form == decoded):
                    out.setdefault(form)
        return list(out)[:MAX_TYPED_VALUES]
    except Exception:
        return []


_stores: Dict[str, object] = {}
_stores_lock = threading.Lock()


def _store():
    """The encrypted store at the CURRENT data dir (one per path, so a test's is its own)."""
    from vaf.core.platform import Platform
    from vaf.core.secure_store import SecureBlobStore
    path = Path(Platform.data_dir()) / "user_secrets.enc"
    with _stores_lock:
        store = _stores.get(str(path))
        if store is None:
            store = _stores[str(path)] = SecureBlobStore("user_secrets", path)
    return store


def normalize_name(name) -> str:
    """The stored form of a name: upper case, words joined by "_", without the env prefix.
    Raises ValueError for a name that cannot become an environment variable."""
    text = str(name or "").strip().lstrip("$")
    if text.upper().startswith(ENV_PREFIX):
        text = text[len(ENV_PREFIX):]
    text = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_").upper()
    if not _NAME_RE.match(text):
        raise ValueError("a name needs a letter first, then letters, digits or '_' "
                         "(at most 63 characters)")
    return text


def env_name(name: str) -> str:
    return ENV_PREFIX + normalize_name(name)


def _key(name: str, user_scope_id, username) -> str:
    from vaf.core.credential_store import build_credential_key
    return build_credential_key(name, namespace="secret", user_scope_id=user_scope_id,
                                username=username)


def _prefix(user_scope_id, username) -> str:
    return _key("x", user_scope_id, username)[:-1]


def _own(blob: Dict[str, str], user_scope_id, username) -> Dict[str, str]:
    """This person's entries, by stored name. A deeper key belongs to someone else: the local
    admin's prefix `secret:` is the start of every scoped key too."""
    prefix = _prefix(user_scope_id, username)
    out = {}
    for key, value in blob.items():
        if key.startswith(prefix) and ":" not in key[len(prefix):]:
            out[key[len(prefix):].upper()] = value
    return out


def names(*, user_scope_id=None, username=None) -> List[str]:
    """This person's stored names, sorted. Never a value."""
    try:
        return sorted(_own(_store().load(), user_scope_id, username))
    except Exception:
        return []


def set_secret(name, value, *, user_scope_id=None, username=None) -> str:
    """Store (or replace) one value. Returns the stored name. Raises ValueError for a bad
    name or an empty value: an empty value would read as "stored" and hand a command nothing."""
    stored = normalize_name(name)
    value = str(value if value is not None else "")
    if not value.strip():
        raise ValueError("an empty value is not stored; delete the name instead")
    key = _key(stored, user_scope_id, username)
    _store().update(lambda blob: blob.__setitem__(key, value), strict=True)
    return stored


def delete_secret(name, *, user_scope_id=None, username=None) -> bool:
    """Remove one value. True when it existed."""
    try:
        key = _key(normalize_name(name), user_scope_id, username)
    except ValueError:
        return False
    found = []

    def _drop(blob):
        if key in blob:
            found.append(blob.pop(key))

    _store().update(_drop, strict=True)
    return bool(found)


def _account_key(namespace: str, name: str, user_scope_id) -> str:
    if namespace == "secret":
        raise ValueError("the 'secret' namespace holds command credentials; use set_secret")
    from vaf.core.credential_store import build_credential_key
    return build_credential_key(name, namespace=namespace, user_scope_id=user_scope_id)


def account_value(namespace: str, name: str, *, user_scope_id=None) -> Optional[str]:
    """An internal value of this account (namespace other than "secret"), or None when it was
    never set. Keyed by the scope alone: the caller derives the account, so one derivation
    addresses both its files and this value (vaf/core/ssh.py). Never listed, never handed to a
    command. A store that cannot be READ raises, unlike `names`: "not set" and "not readable"
    lead to different advice, and the caller has to be able to tell them apart."""
    return _store().load().get(_account_key(namespace, name, user_scope_id))


def set_account_value(namespace: str, name: str, value: str, *, user_scope_id=None) -> None:
    key = _account_key(namespace, name, user_scope_id)
    if not str(value or "").strip():
        raise ValueError("an empty value is not stored")
    _store().update(lambda blob: blob.__setitem__(key, str(value)), strict=True)


def env_for(text, *, user_scope_id=None, username=None) -> Dict[str, str]:
    """The environment a command needs: exactly the `VAF_SECRET_<NAME>` it names and this
    person has stored. A name the person has not stored is left out, so the command sees an
    unset variable rather than a wrong one."""
    wanted = set(_REFERENCE_RE.findall(str(text or "")))
    if not wanted:
        return {}
    try:
        own = _own(_store().load(), user_scope_id, username)
    except Exception:
        return {}
    return {ENV_PREFIX + n: own[n] for n in sorted(wanted) if n in own}


def expand(text, *, user_scope_id=None, username=None) -> Tuple[str, Dict[str, str]]:
    """`text` with every `$NAME` (also `${NAME}`, `$VAF_SECRET_NAME`) replaced by the value this
    person stored under NAME, and the env of exactly the names used (`env_for`'s shape, so it
    feeds `scrub`). For a tool that takes a stored value INSIDE an argument (the ftp tool's
    `server`), where no command's environment is there to read it.

    One pass: a `$` that comes from a value is never expanded again. Raises ValueError naming a
    name this person has not stored, and when the store cannot be read: unlike `env_for`, an
    unresolved name must not travel on as literal text."""
    raw = str(text or "")
    if "$" not in raw:
        return raw, {}
    try:
        own = _own(_store().load(), user_scope_id, username)
    except Exception:
        raise ValueError("the stored credentials could not be read") from None
    used: Dict[str, str] = {}

    def _value(match) -> str:
        written = match.group(1) or match.group(2)
        try:
            stored = normalize_name(written)
        except ValueError:
            raise ValueError(f"'${written}' is not a credential name") from None
        if stored not in own:
            raise ValueError(f"no stored credential is named {stored}")
        used[ENV_PREFIX + stored] = own[stored]
        return own[stored]

    return _EXPAND_RE.sub(_value, raw), used


def scrub(text, env: Optional[Dict[str, str]]) -> str:
    """`text` with every handed-over value replaced by its variable's name."""
    out = str(text or "")
    for var, value in sorted((env or {}).items(), key=lambda kv: -len(kv[1] or "")):
        if value and len(value) >= MIN_SCRUB_LENGTH and value in out:
            out = out.replace(value, f"[{var}]")
    return out


def prompt_note(*, user_scope_id=None, username=None, can_store: bool = False) -> str:
    """The lines the model reads about credentials, for a turn where a tool that uses them (or
    store_credential) is loaded: the stored names, and how a credential the person has not
    stored gets there - through store_credential when it is loaded, through Settings when it
    is not. Without that second part the model did not know the store existed while it was
    empty, and asked for the password to go into the chat."""
    stored = names(user_scope_id=user_scope_id, username=username)
    parts = []
    if stored:
        listed = ", ".join(f"${ENV_PREFIX}{n}" for n in stored)
        parts.append("**Stored credentials:** the user keeps these for your commands: " + listed
                     + ". Use them by name - `$VAF_SECRET_<NAME>` in host_bash, "
                     "`os.environ[\"VAF_SECRET_<NAME>\"]` in python_exec, the bare NAME as "
                     "login_credential in ssh and ftp, `$NAME` for a stored host, login or "
                     "port inside ftp's server - and never print, repeat or take apart "
                     "the value.")
    if can_store:
        parts.append("**A password, token or login the user gives you:** store each value with "
                     "store_credential (a NAME like FTP_PASS) as your FIRST step - before a plan, "
                     "a note, a memory entry or any other tool call, and never repeat the value in "
                     "one: those are logged before the store can remove it. It is then removed from "
                     "this conversation, and you use it by name from then on.")
    else:
        parts.append("**A credential the user has not stored:** never ask for it in the chat. "
                     "The user enters it in Settings, Connections, 'Credentials for commands', "
                     "and you then use it by name.")
    return "\n\n" + "\n".join(parts)
